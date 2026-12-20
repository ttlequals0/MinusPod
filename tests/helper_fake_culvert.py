"""A local WebSocket server that plays the Culvert relay for the real client: transcript replay or scripted."""
import base64
import collections
import contextlib
import json
import logging
import queue
import struct
import threading
import time
from pathlib import Path

import pytest
from websockets.exceptions import ConnectionClosed
from websockets.sync.server import serve

from culvert_client import CulvertClient
from culvert_identity import Identity

FIXTURES = Path(__file__).parent / 'fixtures' / 'culvert'
READY = {'type': 'ready', 'protocol': 1, 'contract': '0.1.0', 'maxStreams': 8, 'windowBytes': 4194304,
         'chunkBytes': 262144, 'idleExpiryDays': 90}
POLL_SECONDS = 0.02
_ID = struct.Struct('>I')

_quiet = logging.getLogger('fake_culvert_relay')
_quiet.propagate = False
_quiet.setLevel(logging.CRITICAL + 1)  # the server logs request headers, secrets included
_quiet.addHandler(logging.NullHandler())


def load_transcript(name):
    return json.loads((FIXTURES / f'{name}.json').read_text())


def decode_binary(data):
    """(stream id, payload) of an app binary frame."""
    return _ID.unpack(data[:4])[0], bytes(data[4:])


class StubResponse:
    """A dispatch response with fixed head and chunks; block_after waits for close() when the chunks are done."""

    def __init__(self, status=200, headers=None, chunks=(), *, block_after=False, failed=False, on_chunk=None):
        self.status = status
        self.headers = headers or {}
        self.failed = failed
        self.closed = threading.Event()
        self.close_calls = 0
        self.pulled = 0
        self._chunks = list(chunks)
        self._block_after = block_after
        self._on_chunk = on_chunk
        self.body = self._iterate()

    def _iterate(self):
        for chunk in self._chunks:
            if self.closed.is_set():
                return
            self.pulled += 1
            if self._on_chunk:
                self._on_chunk(chunk)
            yield chunk
        if self._block_after:
            self.closed.wait(10)

    def close(self):
        self.close_calls += 1
        self.closed.set()


class Waiter:
    """Injected backoff wait: records each delay, returns at once for the first instant_calls, then blocks."""

    def __init__(self, instant_calls=0):
        self.delays = []
        self.client = None
        self._instant = instant_calls
        self._gate = threading.Event()
        self._lock = threading.Lock()

    def __call__(self, seconds):
        with self._lock:
            self.delays.append(seconds)
            instant = len(self.delays) <= self._instant
        if not instant:
            self._gate.wait(15)
        return bool(self.client and self.client.stopping)

    def release(self):
        self._gate.set()


class RelayConn:
    """One accepted socket in scripted mode; the test thread sends, the handler thread fills the inbox."""

    def __init__(self, ws, headers, index):
        self.ws = ws
        self.headers = headers
        self.index = index
        self.inbox = queue.Queue()
        self.closed = threading.Event()
        self.close_code = None
        self.pings = []  # monotonic arrival time of every text frame 'ping'
        self.answer_pings = True

    def send(self, frame):
        self.ws.send(frame if isinstance(frame, str) else json.dumps(frame))

    def send_ready(self, **overrides):
        self.send({**READY, **overrides})

    def close(self, code=1000, reason=''):
        self.ws.close(code, reason)

    def recv(self, timeout=5.0):
        """The next app frame: ('text', dict) or ('binary', (id, payload))."""
        try:
            return self.inbox.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError('no frame from the app within %.1f s' % timeout) from None

    def recv_text(self, kind=None, timeout=5.0):
        deadline = time.monotonic() + timeout
        while True:
            what, data = self.recv(max(0.05, deadline - time.monotonic()))
            if what == 'text' and (kind is None or data.get('type') == kind):
                return data

    def wait_closed(self, timeout=5.0):
        assert self.closed.wait(timeout), 'the app did not close the socket'
        return self.close_code


class _Server:
    def __init__(self, process_request, handler):
        self.server = serve(handler, '127.0.0.1', 0, process_request=process_request, compression=None,
                            logger=_quiet, ping_interval=None)
        self.thread = threading.Thread(target=self.server.serve_forever, name='fake-relay', daemon=True)
        self.thread.start()
        self.port = self.server.socket.getsockname()[1]

    def stop(self):
        self.server.shutdown()
        self.thread.join(10)
        assert not self.thread.is_alive(), 'fake relay thread leaked'


class FakeRelay:
    """Scripted relay: handshake answers per attempt, then tests drive each accepted RelayConn."""

    def __init__(self, handshakes=()):
        self._handshakes = collections.deque(handshakes)  # None accepts; (status, headers) rejects
        self.attempts = []  # request headers (lowercase keys) of every connect attempt
        self.conns = []
        self._conn_cond = threading.Condition()
        self._server = _Server(self._process_request, self._handle)

    @property
    def url(self):
        return f'http://127.0.0.1:{self._server.port}'

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stop()

    def stop(self):
        self._server.stop()

    def _process_request(self, connection, request):
        headers = {k.lower(): v for k, v in request.headers.items()}
        with self._conn_cond:
            self.attempts.append(headers)
            answer = self._handshakes.popleft() if self._handshakes else None
        if answer is None:
            return None
        status, extra = answer
        response = connection.respond(status, '')
        for key, value in extra.items():
            response.headers[key] = value
        return response

    def _handle(self, ws):
        with self._conn_cond:
            conn = RelayConn(ws, self.attempts[-1], len(self.conns))
            self.conns.append(conn)
            self._conn_cond.notify_all()
        try:
            while True:
                message = ws.recv()
                if message == 'ping':
                    conn.pings.append(time.monotonic())
                    if conn.answer_pings:
                        ws.send('pong')
                    continue
                conn.inbox.put(('binary', decode_binary(message)) if isinstance(message, bytes)
                               else ('text', json.loads(message)))
        except ConnectionClosed as exc:
            frame = exc.rcvd or exc.sent
            conn.close_code = frame.code if frame else None
        finally:
            conn.closed.set()

    def wait_conn(self, index=0, timeout=5.0):
        """The index-th accepted connection, waiting for it to arrive."""
        deadline = time.monotonic() + timeout
        with self._conn_cond:
            while len(self.conns) <= index:
                remaining = deadline - time.monotonic()
                assert remaining > 0, f'connection {index} never arrived'
                self._conn_cond.wait(remaining)
            return self.conns[index]

    def wait_attempts(self, count, timeout=5.0):
        deadline = time.monotonic() + timeout
        while len(self.attempts) < count:
            assert time.monotonic() < deadline, f'only {len(self.attempts)} connect attempts'
            time.sleep(POLL_SECONDS)


class _Step:
    def __init__(self, index, raw):
        self.index = index
        self.raw = raw
        self.actor = raw['actor']
        self.kind = raw['kind']
        self.conn = str(raw.get('conn') or '')
        self.done = False


class ReplayRelay:
    """Plays the relay side of a vendored transcript and checks the app side against it."""

    GRACE_SECONDS = 0.3

    def __init__(self, transcript):
        self.transcript = transcript
        self.steps = [_Step(i, raw) for i, raw in enumerate(transcript['steps'])]
        self.errors = []
        self.received = []  # (conn, kind, payload) of every app frame
        self._lock = threading.Lock()
        self._connects = [s for s in self.steps if s.kind == 'connect']
        self._next_connect = 0
        self._expected = collections.defaultdict(collections.deque)
        for step in self.steps:
            if step.actor == 'app' and step.kind in ('text', 'binary'):
                self._expected[(step.conn, self._app_id(step))].append(step)
        self._unacked = collections.Counter()
        self._window = {}
        self.closed_by_app = {}
        self._release = threading.Event()
        self._server = _Server(self._process_request, self._handle)

    @property
    def url(self):
        return f'http://127.0.0.1:{self._server.port}'

    @property
    def first_connect_headers(self):
        return self._connects[0].raw['headers']

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.stop()

    def stop(self):
        self._release.set()
        self._server.stop()

    @staticmethod
    def _app_id(step):
        return step.raw['id'] if step.kind == 'binary' else step.raw['frame'].get('id')

    def _fail(self, message):
        with self._lock:
            self.errors.append(message)

    def _process_request(self, connection, request):
        with self._lock:
            if self._next_connect >= len(self._connects):
                connect = None
            else:
                connect = self._connects[self._next_connect]
                self._next_connect += 1
        if connect is None:
            return connection.respond(503, 'no scripted connect left')
        connection.replay_conn = connect.conn
        got = {k.lower(): v for k, v in request.headers.items()}
        for name, want in connect.raw['headers'].items():
            if name == 'user-agent':
                ok = got.get(name, '').startswith('MinusPod/')
            else:
                ok = got.get(name) == want
            if not ok:
                self._fail(f'connect header {name} differs')
        with self._lock:
            connect.done = True
            upgrade = next(s for s in self.steps if s.kind == 'upgrade' and s.conn == connect.conn
                           and s.index > connect.index)
            upgrade.done = True
        status = upgrade.raw['status']
        if status == 101:
            return None
        response = connection.respond(status, '')
        for key, value in upgrade.raw['headers'].items():
            response.headers[key] = value
        return response

    def _runnable(self, conn):
        """The next relay step for this connection when every earlier step is done."""
        with self._lock:
            for step in self.steps:
                if step.done:
                    continue
                if step.actor == 'listener':
                    step.done = True
                    continue
                if step.kind in ('connect', 'upgrade'):
                    return None
                if step.actor == 'relay' and step.conn == conn:
                    return step
                return None
        return None

    def _play(self, ws, conn):
        """Send every relay step that is due; True when the connection was closed by a close step."""
        while True:
            step = self._runnable(conn)
            if step is None:
                return False
            if step.kind == 'text':
                frame = step.raw['frame']
                if frame['type'] == 'ready':
                    self._window[conn] = frame['windowBytes']
                if frame['type'] == 'ack':
                    self._unacked[(conn, frame['id'])] -= frame['bytes']
                ws.send(json.dumps(frame))
            elif step.kind == 'close':
                with self._lock:
                    step.done = True
                ws.close(step.raw['code'])
                return True
            with self._lock:
                step.done = True

    def _handle(self, ws):
        conn = getattr(ws, 'replay_conn', '')
        try:
            while True:
                if self._play(ws, conn):
                    return
                try:
                    message = ws.recv(timeout=POLL_SECONDS)
                except TimeoutError:
                    continue
                self._on_app(conn, message)
        except ConnectionClosed as exc:
            frame = exc.sent or exc.rcvd
            with self._lock:
                self.closed_by_app[conn] = frame.code if frame else None
                for step in self.steps:
                    if step.actor == 'app' and step.kind == 'close' and step.conn == conn and not step.done:
                        step.done = True

    def _on_app(self, conn, message):
        if isinstance(message, bytes):
            stream_id, payload = decode_binary(message)
            seen = ('binary', stream_id, base64.b64encode(payload).decode())
            self._unacked[(conn, stream_id)] += len(payload)
            if self._unacked[(conn, stream_id)] > self._window.get(conn, 0):
                self._fail(f'app exceeded the window on stream {stream_id}')
        else:
            frame = json.loads(message)
            stream_id = frame.get('id')
            seen = ('text', stream_id, frame)
        with self._lock:
            self.received.append((conn, seen))
            pending = self._expected[(conn, stream_id)]
            step = pending[0] if pending else None
            matches = step is not None and (
                (seen[0] == 'binary' and step.kind == 'binary' and step.raw['payload_b64'] == seen[2])
                or (seen[0] == 'text' and step.kind == 'text' and step.raw['frame'] == seen[2]))
            if matches:
                pending.popleft()
                step.done = True
            else:
                self.errors.append(f'unexpected app frame on stream {stream_id}: {seen[0]}')

    def wait_done(self, timeout=10.0):
        """Block until every step is done, then wait out a grace period for stray app frames."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if all(s.done for s in self.steps):
                    break
            time.sleep(POLL_SECONDS)
        else:
            pending = [f'{s.index}:{s.actor}/{s.kind}' for s in self.steps if not s.done]
            raise AssertionError(f'transcript not finished, pending steps {pending}; errors {self.errors}')
        time.sleep(self.GRACE_SECONDS)

    def assert_clean(self):
        assert not self.errors, self.errors
        self._check_responses()

    def _check_responses(self):
        """The app's res and payloads for each stream equal the listener's expected http_response."""
        sent = collections.defaultdict(lambda: {'res': None, 'body': b''})
        for _, (kind, stream_id, data) in self.received:
            if kind == 'binary':
                sent[stream_id]['body'] += base64.b64decode(data)
            elif data.get('type') == 'res':
                sent[stream_id]['res'] = data
        for step in self.steps:
            if step.kind != 'http_response' or step.raw.get('stream') not in sent:
                continue
            got = sent[step.raw['stream']]
            if got['res'] is None:
                continue
            assert got['res']['status'] == step.raw['status']
            assert got['res']['headers'] == step.raw['headers']
            assert got['body'] == base64.b64decode(step.raw['body_b64'])

    def stream_plan(self):
        """Per relay stream id: (path, query) from its req frame, and the app's scripted answer."""
        plan = {}
        for step in self.steps:
            if step.actor == 'relay' and step.kind == 'text' and step.raw['frame']['type'] == 'req':
                frame = step.raw['frame']
                plan[(frame['path'], frame['query'])] = frame['id']
        return plan

    def dispatcher(self):
        """A dispatcher that answers each req exactly as the transcript's app steps do."""
        plan = self.stream_plan()
        app_steps = collections.defaultdict(list)
        for step in self.steps:
            if step.actor == 'app' and step.kind in ('text', 'binary'):
                app_steps[self._app_id(step)].append(step)

        def dispatch(method, path, query, headers, client_ip, chunk_bytes):
            steps = app_steps[plan[(path, query)]]
            if not steps:  # the app never answers: hold the worker until the test ends
                self._release.wait(10)
                raise RuntimeError('no origin answer')
            res = next((s.raw['frame'] for s in steps if s.kind == 'text' and s.raw['frame']['type'] == 'res'), None)
            if res is None:
                raise RuntimeError('no origin answer')
            chunks = [base64.b64decode(s.raw['payload_b64']) for s in steps if s.kind == 'binary']
            ended = any(s.kind == 'text' and s.raw['frame']['type'] == 'end' for s in steps)
            return StubResponse(res['status'], res['headers'], chunks, block_after=not ended)

        return dispatch


TOKEN = 'a1' * 32
SECRET = '0f' * 32
SLUG_KEY = 'ab' * 32
PROXY_VARS = ('HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'http_proxy', 'https_proxy', 'all_proxy')


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    """The client honours proxy variables; loopback tests must not go through one."""
    for name in PROXY_VARS:
        monkeypatch.delenv(name, raising=False)


def wait_for(predicate, timeout=5.0, what='condition'):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(POLL_SECONDS)
    raise AssertionError(f'timed out waiting for {what}')


def wait_state(client, state, timeout=5.0):
    wait_for(lambda: client.status.snapshot().state == state, timeout,
             f'state {state.value}, now {client.status.snapshot().state.value}')


@contextlib.contextmanager
def running_client(url, dispatcher=None, *, identity=None, waiter=None, release=(), **kwargs):
    """A started CulvertClient with an injected waiter; always stopped, and any blocked stubs released."""
    identity = identity or Identity(TOKEN, SECRET, SLUG_KEY)
    waiter = waiter or Waiter(instant_calls=0)
    kwargs.setdefault('rng', lambda: 0.5)
    client = CulvertClient(url, identity, dispatcher or (lambda *a: StubResponse()), wait=waiter, **kwargs)
    waiter.client = client
    client.start()
    try:
        yield client
    finally:
        for event in release:
            event.set()
        waiter.release()
        client.stop()
