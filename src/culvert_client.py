"""Outbound WebSocket to the Culvert relay: serves relayed feed requests through an injected dispatcher."""
import json
import logging
import math
import queue
import random
import re
import socket
import ssl
import struct
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from enum import Enum
from typing import NamedTuple
from urllib.parse import urlsplit

import certifi
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidStatus
from websockets.sync.client import connect as ws_connect

import culvert_identity
from config import valid_server_url
from culvert_identity import Identity
from culvert_status import CulvertStatus, State, clamp_idle_expiry_days
from utils.app_version import app_user_agent
from utils.contract_version import version_compatible
from utils.http import redact_log_text

logger = logging.getLogger('podcast.culvert.client')

PROTOCOL_VERSION = 1
PINNED_CONTRACT_VERSION = '0.1.0'
CONNECT_PATH = '/v1/connect'
# Control-frame ping every 30 s: well under the ~100 s idle limit of the relay's edge, and a dead peer is
# noticed within PING_INTERVAL + PING_TIMEOUT. The relay answers pings from hibernation, so idle stays cheap.
PING_INTERVAL_SECONDS = 30
PING_TIMEOUT_SECONDS = 20
OPEN_TIMEOUT_SECONDS = 10
CLOSE_TIMEOUT_SECONDS = 2
READY_TIMEOUT_SECONDS = 10
PROBE_TIMEOUT_SECONDS = 5.0  # a reconnect request on a live socket waits this long for a pong
MAX_FRAME_BYTES = 262144  # incoming frames are small JSON; a req carries at most a few KiB of headers
MAX_TEXT_FRAME_BYTES = 60000  # the relay closes 4003 on a text frame over 65536 bytes
MAX_STREAMS_CAP = 16
MAX_WINDOW_BYTES = 8 * 1024 * 1024  # with the stream cap, bounds queued response bytes at 128 MiB
MAX_CHUNK_BYTES = 1024 * 1024
HEARTBEAT_MIN_SECONDS = 10
HEARTBEAT_MAX_SECONDS = 120
HEARTBEAT_MISSED_INTERVALS = 2  # no pong within this many intervals of the first unanswered ping means a dead socket
WINDOW_WAIT_SECONDS = 90  # backstop only: the relay cancels a stalled stream at 60 s first
BACKOFF_BASE_SECONDS = 1.0
BACKOFF_CAP_SECONDS = 300.0
STABLE_SECONDS = 60.0  # a connection this old resets the backoff
OFFLINE_AFTER_FAILURES = 3
LIMITED_DEFAULT_SECONDS = 3600
LIMITED_MIN_SECONDS = 60
LIMITED_MAX_SECONDS = 86400
VERSION_RECHECK_SECONDS = 3600
STOP_JOIN_SECONDS = 5.0
CLOSE_REASON_LOG_CHARS = 120
ROTATE_TIMEOUT_SECONDS = 15.0  # how long a rotate waits for rotated before the outcome counts as unknown
CLOSE_STEP_SECONDS = 1.5
MAX_ID = 4294967295
_ID_HEADER = struct.Struct('>I')
_ERROR_CODE = re.compile(r'[a-z_]{1,32}')


class RotationOutcome(str, Enum):
    ROTATED = 'rotated'
    FAILED = 'failed'  # nothing was stored and the relay kept the old secret
    NOT_CONNECTED = 'not_connected'
    BUSY = 'busy'  # a rotation is already pending, or its stored secret cannot be read
    UNKNOWN = 'unknown'  # the relay may hold the new secret; the next connect settles it


class RotationResult(NamedTuple):
    outcome: RotationOutcome
    reason: str | None = None  # short code, never carries a secret


class _Rotation:
    """One rotate request in flight; the first outcome set wins."""

    def __init__(self):
        self._lock = threading.Lock()
        self._done = threading.Event()
        self.result = None

    @property
    def done(self):
        return self._done.is_set()

    def resolve(self, outcome, reason=None):
        """Record the outcome unless one is already set; True when this call set it."""
        with self._lock:
            if self.result is not None:
                return False
            self.result = RotationResult(outcome, reason)
        self._done.set()
        return True

    def wait(self, timeout):
        return self._done.wait(timeout)


class _RedactingFilter(logging.Filter):
    """Keeps websockets from logging handshake headers: drops below WARNING and masks 64-hex values."""

    def filter(self, record):
        if record.levelno < logging.WARNING:
            return False
        record.msg = culvert_identity.HEX64.sub('[redacted]', record.getMessage())
        record.args = None
        record.exc_info = record.exc_text = None
        return True


ws_logger = logging.getLogger('podcast.culvert.ws')
ws_logger.addFilter(_RedactingFilter())


def connect_uri(server_url: str) -> str:
    """The relay's WebSocket URL for a validated server URL; https becomes wss, loopback http becomes ws."""
    if not valid_server_url(server_url):
        raise ValueError('invalid culvert server url')
    parts = urlsplit(server_url)
    scheme = 'wss' if parts.scheme == 'https' else 'ws'
    return f'{scheme}://{parts.netloc}{parts.path.rstrip("/")}{CONNECT_PATH}'


def _tls_context():
    return ssl.create_default_context(cafile=certifi.where())


def _positive_int(value, ceiling=None):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return min(value, ceiling) if ceiling else value


def _close_code(exc):
    frame = exc.rcvd or exc.sent
    return frame.code if frame else None


def _close_reason(exc):
    frame = exc.rcvd or exc.sent
    return redact_log_text(frame.reason or '')[:CLOSE_REASON_LOG_CHARS] if frame else ''


def _secret_rejected(response):
    return response.status_code == 401 and response.headers.get('X-Culvert') == 'secret_rejected'


def _retry_after(headers, now=None):
    """Seconds from a Retry-After header in delta-seconds or HTTP-date form; None when absent or unparseable."""
    value = headers.get('Retry-After', '')
    try:
        return int(value)
    except (TypeError, ValueError):
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0, int((when - (now or datetime.now(timezone.utc))).total_seconds()))


class _Stream:
    """One relayed request: its flow-control window and cancellation."""

    def __init__(self, stream_id, window_bytes):
        self.id = stream_id
        self._window = window_bytes
        self._unacked = 0
        self._cancelled = False
        self._response = None
        self._cond = threading.Condition()

    @property
    def cancelled(self):
        return self._cancelled

    def reserve(self, nbytes):
        """Block until nbytes fit in the window; False when the stream was cancelled meanwhile."""
        deadline = time.monotonic() + WINDOW_WAIT_SECONDS
        with self._cond:
            while not self._cancelled and self._unacked + nbytes > self._window:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.cancel()
                    break
                self._cond.wait(remaining)
            if self._cancelled:
                return False
            self._unacked += nbytes
            return True

    def ack(self, nbytes):
        with self._cond:
            self._unacked = max(0, self._unacked - nbytes)
            self._cond.notify_all()

    def attach(self, response):
        """Record the response to close on cancel; False when the stream is already cancelled."""
        with self._cond:
            if self._cancelled:
                return False
            self._response = response
            return True

    def cancel(self):
        """Stop the stream and wake its worker; returns the response to close the first time only."""
        with self._cond:
            if self._cancelled:
                return None
            self._cancelled = True
            response, self._response = self._response, None
            self._cond.notify_all()
            return response


class _Limits(NamedTuple):
    max_streams: int
    window_bytes: int
    chunk_bytes: int
    idle_expiry_days: int | None
    contract: str | None = None
    heartbeat_seconds: int | None = None

    @property
    def piece_bytes(self):
        return min(self.chunk_bytes, self.window_bytes)


def _contract_text(value):
    return value if isinstance(value, str) and len(value) <= 32 else None


def _heartbeat_seconds(frame):
    """The relay's advertised ping interval, clamped; None when absent or invalid."""
    heartbeat = frame.get('heartbeat')
    seconds = _positive_int(heartbeat.get('intervalSeconds')) if isinstance(heartbeat, dict) else None
    return None if seconds is None else max(HEARTBEAT_MIN_SECONDS, min(seconds, HEARTBEAT_MAX_SECONDS))


def _limits_from_ready(frame, worker_limit=None):
    max_streams = _positive_int(frame.get('maxStreams'), MAX_STREAMS_CAP)
    window = _positive_int(frame.get('windowBytes'), MAX_WINDOW_BYTES)
    chunk = _positive_int(frame.get('chunkBytes'), MAX_CHUNK_BYTES)
    if None in (max_streams, window, chunk):
        return None
    if worker_limit is not None:
        max_streams = min(max_streams, max(0, worker_limit))
    return _Limits(max_streams, window, min(chunk, window), clamp_idle_expiry_days(frame.get('idleExpiryDays')),
                   _contract_text(frame.get('contract')), _heartbeat_seconds(frame))


class _Session:
    """One open socket: a single writer, a worker per stream slot and the reader loop."""

    def __init__(self, ws, limits, dispatcher):
        self._ws = ws
        self._limits = limits
        self._dispatcher = dispatcher
        self._lock = threading.Lock()
        self._streams = {}
        self._out = queue.SimpleQueue()
        self._tasks = queue.SimpleQueue()
        self._closers = []
        self._rotation = None
        self._threads = [threading.Thread(target=self._write_loop, name='culvert-writer', daemon=True)]
        self._dead = False
        self._unanswered_since = None
        self._ping_due = threading.Event()
        self._threads[0].start()

    def run_reader(self):
        """Dispatch frames until the socket closes; returns (close code or None, close reason)."""
        interval = self._limits.heartbeat_seconds
        next_ping = time.monotonic() + interval if interval else None
        try:
            while True:
                if interval is None:
                    message = self._ws.recv()
                else:
                    now = time.monotonic()
                    if now >= next_ping:
                        if not self._heartbeat(now, interval):
                            return None, ''
                        next_ping = now + interval
                    try:
                        message = self._ws.recv(timeout=next_ping - now)
                    except TimeoutError:
                        continue
                self._unanswered_since = None  # any inbound frame proves the link is alive
                if isinstance(message, str):
                    self._on_text(message)
        except ConnectionClosed as exc:
            return _close_code(exc), _close_reason(exc)

    def _heartbeat(self, now, interval):
        """Ask the writer for a ping ahead of queued frames; False after closing the socket when the relay went silent."""
        if self._unanswered_since is not None and now - self._unanswered_since >= HEARTBEAT_MISSED_INTERVALS * interval:
            logger.info('Culvert heartbeat unanswered for %.0f s, reconnecting', now - self._unanswered_since)
            _force_close(self._ws)
            return False
        if self._unanswered_since is None:
            self._unanswered_since = now
        self._ping_due.set()
        self._out.put((None, None))  # wakes an idle writer
        return True

    def abort(self, join_seconds=2.0):
        """Cancel every stream, stop the writer and workers, and wait briefly for them."""
        with self._lock:
            self._dead = True
            streams = list(self._streams.values())
            rotation = self._rotation
        if rotation is not None:
            rotation.resolve(RotationOutcome.UNKNOWN, 'connection_lost')
        for stream in streams:
            self._cancel(stream)
        self._out.put(None)
        for _ in range(self._limits.max_streams):
            self._tasks.put(None)
        deadline = time.monotonic() + join_seconds
        with self._lock:  # no worker starts once _dead is set
            threads = self._threads + self._closers
        for thread in threads:
            thread.join(max(0.0, deadline - time.monotonic()))

    def start_rotation(self, secret):
        """Queue the rotate frame; None when the socket is closing or a rotation is already in flight."""
        with self._lock:
            if self._dead or (self._rotation is not None and not self._rotation.done):
                return None
            self._rotation = rotation = _Rotation()
            self._out.put((None, json.dumps({'type': 'rotate', 'secret': secret}, separators=(',', ':'))))
        return rotation

    def _on_rotation_answer(self, outcome, reason=None):
        with self._lock:
            rotation = self._rotation
        if rotation is not None:
            rotation.resolve(outcome, reason)

    def _on_text(self, text):
        if text == 'pong':
            return
        try:
            frame = json.loads(text)
        except ValueError:
            return
        if not isinstance(frame, dict):
            return
        kind = frame.get('type')
        stream_id = frame.get('id')
        valid_id = isinstance(stream_id, int) and not isinstance(stream_id, bool) and 1 <= stream_id <= MAX_ID
        if kind == 'req' and valid_id:
            self._on_req(stream_id, frame)
        elif kind == 'ack' and valid_id:
            stream = self._stream(stream_id)
            nbytes = frame.get('bytes')
            if stream and isinstance(nbytes, int) and not isinstance(nbytes, bool) and nbytes > 0:
                stream.ack(nbytes)
        elif kind == 'err' and frame.get('code') == 'rotate_failed':
            self._on_rotation_answer(RotationOutcome.FAILED, 'relay_rejected')
        elif kind in ('cancel', 'err') and valid_id:
            stream = self._stream(stream_id)
            if stream:
                self._cancel(stream)
        elif kind == 'rotated':
            self._on_rotation_answer(RotationOutcome.ROTATED)
        elif kind == 'err':
            code = frame.get('code')
            logger.warning('Culvert relay reported error %s', code if isinstance(code, str) and _ERROR_CODE.fullmatch(code) else 'unknown')

    def _stream(self, stream_id):
        with self._lock:
            return self._streams.get(stream_id)

    def _on_req(self, stream_id, frame):
        with self._lock:
            if self._dead or stream_id in self._streams:
                return
            full = len(self._streams) >= self._limits.max_streams
            stream = None if full else _Stream(stream_id, self._limits.window_bytes)
            if stream:
                self._streams[stream_id] = stream
                self._ensure_worker()
        if stream is None:
            self._out.put((None, self._frame('err', stream_id, code='too_many_streams')))
        else:
            self._tasks.put((stream, frame))

    def _ensure_worker(self):
        """Start a stream worker when every existing one may be busy; the caller holds the lock."""
        if len(self._streams) > len(self._threads) - 1:
            thread = threading.Thread(target=self._work_loop, name=f'culvert-stream-{len(self._threads)}', daemon=True)
            self._threads.append(thread)
            thread.start()

    def _cancel(self, stream):
        response = stream.cancel()
        if response is not None:
            self._close_async(response)

    def _close_async(self, response):
        thread = threading.Thread(target=self._close_response, args=(response,), name='culvert-close', daemon=True)
        with self._lock:
            self._closers = [t for t in self._closers if t.is_alive()] + [thread]
        thread.start()

    @staticmethod
    def _close_response(response):
        try:
            response.close()
        except Exception as exc:
            logger.warning('Culvert response close failed: %s', type(exc).__name__)

    @staticmethod
    def _frame(kind, stream_id, **fields):
        return json.dumps({'type': kind, 'id': stream_id, **fields}, separators=(',', ':'))

    def _write_loop(self):
        """Send queued (stream, frame) pairs; frames of a cancelled stream are dropped."""
        while True:
            item = self._out.get()
            if item is None:
                return
            stream, data = item
            try:
                # Between whole frames only, so a ping never splits or reorders a stream.
                if self._ping_due.is_set():
                    self._ping_due.clear()
                    self._ws.send('ping')
                if data is None or (stream is not None and stream.cancelled):
                    continue
                self._ws.send(data)
            except Exception as exc:
                logger.info('Culvert socket write failed: %s', type(exc).__name__)
                _force_close(self._ws)
                return

    def _work_loop(self):
        while True:
            task = self._tasks.get()
            if task is None:
                return
            stream, request = task
            try:
                self._serve(stream, request)
            except Exception as exc:
                logger.error('Culvert stream failed: %s', type(exc).__name__)
                self._out.put((stream, self._frame('err', stream.id, code='internal')))
            finally:
                with self._lock:
                    self._streams.pop(stream.id, None)

    def _serve(self, stream, request):
        sid = stream.id
        method, path, query = request.get('method'), request.get('path'), request.get('query')
        headers, client_ip = request.get('headers'), request.get('clientIp')
        if (not isinstance(method, str) or not isinstance(path, str) or not isinstance(query, str)
                or not isinstance(headers, dict) or not isinstance(client_ip, str)):
            self._out.put((stream, self._frame('err', sid, code='origin_error')))
            return
        try:
            response = self._dispatcher(method, path, query, headers, client_ip, self._limits.chunk_bytes)
        except Exception as exc:
            logger.error('Culvert dispatch raised: %s', type(exc).__name__)
            response = None
        try:
            if response is None or getattr(response, 'failed', False):
                self._out.put((stream, self._frame('err', sid, code='origin_error')))
                return
            if not stream.attach(response):
                return
            head = self._frame('res', sid, status=response.status, headers=dict(response.headers))
            head_bytes = len(head.encode())
            if head_bytes > MAX_TEXT_FRAME_BYTES:
                logger.warning('Culvert response head too large: method=%s bytes=%d', _log_token(method), head_bytes)
                self._out.put((stream, self._frame('err', sid, code='origin_error')))
                return
            self._out.put((stream, head))
            self._send_body(stream, response, method)
        finally:
            if response is not None:
                self._close_response(response)

    def _send_body(self, stream, response, method):
        sid = stream.id
        piece_bytes = self._limits.piece_bytes
        try:
            if method != 'HEAD':
                header = _ID_HEADER.pack(sid)
                for chunk in response.body:
                    view = memoryview(chunk)
                    for start in range(0, len(view), piece_bytes):
                        piece = view[start:start + piece_bytes]
                        if not stream.reserve(len(piece)):
                            return
                        self._out.put((stream, b''.join((header, piece))))
                    if stream.cancelled:
                        return
        except Exception as exc:
            logger.error('Culvert response body failed: %s', type(exc).__name__)
            self._out.put((stream, self._frame('err', sid, code='internal')))
            return
        if stream.cancelled:
            return
        if getattr(response, 'failed', False):
            self._out.put((stream, self._frame('err', sid, code='internal')))
        else:
            self._out.put((stream, self._frame('end', sid)))


def _log_token(value):
    """A request method shortened and stripped to printable ASCII for one log line."""
    return re.sub(r'[^A-Za-z]', '?', value)[:16]


def _force_close(ws):
    """Close the socket without waiting on a peer or a blocked writer."""
    try:
        ws.socket.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    ws.close_socket()


def _close_normally(ws):
    """Send close 1000, bounded: a writer stuck on a full socket must not hold shutdown."""
    closer = threading.Thread(target=ws.close, args=(1000,), name='culvert-close-ws', daemon=True)
    closer.start()
    closer.join(CLOSE_STEP_SECONDS)
    if closer.is_alive():
        _force_close(ws)
        closer.join(CLOSE_STEP_SECONDS)


class CulvertClient:
    """Keeps one socket to the relay open, reconnecting by policy, and answers relayed requests."""

    def __init__(self, server_url, identity: Identity, dispatcher, *, status: CulvertStatus | None = None,
                 wait=None, clock=time.monotonic, rng=random.random, connect_fn=ws_connect, worker_limit=None,
                 db=None, rotate_timeout=ROTATE_TIMEOUT_SECONDS):
        self._uri = connect_uri(server_url)
        self._identity = identity
        self.identity_guard = threading.RLock()  # held while the stored and in-memory identity change together
        self._db = db
        self._rotate_timeout = rotate_timeout
        self._dispatcher = dispatcher
        self.status = status or CulvertStatus()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._wait = wait or self._wait_or_wake
        self._clock = clock
        self._rng = rng
        self._connect = connect_fn
        self._worker_limit = worker_limit
        self._thread = None
        self._lock = threading.Lock()
        self._ws = None
        self._session = None
        self._failures = 0
        self._ever_connected = False
        self._retry_after_hint = None
        self.terminal = False

    @property
    def identity(self):
        """The identity this client connects with; changes only when a rotation is committed."""
        return self._identity

    @property
    def stopping(self):
        return self._stop.is_set()

    def start(self):
        with self._lock:
            if self._thread is not None:
                return
            self._thread = threading.Thread(target=self._run, name='culvert-client', daemon=True)
        self.status.set(State.CONNECTING)
        self._thread.start()

    def _wait_or_wake(self, delay):
        """Sleep out a backoff; a reconnect request or stop ends it early. True when stopping."""
        self._wake.wait(delay)
        self._wake.clear()
        return self._stop.is_set()

    def reconnect_now(self):
        """Wake a backoff wait at once; a live socket is probed with a ping and replaced only if no pong comes."""
        if self._stop.is_set() or self.status.snapshot().state in (State.LIMITED, State.VERSION_NOT_SUPPORTED):
            return
        with self._lock:
            ws = self._ws
        if ws is None:
            self._failures = 0
            self._wake.set()
            return
        threading.Thread(target=self._probe, args=(ws,), name='culvert-probe', daemon=True).start()

    def _probe(self, ws):
        """Ping the socket from this short-lived thread; no pong in time means it is dead, so close it."""
        try:
            alive = ws.ping().wait(PROBE_TIMEOUT_SECONDS)
        except (ConnectionClosed, OSError):
            alive = False
        with self._lock:
            current = self._ws is ws
        if alive or not current or self._stop.is_set():
            return
        self._failures = 0
        _force_close(ws)
        self._wake.set()

    def stop(self):
        """Close with 1000, cancel in-flight streams and join; safe to call more than once."""
        self._stop.set()
        self._wake.set()
        with self._lock:
            ws, session, thread = self._ws, self._session, self._thread
        if session is not None:
            session.abort(join_seconds=1.0)
        if ws is not None:
            _close_normally(ws)
        if thread is not None and thread is not threading.current_thread():
            thread.join(STOP_JOIN_SECONDS)

    def rotate_secret(self):
        """Replace the instance secret on the live socket; safe to call from any thread."""
        with self._lock:
            session, ws = self._session, self._ws
        if session is None:
            return RotationResult(RotationOutcome.NOT_CONNECTED)
        if self._db is None:
            return RotationResult(RotationOutcome.FAILED, 'no_store')
        try:
            candidate = culvert_identity.begin_rotation(self._db)
        except culvert_identity.CryptoUnavailableError:
            return RotationResult(RotationOutcome.FAILED, 'encryption_unavailable')
        except culvert_identity.IdentityStateError as exc:
            return RotationResult(RotationOutcome.FAILED, f'identity_{exc.state.value}')
        except culvert_identity.RotationPendingError:
            return RotationResult(RotationOutcome.BUSY, 'rotation_pending')
        self.status.set_rotation_pending(True)
        rotation = session.start_rotation(candidate)
        if rotation is None:
            self._clear_pending()  # the frame was never queued, so the relay still holds the old secret
            return RotationResult(RotationOutcome.NOT_CONNECTED)
        if not rotation.wait(self._rotate_timeout) and rotation.resolve(RotationOutcome.UNKNOWN, 'timeout'):
            _force_close(ws)  # reconnecting settles which secret the relay holds
        outcome, reason = rotation.result
        if outcome is RotationOutcome.ROTATED:
            if self._adopt(candidate):
                logger.info('Culvert secret rotated')
                return RotationResult(outcome)
            logger.warning('Culvert secret rotation unconfirmed (store_failed)')
            return RotationResult(RotationOutcome.UNKNOWN, 'store_failed')
        logger.warning('Culvert secret rotation %s (%s)', outcome.value, reason)
        if outcome is RotationOutcome.FAILED:
            self._clear_pending()
        return RotationResult(outcome, reason)

    def _set(self, state, error=None):
        self.status.set(state, error)
        logger.info('Culvert %s%s', state.value, f' ({error})' if error else '')

    def _run(self):
        while not self._stop.is_set():
            delay = self._attempt()
            if delay is None:
                self.terminal = not self._stop.is_set()
                return
            if self._wait(delay):
                return

    def _backoff(self, error):
        self._failures += 1
        exponent = min(self._failures - 1, math.ceil(math.log2(BACKOFF_CAP_SECONDS / BACKOFF_BASE_SECONDS)))
        ceiling = min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * 2 ** exponent)
        state = State.OFFLINE if self._failures >= OFFLINE_AFTER_FAILURES else State.RECONNECTING
        self._set(state, error)
        return ceiling / 2 + self._rng() * ceiling / 2

    def _open(self, secret):
        return self._connect(
            self._uri,
            ssl=_tls_context() if self._uri.startswith('wss:') else None,
            additional_headers={
                'X-Culvert-Protocol': str(PROTOCOL_VERSION),
                'X-Culvert-Token': self._identity.route_token,
                'X-Culvert-Secret': secret,
            },
            user_agent_header=app_user_agent(),
            compression=None,
            open_timeout=OPEN_TIMEOUT_SECONDS,
            close_timeout=CLOSE_TIMEOUT_SECONDS,
            ping_interval=PING_INTERVAL_SECONDS,
            ping_timeout=PING_TIMEOUT_SECONDS,
            max_size=MAX_FRAME_BYTES,
            logger=ws_logger,
            legacy=True,
        )

    def _stored_pending(self):
        """The pending secret of an unsettled rotation, or None; the pending flag follows what is stored."""
        if self._db is None:
            return None
        try:
            result = culvert_identity.load_identity(self._db)
        except Exception as exc:
            logger.warning('Culvert pending secret read failed: %s', type(exc).__name__)
            return None
        self.status.set_rotation_pending(result.pending_state is not culvert_identity.PendingState.NONE)
        return result.pending

    def _clear_pending(self):
        """Drop the pending secret once the relay is known to hold the instance secret."""
        try:
            culvert_identity.abort_rotation(self._db)
        except Exception as exc:
            logger.warning('Culvert pending secret clear failed: %s', type(exc).__name__)
            return
        self.status.set_rotation_pending(False)

    def _adopt(self, secret):
        """Promote the pending secret to the instance secret; the stored and in-memory identity change together."""
        with self.identity_guard:
            try:
                culvert_identity.commit_rotation(self._db, secret)
            except Exception as exc:
                logger.warning('Culvert secret promotion failed: %s', type(exc).__name__)
                return False
            self._identity = self._identity._replace(instance_secret=secret)
        self.status.set_rotation_pending(False)
        return True

    def _attempt(self):
        """One connect and serve cycle; returns the wait before the next one, or None to stop."""
        if self._ever_connected or self._failures:
            self.status.set(State.RECONNECTING)
        pending = self._stored_pending()
        try:
            ws = self._open(self._identity.instance_secret)
            if pending:
                self._clear_pending()
        except InvalidStatus as exc:
            if not (pending and _secret_rejected(exc.response)):
                return self._on_rejected(exc.response)
            try:
                ws = self._open(pending)
            except InvalidStatus as retry_exc:
                return self._on_rejected(retry_exc.response)
            except (OSError, TimeoutError, InvalidHandshake) as retry_exc:
                return self._backoff(f'connect_{type(retry_exc).__name__}')
            self._adopt(pending)
        except (OSError, TimeoutError, InvalidHandshake) as exc:
            return self._backoff(f'connect_{type(exc).__name__}')
        with self._lock:
            self._ws = ws
        if self._stop.is_set():
            _close_normally(ws)
            return None
        try:
            return self._serve(ws)
        finally:
            with self._lock:
                self._ws = self._session = None
            _force_close(ws)

    def _on_rejected(self, response):
        code = response.status_code
        marker = response.headers.get('X-Culvert')
        if _secret_rejected(response):
            self._set(State.SECRET_REJECTED, 'secret_rejected')
            return None
        if code == 410 and marker == 'expired':
            self._set(State.ADDRESS_LOST, 'expired')
            return None
        if code == 426 and marker == 'protocol':
            self._set(State.VERSION_NOT_SUPPORTED, 'protocol')
            return VERSION_RECHECK_SECONDS
        if code == 429:
            hint = _retry_after(response.headers)
            self._retry_after_hint = None if hint is None else min(max(hint, LIMITED_MIN_SECONDS), LIMITED_MAX_SECONDS)
            self._set(State.LIMITED, 'limited')
            return self._retry_after_hint or LIMITED_DEFAULT_SECONDS
        delay = self._backoff('bad_request' if code == 400 else f'http_{code}')
        hint = _retry_after(response.headers) if code == 503 else None
        return delay if hint is None else max(delay, min(hint, LIMITED_MAX_SECONDS))

    def _read_ready(self, ws):
        """(limits, None) from the relay's first frame, or (None, error code)."""
        try:
            frame = json.loads(ws.recv(timeout=READY_TIMEOUT_SECONDS))
        except TimeoutError:
            return None, 'ready_timeout'
        except (ValueError, TypeError):
            return None, 'bad_ready'
        if not isinstance(frame, dict) or frame.get('type') != 'ready':
            return None, 'bad_ready'
        if frame.get('protocol') != PROTOCOL_VERSION or not version_compatible(frame.get('contract'), PINNED_CONTRACT_VERSION):
            return None, 'version_not_supported'
        limits = _limits_from_ready(frame, self._worker_limit)
        return (limits, None) if limits else (None, 'bad_ready')

    def _serve(self, ws):
        try:
            limits, error = self._read_ready(ws)
        except ConnectionClosed as exc:
            return self._on_closed(_close_code(exc), 0.0, _close_reason(exc))
        if limits is None:
            _close_normally(ws)
            if error == 'version_not_supported':
                self._set(State.VERSION_NOT_SUPPORTED, 'contract_mismatch')
                return VERSION_RECHECK_SECONDS
            return self._backoff(error)
        session = _Session(ws, limits, self._dispatcher)
        with self._lock:
            self._session = session
        if self._stop.is_set():
            session.abort()
            return None
        self._ever_connected = True
        self._retry_after_hint = None  # a wait from an earlier 429 must not outlive the connection
        started = self._clock()  # stamped before the state is announced, so an observer never sees a later start
        self.status.connected(limits.idle_expiry_days, limits.contract)
        logger.info('Culvert connected')
        try:
            code, reason = session.run_reader()
        finally:
            session.abort()
        return self._on_closed(code, self._clock() - started, reason)

    def _on_closed(self, code, lived_seconds, reason=''):
        if self._stop.is_set():
            return None
        logger.info('Culvert connection closed (code %s, reason %r)', code, reason)
        if lived_seconds >= STABLE_SECONDS:
            self._failures = 0
        if code == 4001:
            self._set(State.IN_USE_ELSEWHERE, 'replaced')
            return None
        if code == 4004:
            self._set(State.ADDRESS_LOST, 'expired')
            return None
        if code == 4002:
            self._set(State.LIMITED, 'limited')
            return self._retry_after_hint or LIMITED_DEFAULT_SECONDS
        if code == 4003:
            return self._backoff('protocol_error')
        if code == 1001:
            return self._backoff('relay_restart')
        if code == 1011:
            return self._backoff('relay_error')
        return self._backoff(f'closed_{code}' if code else 'connection_lost')
