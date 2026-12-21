"""The Culvert relay client against a scripted local relay: reconnect policy, limits, flow control, cancel, shutdown."""
import hashlib
import logging
import ssl
import threading
import time

import pytest
from websockets.frames import Opcode
from websockets.sync.client import connect as ws_connect

import culvert_client
from culvert_client import CulvertClient, connect_uri
from culvert_identity import Identity
from culvert_status import CulvertStatus, State
from processing_queue import ProcessingQueue
from tests.helper_fake_culvert import (
    READY, SECRET, SLUG_KEY, TOKEN, FakeRelay, StubResponse, Waiter, _no_proxy, running_client, wait_for, wait_state,  # noqa: F401
)
from utils.app_version import app_user_agent

IP = '203.0.113.7'


def req(stream_id, path='/feed', method='GET'):
    return {'type': 'req', 'id': stream_id, 'method': method, 'path': path, 'query': '', 'headers': {}, 'clientIp': IP}


def frames_until_end(conn, stream_ids, timeout=10.0):
    """Collect text and binary frames until every stream id has ended; returns {id: {'res', 'body', 'end', 'err'}}."""
    seen = {i: {'res': None, 'chunks': [], 'end': False, 'err': None} for i in stream_ids}
    deadline = time.monotonic() + timeout
    while not all(s['end'] or s['err'] for s in seen.values()):
        kind, data = conn.recv(max(0.05, deadline - time.monotonic()))
        if kind == 'binary':
            seen[data[0]]['chunks'].append(data[1])
        elif data['type'] == 'res':
            seen[data['id']]['res'] = data
        elif data['type'] == 'end':
            seen[data['id']]['end'] = True
        elif data['type'] == 'err':
            seen[data['id']]['err'] = data['code']
    return seen


def drain(conn, seconds=0.3):
    """Every app frame that arrives within the period."""
    out = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            out.append(conn.recv(0.05))
        except AssertionError:
            pass
    return out


def connected_pair(relay, dispatcher=None, **kwargs):
    ctx = running_client(relay.url, dispatcher, **kwargs)
    client = ctx.__enter__()
    return ctx, client, relay.wait_conn(0)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


# connect and handshake

def test_connect_sends_headers_and_user_agent():
    with FakeRelay() as relay, running_client(relay.url) as client:
        relay.wait_conn(0).send_ready(idleExpiryDays=45)
        wait_state(client, State.CONNECTED)
        headers = relay.attempts[0]
        assert headers['x-culvert-protocol'] == '1'
        assert headers['x-culvert-token'] == TOKEN
        assert headers['x-culvert-secret'] == SECRET
        assert headers['user-agent'] == app_user_agent()
        snapshot = client.status.snapshot()
        assert snapshot.idle_expiry_days == 45 and snapshot.last_connected_at


def test_state_is_connecting_before_the_socket_opens():
    release = threading.Event()

    def slow_connect(uri, **kwargs):
        release.wait(5)
        raise OSError('closed')

    with running_client('https://relay.example.com', connect_fn=slow_connect, release=[release]) as client:
        assert client.status.snapshot().state is State.CONNECTING


@pytest.mark.parametrize('url, expected', [
    ('https://relay.example.com', 'wss://relay.example.com/v1/connect'),
    ('https://relay.example.com/', 'wss://relay.example.com/v1/connect'),
    ('https://relay.example.com:8443/base', 'wss://relay.example.com:8443/base/v1/connect'),
    ('http://127.0.0.1:8787', 'ws://127.0.0.1:8787/v1/connect'),
    ('http://localhost:8787/', 'ws://localhost:8787/v1/connect'),
])
def test_connect_uri_maps_the_scheme(url, expected):
    assert connect_uri(url) == expected


@pytest.mark.parametrize('url', ['http://relay.example.com', 'ftp://relay.example.com', 'https://u:p@relay.example.com', '', 'https://x/?q=1'])
def test_connect_uri_rejects_unsafe_urls(url):
    with pytest.raises(ValueError):
        connect_uri(url)


def test_tls_context_uses_certifi_and_options_are_set():
    calls = []

    def record(uri, **kwargs):
        calls.append((uri, kwargs))
        raise OSError('stop')

    with running_client('https://relay.example.com', connect_fn=record):
        wait_for(lambda: calls, what='a connect attempt')
    uri, kwargs = calls[0]
    assert uri == 'wss://relay.example.com/v1/connect'
    context = kwargs['ssl']
    assert isinstance(context, ssl.SSLContext) and context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert context.cert_store_stats()['x509_ca'] > 0
    assert kwargs['ping_interval'] == culvert_client.PING_INTERVAL_SECONDS
    assert kwargs['ping_timeout'] == culvert_client.PING_TIMEOUT_SECONDS
    assert kwargs['max_size'] == culvert_client.MAX_FRAME_BYTES and kwargs['compression'] is None
    assert kwargs['user_agent_header'] == app_user_agent()


def test_plain_ws_has_no_tls_context():
    calls = []

    def record(uri, **kwargs):
        calls.append((uri, kwargs))
        raise OSError('stop')

    with running_client('http://127.0.0.1:1', connect_fn=record):
        wait_for(lambda: calls, what='a connect attempt')
    assert calls[0][0].startswith('ws://') and calls[0][1]['ssl'] is None


HANDSHAKES = [
    (400, {}, State.RECONNECTING, 'bad_request', False),
    (401, {'X-Culvert': 'secret_rejected'}, State.SECRET_REJECTED, 'secret_rejected', True),
    (401, {}, State.RECONNECTING, 'http_401', False),
    (410, {'X-Culvert': 'expired'}, State.ADDRESS_LOST, 'expired', True),
    (426, {'X-Culvert': 'protocol'}, State.VERSION_NOT_SUPPORTED, 'protocol', False),
    (429, {'X-Culvert': 'limited', 'Retry-After': '7200'}, State.LIMITED, 'limited', False),
    (503, {}, State.RECONNECTING, 'http_503', False),
]


@pytest.mark.parametrize('status, headers, state, error, terminal', HANDSHAKES)
def test_each_handshake_status_maps_to_a_state(status, headers, state, error, terminal):
    waiter = Waiter(instant_calls=0)
    with FakeRelay([(status, headers)]) as relay, running_client(relay.url, waiter=waiter) as client:
        wait_state(client, state)
        assert client.status.snapshot().last_error == error
        if terminal:
            wait_for(lambda: client.terminal, what='the client to stop')
            assert not waiter.delays and len(relay.attempts) == 1
        else:
            wait_for(lambda: waiter.delays, what='a scheduled retry')


@pytest.mark.parametrize('retry_after, expected', [('7200', 7200), ('5', 60), ('999999', 86400), ('soon', 3600), (None, 3600)])
def test_limited_honours_retry_after_within_bounds(retry_after, expected):
    headers = {'X-Culvert': 'limited', **({'Retry-After': retry_after} if retry_after else {})}
    waiter = Waiter(instant_calls=0)
    with FakeRelay([(429, headers)]) as relay, running_client(relay.url, waiter=waiter):
        wait_for(lambda: waiter.delays, what='the limited wait')
        assert waiter.delays == [expected]


def test_reconnect_backoff_is_exponential_and_deterministic():
    waiter = Waiter(instant_calls=4)
    with FakeRelay([(503, {})] * 6) as relay, running_client(relay.url, waiter=waiter, rng=lambda: 0.5) as client:
        wait_for(lambda: len(waiter.delays) >= 5, what='five retries')
        assert waiter.delays[:5] == [0.75, 1.5, 3.0, 6.0, 12.0]
        assert client.status.snapshot().state is State.OFFLINE


def test_backoff_is_capped_and_jittered_within_bounds():
    rolls = iter([0.0, 1.0])
    waiter = Waiter(instant_calls=2)
    with FakeRelay([(503, {})] * 3) as relay, running_client(relay.url, waiter=waiter, rng=lambda: next(rolls, 0.5)):
        wait_for(lambda: len(waiter.delays) >= 2, what='two retries')
        assert waiter.delays[:2] == [0.5, 2.0]


@pytest.mark.parametrize('failures', [10, 1024, 10000])
@pytest.mark.parametrize('roll', [0.0, 0.5, 1.0])
def test_backoff_survives_a_long_relay_outage(failures, roll):
    client = CulvertClient('https://relay.example.com', Identity(TOKEN, SECRET, SLUG_KEY), None, rng=lambda: roll)
    client._failures = failures
    assert client._backoff('connect_OSError') == culvert_client.BACKOFF_CAP_SECONDS * (1 + roll) / 2
    assert client.status.snapshot().state is State.OFFLINE


def test_third_failure_shows_offline_and_a_drop_shows_reconnecting():
    waiter = Waiter(instant_calls=2)
    with FakeRelay([(503, {})] * 3) as relay, running_client(relay.url, waiter=waiter) as client:
        wait_for(lambda: len(waiter.delays) >= 3, what='three failures')
        assert client.status.snapshot().state is State.OFFLINE
    with FakeRelay([None, (503, {})]) as relay, running_client(relay.url, waiter=Waiter()) as client:
        relay.wait_conn(0).send_ready()
        wait_state(client, State.CONNECTED)
        relay.conns[0].close(1001)
        wait_state(client, State.RECONNECTING)


def test_reconnects_after_a_drop_with_growing_delay():
    waiter = Waiter(instant_calls=2)
    with FakeRelay() as relay, running_client(relay.url, waiter=waiter, rng=lambda: 0.5) as client:
        for index in range(3):
            conn = relay.wait_conn(index)
            conn.send_ready()
            wait_state(client, State.CONNECTED)
            conn.close(1001)
            wait_for(lambda: len(waiter.delays) > index, what='a retry')
        assert waiter.delays[:3] == [0.75, 1.5, 3.0]


def test_backoff_resets_after_a_stable_connection():
    clock = FakeClock()
    waiter = Waiter(instant_calls=3)
    with FakeRelay([(503, {}), (503, {})]) as relay, running_client(relay.url, waiter=waiter, clock=clock) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        clock.now = culvert_client.STABLE_SECONDS + 1
        conn.close(1001)
        wait_for(lambda: len(waiter.delays) >= 3, what='the retry after the stable connection')
        assert waiter.delays[:3] == [0.75, 1.5, 0.75]


def test_a_short_connection_does_not_reset_the_backoff():
    clock = FakeClock()
    waiter = Waiter(instant_calls=3)
    with FakeRelay([(503, {}), None]) as relay, running_client(relay.url, waiter=waiter, clock=clock) as client:
        wait_for(lambda: waiter.delays, what='the first failure')
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        conn.close(1001)
        wait_for(lambda: len(waiter.delays) >= 2, what='the second retry')
        assert waiter.delays[:2] == [0.75, 1.5]


CLOSES = [
    (1001, State.RECONNECTING, 'relay_restart', False),
    (1011, State.RECONNECTING, 'relay_error', False),
    (1000, State.RECONNECTING, 'closed_1000', False),
    (4003, State.RECONNECTING, 'protocol_error', False),
    (4001, State.IN_USE_ELSEWHERE, 'replaced', True),
    (4004, State.ADDRESS_LOST, 'expired', True),
    (4002, State.LIMITED, 'limited', False),
]


@pytest.mark.parametrize('code, state, error, terminal', CLOSES)
def test_each_close_code_maps_to_a_state_and_policy(code, state, error, terminal):
    waiter = Waiter(instant_calls=0)
    with FakeRelay() as relay, running_client(relay.url, waiter=waiter) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        conn.close(code)
        wait_state(client, state)
        assert client.status.snapshot().last_error == error
        if terminal:
            wait_for(lambda: client.terminal, what='the client to stop')
            assert not waiter.delays and len(relay.attempts) == 1
        else:
            wait_for(lambda: waiter.delays, what='a scheduled retry')
            assert waiter.delays == [3600 if code == 4002 else 0.75]


def test_a_1011_close_reconnects_with_backoff_and_keeps_the_identity():
    waiter = Waiter(instant_calls=2)
    with FakeRelay() as relay, running_client(relay.url, waiter=waiter) as client:
        identity = client.identity
        for index in range(2):
            conn = relay.wait_conn(index)
            conn.send_ready()
            wait_state(client, State.CONNECTED)
            conn.close(1011)
            wait_for(lambda: len(waiter.delays) > index, what='a retry')
        assert waiter.delays[:2] == [0.75, 1.5]
        relay.wait_conn(2).send_ready()
        wait_state(client, State.CONNECTED)
        assert client.identity is identity and not client.terminal
        assert client.status.snapshot().state is State.CONNECTED


def test_limited_close_does_not_reuse_a_wait_from_before_the_connection():
    waiter = Waiter(instant_calls=1)
    with FakeRelay([(429, {'X-Culvert': 'limited', 'Retry-After': '7200'}), None]) as relay, \
            running_client(relay.url, waiter=waiter):
        conn = relay.wait_conn(0)
        conn.send_ready()
        conn.close(4002)
        wait_for(lambda: len(waiter.delays) >= 2, what='the second wait')
        assert waiter.delays == [7200, 3600]


@pytest.mark.parametrize('retry_after, expected', [('30', 30), ('0', 0.75), ('999999', 86400), ('soon', 0.75), (None, 0.75)])
def test_connect_503_retries_with_backoff_and_honours_retry_after(retry_after, expected):
    waiter = Waiter(instant_calls=0)
    with FakeRelay([(503, {'Retry-After': retry_after} if retry_after else {})]) as relay, \
            running_client(relay.url, waiter=waiter) as client:
        wait_for(lambda: waiter.delays, what='the retry wait')
        assert waiter.delays == [expected]
        assert client.status.snapshot().state is State.RECONNECTING and not client.terminal


@pytest.mark.parametrize('seconds', [900, 86399])
def test_connect_429_waits_the_full_kill_switch_or_midnight_value(seconds):
    waiter = Waiter(instant_calls=0)
    with FakeRelay([(429, {'X-Culvert': 'limited', 'Retry-After': str(seconds)})]) as relay, \
            running_client(relay.url, waiter=waiter):
        wait_for(lambda: waiter.delays, what='the limited wait')
        time.sleep(0.2)
        assert waiter.delays == [seconds] and len(relay.attempts) == 1


def test_a_long_limited_wait_ends_at_once_on_stop():
    identity = Identity(TOKEN, SECRET, SLUG_KEY)
    with FakeRelay([(429, {'X-Culvert': 'limited', 'Retry-After': '86399'})]) as relay:
        client = CulvertClient(relay.url, identity, lambda *a: StubResponse(), rng=lambda: 0.5)
        client.start()
        wait_state(client, State.LIMITED)
        started = time.monotonic()
        client.stop()
        assert time.monotonic() - started < 3 and not client._thread.is_alive()
        assert len(relay.attempts) == 1


# ready frame

def test_pinned_contract_version():
    assert culvert_client.PINNED_CONTRACT_VERSION == '0.1.0'


@pytest.mark.parametrize('relay, expected', [
    ('0.1.0', True), ('0.1.9', True), ('0.2.0', True), ('0.20.1', True), ('0.001.0', True),
    ('0.0.9', False), ('1.1.0', False), ('1.0.0', False),
    (None, None), ('', None), ('0.1', None), ('v0.1.0', None), ('0.1.0-rc1', None), ('abc', None), (1, None),
])
def test_contract_truth_table(relay, expected):
    assert culvert_client.version_compatible(relay, culvert_client.PINNED_CONTRACT_VERSION) is expected


@pytest.mark.parametrize('ready', [{'contract': '1.0.0'}, {'contract': '0.0.9'}, {'protocol': 2}])
def test_contract_mismatch_pauses_and_rechecks_on_a_slow_timer(ready):
    waiter = Waiter(instant_calls=0)
    with FakeRelay() as relay, running_client(relay.url, waiter=waiter) as client:
        relay.wait_conn(0).send_ready(**ready)
        wait_state(client, State.VERSION_NOT_SUPPORTED)
        assert relay.conns[0].wait_closed() == 1000
        wait_for(lambda: waiter.delays, what='the recheck wait')
        assert waiter.delays == [culvert_client.VERSION_RECHECK_SECONDS] and len(relay.attempts) == 1
        waiter.release()  # the relay was upgraded meanwhile
        relay.wait_conn(1).send_ready()
        wait_state(client, State.CONNECTED)


@pytest.mark.parametrize('contract', ['0.1.0', '0.2.0', '0.1.9'])
def test_compatible_contract_connects(contract):
    with FakeRelay() as relay, running_client(relay.url) as client:
        relay.wait_conn(0).send_ready(contract=contract)
        wait_state(client, State.CONNECTED)


@pytest.mark.parametrize('contract', [None, '', 'v1', 'not-a-version', 1, ['0.1.0']])
def test_missing_or_unparseable_contract_is_not_supported(contract):
    with FakeRelay() as relay, running_client(relay.url) as client:
        relay.wait_conn(0).send_ready(contract=contract)
        wait_state(client, State.VERSION_NOT_SUPPORTED)


def test_ready_without_a_contract_key_is_not_supported():
    with FakeRelay() as relay, running_client(relay.url) as client:
        conn = relay.wait_conn(0)
        conn.send({k: v for k, v in READY.items() if k != 'contract'})
        wait_state(client, State.VERSION_NOT_SUPPORTED)


@pytest.mark.parametrize('value, expected', [
    ('120', 120), (None, None), ('garbage', None), ('Wed, 99 Foo 2026 xx:yy:zz GMT', None),
    ('Thu, 01 Jan 2026 00:02:00 GMT', 120), ('Thu, 01 Jan 2026 00:02:00 +0000', 120), ('Wed, 31 Dec 2025 23:00:00 GMT', 0),
])
def test_retry_after_parses_seconds_and_http_dates(value, expected):
    from datetime import datetime, timezone
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    headers = {} if value is None else {'Retry-After': value}
    assert culvert_client._retry_after(headers, now) == expected


def test_a_malformed_ready_backs_off_and_does_not_connect():
    waiter = Waiter(instant_calls=0)
    with FakeRelay() as relay, running_client(relay.url, waiter=waiter) as client:
        relay.wait_conn(0).send_ready(maxStreams=0)
        wait_for(lambda: waiter.delays, what='a retry')
        assert client.status.snapshot().last_error == 'bad_ready'
        assert relay.conns[0].wait_closed() == 1000


def test_no_ready_in_time_backs_off(monkeypatch):
    monkeypatch.setattr(culvert_client, 'READY_TIMEOUT_SECONDS', 0.2)
    waiter = Waiter(instant_calls=0)
    with FakeRelay() as relay, running_client(relay.url, waiter=waiter) as client:
        wait_for(lambda: waiter.delays, what='a retry')
        assert client.status.snapshot().last_error == 'ready_timeout'


# serving

def test_serves_a_response_in_chunks_within_the_ready_limits():
    body = bytes(range(100)) * 3
    with FakeRelay() as relay, running_client(relay.url, lambda *a: StubResponse(200, {'content-type': 'audio/mpeg'}, [body])) as client:
        conn = relay.wait_conn(0)
        conn.send_ready(chunkBytes=64, windowBytes=10_000)
        wait_state(client, State.CONNECTED)
        conn.send(req(1))
        got = frames_until_end(conn, [1])[1]
        assert got['res']['status'] == 200 and got['res']['headers'] == {'content-type': 'audio/mpeg'}
        assert all(0 < len(c) <= 64 for c in got['chunks']) and b''.join(got['chunks']) == body


def test_ready_limits_window_chunk_and_streams_are_honoured():
    gate = threading.Event()
    responses = {}

    def dispatch(method, path, query, headers, ip, chunk_bytes):
        responses[path] = StubResponse(200, {}, [bytes(16)] if path == '/data' else [], block_after=path != '/data')
        return responses[path]

    with FakeRelay() as relay, running_client(relay.url, dispatch, release=[gate]) as client:
        conn = relay.wait_conn(0)
        conn.send_ready(windowBytes=8, chunkBytes=4, maxStreams=2)
        wait_state(client, State.CONNECTED)
        conn.send(req(1, '/data'))
        assert conn.recv_text('res')['id'] == 1
        first = [conn.recv(), conn.recv()]
        assert [len(d[1]) for _, d in first] == [4, 4]
        assert drain(conn, 0.3) == []  # 8 bytes in flight: the stream waits
        conn.send({'type': 'ack', 'id': 1, 'bytes': 4})
        assert len(conn.recv()[1][1]) == 4
        assert drain(conn, 0.3) == []
        conn.send({'type': 'ack', 'id': 1, 'bytes': 4})
        assert len(conn.recv()[1][1]) == 4
        conn.send({'type': 'ack', 'id': 1, 'bytes': 100})
        assert conn.recv_text('end')['id'] == 1
        conn.send(req(2, '/hold-a'))
        conn.send(req(3, '/hold-b'))
        conn.send(req(4, '/hold-c'))
        seen = {}
        while 'err' not in seen:
            kind, data = conn.recv()
            if kind == 'text' and data['type'] == 'err':
                seen['err'] = data
        assert seen['err'] == {'type': 'err', 'code': 'too_many_streams', 'id': 4}
        for response in responses.values():
            response.closed.set()


@pytest.mark.parametrize('ready, expected', [
    ({'idleExpiryDays': 10**9}, {'idle_expiry_days': 3650}),
    ({'windowBytes': 10**12, 'chunkBytes': 10**12}, {'window_bytes': 8 * 1024 * 1024, 'chunk_bytes': 1024 * 1024}),
    ({'maxStreams': 10**6}, {'max_streams': 16}),
    ({'windowBytes': 1000, 'chunkBytes': 5000}, {'window_bytes': 1000, 'chunk_bytes': 1000}),
])
def test_ready_numbers_are_clamped_to_their_ceilings(ready, expected):
    frame = {'maxStreams': 4, 'windowBytes': 4096, 'chunkBytes': 512, 'idleExpiryDays': 30, **ready}
    limits = culvert_client._limits_from_ready(frame)
    assert all(getattr(limits, name) == value for name, value in expected.items())


def test_the_window_wait_outlasts_the_relay_stall_timer():
    assert culvert_client.WINDOW_WAIT_SECONDS > 60


def test_a_window_that_never_opens_ends_the_stream(monkeypatch):
    monkeypatch.setattr(culvert_client, 'WINDOW_WAIT_SECONDS', 0.3)
    stub = StubResponse(200, {}, [bytes(64)])
    with FakeRelay() as relay, running_client(relay.url, lambda *a: stub) as client:
        conn = relay.wait_conn(0)
        conn.send_ready(windowBytes=8, chunkBytes=4)
        wait_state(client, State.CONNECTED)
        conn.send(req(1))
        conn.recv_text('res')
        assert len(drain(conn, 0.1)) == 2
        wait_for(lambda: stub.closed.is_set(), what='the stalled response to close')
        rest = drain(conn, 0.3)
        assert not [d for k, d in rest if k == 'binary']
        assert [d for k, d in rest if k == 'text' and d.get('id') == 1 and d['type'] == 'end'] == []


def test_window_wait_wakes_on_cancel_and_leaves_other_streams_alone():
    responses = {}

    def dispatch(method, path, query, headers, ip, chunk_bytes):
        responses[path] = StubResponse(200, {}, [bytes(64)] if path == '/big' else [b'ok'])
        return responses[path]

    with FakeRelay() as relay, running_client(relay.url, dispatch) as client:
        conn = relay.wait_conn(0)
        conn.send_ready(windowBytes=8, chunkBytes=4)
        wait_state(client, State.CONNECTED)
        conn.send(req(1, '/big'))
        conn.recv_text('res')
        assert len(drain(conn, 0.3)) == 2  # two 4-byte frames, then blocked
        conn.send(req(2, '/small'))
        conn.send({'type': 'cancel', 'id': 1})
        wait_for(lambda: responses['/big'].closed.is_set(), what='the cancelled response to close')
        rest = drain(conn, 0.5)
        assert [d for k, d in rest if k == 'binary' and d[0] == 1] == []
        assert not [d for k, d in rest if k == 'text' and d.get('id') == 1]
        assert [d['type'] for k, d in rest if k == 'text' and d.get('id') == 2] == ['res', 'end']
        assert responses['/small'].close_calls >= 1


def test_cancel_never_touches_the_processing_queue(monkeypatch):
    touched = []
    for name, member in vars(ProcessingQueue).items():
        if callable(member) and not name.startswith('_'):
            monkeypatch.setattr(ProcessingQueue, name, lambda *a, _n=name, **k: touched.append(_n))
    stub = StubResponse(200, {}, [bytes(8)], block_after=True)
    with FakeRelay() as relay, running_client(relay.url, lambda *a: stub) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        conn.send(req(1))
        conn.recv_text('res')
        conn.send({'type': 'cancel', 'id': 1})
        wait_for(lambda: stub.closed.is_set(), what='the response to close')
        drain(conn, 0.3)
    assert touched == []


@pytest.mark.parametrize('how', ['socket_close', 'stop', 'err_frame'])
def test_a_blocked_stream_wakes_on_socket_close_stop_and_relay_err(how):
    stub = StubResponse(200, {}, [bytes(64)])
    waiter = Waiter(instant_calls=0)
    with FakeRelay() as relay, running_client(relay.url, lambda *a: stub, waiter=waiter) as client:
        conn = relay.wait_conn(0)
        conn.send_ready(windowBytes=8, chunkBytes=4)
        wait_state(client, State.CONNECTED)
        conn.send(req(1))
        conn.recv_text('res')
        assert len(drain(conn, 0.3)) == 2
        if how == 'socket_close':
            conn.close(1001)
        elif how == 'stop':
            client.stop()
        else:
            conn.send({'type': 'err', 'code': 'window_exceeded', 'id': 1})
        wait_for(lambda: stub.closed.is_set(), what='the blocked stream to stop')
        assert not [d for k, d in drain(conn, 0.2) if k == 'text' and d['type'] == 'end']


def test_eight_streams_interleave_byte_identical():
    def body(index):
        return bytes((index * 31 + j) % 251 for j in range(20_000 + index * 997))

    def dispatch(method, path, query, headers, ip, chunk_bytes):
        data = body(int(path[1:]))
        return StubResponse(200, {'content-length': str(len(data))}, [data[i:i + 1500] for i in range(0, len(data), 1500)])

    with FakeRelay() as relay, running_client(relay.url, dispatch) as client:
        conn = relay.wait_conn(0)
        conn.send_ready(chunkBytes=512, windowBytes=1 << 20)
        wait_state(client, State.CONNECTED)
        for stream_id in range(1, 9):
            conn.send(req(stream_id, f'/{stream_id}'))
        seen = frames_until_end(conn, range(1, 9))
        for stream_id in range(1, 9):
            joined = b''.join(seen[stream_id]['chunks'])
            assert hashlib.sha256(joined).digest() == hashlib.sha256(body(stream_id)).digest()
            assert max(map(len, seen[stream_id]['chunks'])) <= 512 and seen[stream_id]['res']['status'] == 200


def test_a_large_body_is_pulled_lazily_within_the_window():
    block, count, window, chunk = 65536, 96, 262144, 65536
    stub = StubResponse(200, {}, (bytes([i % 251]) * block for i in range(count)))
    with FakeRelay() as relay, running_client(relay.url, lambda *a: stub) as client:
        conn = relay.wait_conn(0)
        conn.send_ready(windowBytes=window, chunkBytes=chunk)
        wait_state(client, State.CONNECTED)
        conn.send(req(1))
        conn.recv_text('res')
        time.sleep(0.4)
        assert stub.pulled <= window // chunk + 1  # at most the window plus the piece in hand
        total = unacked = peak = 0
        digest = hashlib.sha256()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            kind, data = conn.recv(5)
            if kind == 'text':
                assert data['type'] == 'end'
                break
            assert len(data[1]) <= chunk
            total += len(data[1])
            unacked += len(data[1])
            peak = max(peak, unacked)
            digest.update(data[1])
            conn.send({'type': 'ack', 'id': 1, 'bytes': len(data[1])})
            unacked -= len(data[1])
        assert total == block * count and peak <= window
        expected = hashlib.sha256(b''.join(bytes([i % 251]) * block for i in range(count)))
        assert digest.digest() == expected.digest()


class _SpyWs:
    """Wraps the real client connection and records which thread sends."""

    def __init__(self, ws, senders):
        self._ws = ws
        self._senders = senders

    def send(self, data, **kwargs):
        self._senders.add(threading.get_ident())
        return self._ws.send(data, **kwargs)

    def __getattr__(self, name):
        return getattr(self._ws, name)


def test_all_socket_writes_come_from_one_thread_and_frames_stay_whole():
    senders = set()

    def dispatch(method, path, query, headers, ip, chunk_bytes):
        return StubResponse(200, {}, [bytes([int(path[1:])]) * 2000 for _ in range(10)])

    with FakeRelay() as relay, running_client(
            relay.url, dispatch, connect_fn=lambda uri, **kw: _SpyWs(ws_connect(uri, **kw), senders)) as client:
        conn = relay.wait_conn(0)
        conn.send_ready(chunkBytes=100, windowBytes=1 << 20)
        wait_state(client, State.CONNECTED)
        for stream_id in range(1, 9):
            conn.send(req(stream_id, f'/{stream_id}'))
        seen = frames_until_end(conn, range(1, 9))
        for stream_id in range(1, 9):
            assert set(b''.join(seen[stream_id]['chunks'])) == {stream_id}
            assert len(b''.join(seen[stream_id]['chunks'])) == 20_000
    assert len(senders) == 1


def test_a_stuck_socket_write_does_not_stop_the_reader():
    gate = threading.Event()
    stub = StubResponse(200, {}, [bytes(16)], block_after=True)

    class StuckWs(_SpyWs):
        def send(self, data, **kwargs):
            if isinstance(data, bytes):
                gate.wait(5)
                raise OSError('stuck')
            return self._ws.send(data, **kwargs)

    with FakeRelay() as relay, running_client(
            relay.url, lambda *a: stub, release=[gate],
            connect_fn=lambda uri, **kw: StuckWs(ws_connect(uri, **kw), set())) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        conn.send(req(1))
        conn.recv_text('res')
        conn.send({'type': 'cancel', 'id': 1})
        wait_for(lambda: stub.closed.is_set(), what='the cancel to be handled while a write is stuck')


def test_origin_failures_before_and_after_res():
    def dispatch(method, path, query, headers, ip, chunk_bytes):
        if path == '/raises':
            raise RuntimeError('boom')
        if path == '/failed':
            return StubResponse(500, {}, [], failed=True)

        def broken():
            yield b'abc'
            raise OSError('disk')

        stub = StubResponse(200, {}, [])
        stub.body = broken()
        return stub

    with FakeRelay() as relay, running_client(relay.url, dispatch) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        for stream_id, path in ((1, '/raises'), (2, '/failed'), (3, '/midway')):
            conn.send(req(stream_id, path))
        seen = frames_until_end(conn, [1, 2, 3])
        assert seen[1]['err'] == 'origin_error' and seen[1]['res'] is None
        assert seen[2]['err'] == 'origin_error' and seen[2]['res'] is None
        assert seen[3]['res'] and seen[3]['err'] == 'internal' and not seen[3]['end']


@pytest.mark.parametrize('method, status, chunks', [('HEAD', 200, [b'never']), ('GET', 304, []), ('GET', 204, [])])
def test_responses_without_a_body_send_res_then_end(method, status, chunks):
    stub = StubResponse(status, {'etag': '"a"'}, chunks)
    with FakeRelay() as relay, running_client(relay.url, lambda *a: stub) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        conn.send(req(1, method=method))
        seen = frames_until_end(conn, [1])[1]
        assert seen['res']['status'] == status and seen['chunks'] == [] and seen['end'] and stub.pulled == 0


def test_unknown_frames_fields_and_ids_are_ignored():
    with FakeRelay() as relay, running_client(relay.url, lambda *a: StubResponse(200, {}, [b'hi'])) as client:
        conn = relay.wait_conn(0)
        conn.send_ready(futureField=1)
        wait_state(client, State.CONNECTED)
        for frame in ({'type': 'ack', 'id': 99, 'bytes': 5}, {'type': 'cancel', 'id': 99},
                      {'type': 'err', 'code': 'unknown_id', 'id': 99}, {'type': 'rotated'},
                      {'type': 'from_the_future', 'x': 1}, {'type': 'ack', 'bytes': 1}, {'type': 'ack', 'id': 'x'},
                      {'type': 'ack', 'id': True, 'bytes': 1}, ['not', 'an', 'object']):
            conn.send(frame)
        conn.send('not json at all')
        conn.ws.send(b'\x00\x00\x00\x01binary from relay')
        conn.send({**req(1), 'extra': {'a': 1}})
        seen = frames_until_end(conn, [1])[1]
        assert seen['res']['status'] == 200 and b''.join(seen['chunks']) == b'hi'
        assert client.status.snapshot().state is State.CONNECTED


def test_malformed_req_gets_origin_error_and_duplicate_ids_are_ignored():
    stub = StubResponse(200, {}, [b'x'], block_after=True)
    calls = []

    def dispatch(*args):
        calls.append(args)
        return stub

    with FakeRelay() as relay, running_client(relay.url, dispatch) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        conn.send({'type': 'req', 'id': 5, 'method': 'GET'})
        assert conn.recv_text('err') == {'type': 'err', 'code': 'origin_error', 'id': 5}
        conn.send(req(1))
        conn.recv_text('res')
        conn.send(req(1))
        drain(conn, 0.2)
        assert len(calls) == 1
        stub.closed.set()


def test_dispatcher_receives_the_req_fields():
    calls = []

    def dispatch(*args):
        calls.append(args)
        return StubResponse(200, {}, [])

    with FakeRelay() as relay, running_client(relay.url, dispatch) as client:
        conn = relay.wait_conn(0)
        conn.send_ready(chunkBytes=777)
        wait_state(client, State.CONNECTED)
        conn.send({'type': 'req', 'id': 1, 'method': 'GET', 'path': '/a/b', 'query': 'key=k', 'headers': {'range': 'bytes=0-1'},
                   'clientIp': IP})
        frames_until_end(conn, [1])
        assert calls == [('GET', '/a/b', 'key=k', {'range': 'bytes=0-1'}, IP, 777)]


# shutdown

def test_stop_with_eight_blocked_streams_is_fast_and_leaves_no_threads():
    before = set(threading.enumerate())
    stubs = {}

    def dispatch(method, path, query, headers, ip, chunk_bytes):
        stubs[path] = StubResponse(200, {}, [bytes(64)])
        return stubs[path]

    with FakeRelay() as relay:
        client = CulvertClient(relay.url, Identity(TOKEN, SECRET, SLUG_KEY), dispatch, wait=Waiter())
        client.start()
        conn = relay.wait_conn(0)
        conn.send_ready(windowBytes=8, chunkBytes=4, maxStreams=8)
        wait_state(client, State.CONNECTED)
        for stream_id in range(1, 9):
            conn.send(req(stream_id, f'/{stream_id}'))
        wait_for(lambda: len(stubs) == 8 and all(s.pulled >= 1 for s in stubs.values()), what='all streams to start')
        assert len(drain(conn, 0.5)) >= 8
        started = time.monotonic()
        client.stop()
        assert time.monotonic() - started < 2.0
        assert all(s.closed.is_set() for s in stubs.values())
        assert conn.wait_closed() == 1000
        client.stop()  # idempotent
    wait_for(lambda: not [t for t in set(threading.enumerate()) - before if t.name.startswith('culvert')], what='client threads to exit')


def test_stop_before_start_and_twice_is_harmless():
    client = CulvertClient('http://127.0.0.1:1', Identity(TOKEN, SECRET, SLUG_KEY), lambda *a: None)
    client.stop()
    client.stop()


def test_stop_during_reconnect_wait_ends_the_thread():
    with FakeRelay([(503, {})]) as relay:
        client = CulvertClient(relay.url, Identity(TOKEN, SECRET, SLUG_KEY), lambda *a: None, rng=lambda: 0.5)
        client.start()
        wait_for(lambda: client.status.snapshot().state is State.RECONNECTING, what='a failed attempt')
        started = time.monotonic()
        client.stop()
        assert time.monotonic() - started < 2.0


def _idle_client():
    return CulvertClient('http://127.0.0.1:1', Identity(TOKEN, SECRET, SLUG_KEY), lambda *a: None)


def test_reconnect_now_ends_a_backoff_wait_early():
    client = _idle_client()
    timer = threading.Timer(0.1, client.reconnect_now)
    timer.start()
    started = time.monotonic()
    assert client._wait_or_wake(30) is False
    assert time.monotonic() - started < 5.0
    timer.join()


def test_reconnect_now_keeps_a_wait_the_relay_asked_for():
    client = _idle_client()
    client.status.set(State.LIMITED)
    client.reconnect_now()
    assert client._wake.is_set() is False


def test_reconnect_now_resets_the_backoff_count():
    client = _idle_client()
    client._failures = 6
    client.reconnect_now()
    assert client._failures == 0 and client._wake.is_set()


def _mute_pongs(conn):
    protocol = conn.ws.protocol
    send_frame = protocol.send_frame
    protocol.send_frame = lambda frame: None if frame.opcode is Opcode.PONG else send_frame(frame)


def test_reconnect_now_keeps_a_healthy_socket_and_its_streams(monkeypatch):
    stub = StubResponse(200, {}, [bytes(8)], block_after=True)
    seen = []
    real_ping = culvert_client.ws_connect

    class SpyWs(_SpyWs):
        def ping(self, *a, **k):
            event = self._ws.ping(*a, **k)
            seen.append(event)
            return event

    with FakeRelay() as relay, running_client(
            relay.url, lambda *a: stub, release=[stub.closed],
            connect_fn=lambda uri, **kw: SpyWs(real_ping(uri, **kw), set())) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        conn.send(req(1))
        conn.recv_text('res')
        client.reconnect_now()
        wait_for(lambda: seen and seen[0].is_set(), what='the pong')
        time.sleep(0.2)
        assert not conn.closed.is_set() and not stub.closed.is_set()
        assert len(relay.attempts) == 1 and client.status.snapshot().state is State.CONNECTED
        stub.closed.set()
        assert frames_until_end(conn, [1])[1]['end']


def test_reconnect_now_replaces_a_socket_that_stops_answering_pings(monkeypatch):
    monkeypatch.setattr(culvert_client, 'PROBE_TIMEOUT_SECONDS', 0.3)
    with FakeRelay() as relay, running_client(relay.url, waiter=Waiter(instant_calls=5)) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        _mute_pongs(conn)
        started = time.monotonic()
        client.reconnect_now()
        conn.wait_closed(3.0)
        relay.wait_conn(1, 3.0).send_ready()
        wait_state(client, State.CONNECTED)
        assert time.monotonic() - started < 3.0


# response head size

def test_an_oversized_response_head_answers_origin_error_and_logs_only_the_size(caplog):
    caplog.set_level(logging.INFO, logger='podcast.culvert.client')
    secret_value = 'x' * (culvert_client.MAX_TEXT_FRAME_BYTES + 1)
    big = StubResponse(200, {'Location': secret_value}, [b'body'])
    with FakeRelay() as relay, running_client(relay.url, lambda *a: big) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        conn.send(req(1))
        conn.send(req(2, method='HEAD'))
        seen = frames_until_end(conn, [1, 2])
        assert seen[1]['err'] == 'origin_error' and seen[1]['res'] is None and not seen[1]['chunks']
        assert seen[2]['err'] == 'origin_error'
    assert 'response head too large' in caplog.text and 'GET' in caplog.text
    assert secret_value not in caplog.text


def test_a_response_head_under_the_bound_is_still_sent():
    ok = StubResponse(200, {'Location': 'y' * 1000}, [b'body'])
    with FakeRelay() as relay, running_client(relay.url, lambda *a: ok) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        conn.send(req(1))
        assert frames_until_end(conn, [1])[1]['res']['status'] == 200


# secrets

def test_token_and_secret_never_reach_a_log_at_any_level(caplog):
    for name in ('', 'websockets', 'websockets.client', 'podcast.culvert.ws', 'podcast.culvert.client'):
        caplog.set_level(logging.DEBUG, logger=name)
    waiter = Waiter(instant_calls=1)
    with FakeRelay([None, (401, {'X-Culvert': 'secret_rejected'})]) as relay, \
            running_client(relay.url, lambda *a: StubResponse(), waiter=waiter) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        conn.send({'type': 'err', 'code': f'bad {SECRET}'})
        conn.close(4003)
        wait_state(client, State.SECRET_REJECTED)
        assert SECRET not in client.status.snapshot().last_error
    assert 'Culvert connected' in caplog.text
    assert TOKEN not in caplog.text and SECRET not in caplog.text


def test_the_websockets_logger_is_filtered_and_masks_hex_values(caplog):
    caplog.set_level(logging.DEBUG, logger='podcast.culvert.ws')
    header_value, path_value = 'c' * 64, 'd' * 64  # placeholders shaped like a secret and a token
    culvert_client.ws_logger.debug('> X-Culvert-Secret: %s', header_value)
    culvert_client.ws_logger.warning('handshake failed for %s', path_value)
    assert header_value not in caplog.text and path_value not in caplog.text
    assert 'handshake failed for [redacted]' in caplog.text


# status and identity

def test_status_starts_disabled_and_is_a_snapshot():
    status = CulvertStatus()
    snapshot = status.snapshot()
    assert snapshot.state is State.DISABLED and snapshot.last_error is None and snapshot.idle_expiry_days is None
    status.set(State.OFFLINE, 'http_503')
    assert snapshot.state is State.DISABLED and status.snapshot().last_error == 'http_503'
    status.set(State.CONNECTED)
    assert status.snapshot().last_error == 'http_503'


def test_the_client_has_no_identity_writers():
    for name in ('ensure_identity', 'reset_identity', 'begin_rotation', 'commit_rotation', 'abort_rotation'):
        assert not hasattr(culvert_client, name)


def test_a_drop_logs_the_close_code_and_reason_but_no_secret(caplog):
    caplog.set_level(logging.INFO, logger='podcast.culvert.client')
    waiter = Waiter(instant_calls=0)
    with FakeRelay() as relay, running_client(relay.url, waiter=waiter) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        conn.close(1011, 'relay busy')
        wait_state(client, State.RECONNECTING)
    assert "Culvert connection closed (code 1011, reason 'relay busy')" in caplog.text
    for value in (SECRET, TOKEN, relay.url):
        assert value not in caplog.text


def test_the_ready_contract_reaches_the_status():
    with FakeRelay() as relay, running_client(relay.url) as client:
        relay.wait_conn(0).send_ready(contract='0.2.0')
        wait_state(client, State.CONNECTED)
        assert client.status.snapshot().relay_contract == '0.2.0'


@pytest.mark.parametrize('reason', [SECRET, '/feed?key=' + SECRET, 'x' * 59 + SECRET])
def test_close_reasons_are_redacted_before_truncation(reason, caplog):
    caplog.set_level(logging.INFO, logger='podcast.culvert.client')
    with FakeRelay() as relay, running_client(relay.url, waiter=Waiter(instant_calls=0)) as client:
        conn = relay.wait_conn(0)
        conn.send_ready()
        wait_state(client, State.CONNECTED)
        conn.close(1011, reason)
        wait_state(client, State.RECONNECTING)
    assert 'Culvert connection closed' in caplog.text
    assert SECRET[:60] not in caplog.text
