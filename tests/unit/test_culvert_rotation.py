"""Instance-secret rotation: the two-step exchange, the unknown outcome and the next-connect resolution."""
import logging
import threading

import pytest

import culvert_identity as ident
from culvert_client import CulvertClient, RotationOutcome
from culvert_identity import Identity, PendingState
from culvert_lifecycle import CulvertService
from culvert_status import CulvertStatus, State
from tests.helper_fake_culvert import (
    SECRET, SLUG_KEY, TOKEN, FakeRelay, StubResponse, Waiter, _no_proxy, running_client, wait_for, wait_state,  # noqa: F401
)
from tests.unit.test_culvert_client import drain, frames_until_end, req

REJECTED = (401, {'X-Culvert': 'secret_rejected'})
OLD = Identity(TOKEN, SECRET, SLUG_KEY)
FAST = 0.4  # rotate timeout for tests that expect it to pass


@pytest.fixture
def db(encrypted_db):
    for key, value in zip(ident.IDENTITY_KEYS, OLD, strict=True):
        encrypted_db.set_secret(key, value)
    return encrypted_db


class Rotation:
    """rotate_secret() on its own thread, since it blocks until the relay answers."""

    def __init__(self, client):
        self.result = None
        self._thread = threading.Thread(target=self._run, args=(client,), name='test-rotate', daemon=True)
        self._thread.start()

    def _run(self, client):
        self.result = client.rotate_secret()

    def wait(self, timeout=10.0):
        self._thread.join(timeout)
        assert not self._thread.is_alive(), 'rotate_secret did not return'
        return self.result


def stored(db):
    return ident.load_identity(db)


def open_client(relay, db, **kwargs):
    kwargs.setdefault('rotate_timeout', 5.0)
    return running_client(relay.url, lambda *a: StubResponse(), db=db, **kwargs)


def connect(relay, client, index=0):
    conn = relay.wait_conn(index)
    conn.send_ready()
    wait_state(client, State.CONNECTED)
    return conn


def begin(relay, client, db):
    """Start a rotation and return it with the rotate frame the relay received."""
    rotation = Rotation(client)
    frame = relay.wait_conn(0).recv_text('rotate')
    return rotation, frame['secret']


def test_rotated_persists_the_new_secret_and_keeps_the_socket(db):
    with FakeRelay() as relay, open_client(relay, db) as client:
        conn = connect(relay, client)
        rotation, candidate = begin(relay, client, db)
        during = stored(db)
        assert during.identity == OLD and during.pending == candidate and client.status.snapshot().rotation_pending
        conn.send({'type': 'rotated'})
        assert rotation.wait().outcome is RotationOutcome.ROTATED
        after = stored(db)
        assert after.identity == OLD._replace(instance_secret=candidate) and after.pending_state is PendingState.NONE
        assert client.identity == after.identity and not client.status.snapshot().rotation_pending
        assert len(relay.conns) == 1 and not conn.closed.is_set()
        assert client.status.snapshot().state is State.CONNECTED


def test_rotate_failed_persists_nothing_and_the_socket_serves_on(db):
    with FakeRelay() as relay, open_client(relay, db) as client:
        conn = connect(relay, client)
        rotation, _ = begin(relay, client, db)
        conn.send({'type': 'err', 'code': 'rotate_failed'})
        result = rotation.wait()
        assert result.outcome is RotationOutcome.FAILED and result.reason == 'relay_rejected'
        after = stored(db)
        assert after.identity == OLD and after.pending_state is PendingState.NONE and client.identity == OLD
        assert not client.status.snapshot().rotation_pending
        conn.send(req(1))
        assert frames_until_end(conn, [1])[1]['end']
        assert len(relay.conns) == 1 and not conn.closed.is_set()


def test_rotate_failed_with_a_stream_id_fails_the_rotation_and_spares_the_stream(db):
    gate = threading.Event()

    def dispatch(method, path, query, headers, ip, chunk_bytes):
        return StubResponse(200, {}, [b'a' * 10], block_after=True)

    with FakeRelay() as relay, running_client(relay.url, dispatch, db=db, release=[gate], rotate_timeout=5.0) as client:
        conn = connect(relay, client)
        conn.send(req(5))
        wait_for(lambda: 5 in client._session._streams, what='stream 5')
        rotation, _ = begin(relay, client, db)
        conn.send({'type': 'err', 'code': 'rotate_failed', 'id': 5})
        result = rotation.wait(timeout=2.0)
        assert result.outcome is RotationOutcome.FAILED and result.reason == 'relay_rejected'
        assert not client._session._streams[5].cancelled


def test_a_rotation_does_not_restart_the_client_under_the_lifecycle(db):
    db.set_setting('culvert_enabled', 'true', is_default=False)
    waiter = Waiter(instant_calls=0)
    made = []

    def factory(*args, **kwargs):
        made.append(CulvertClient(*args, wait=waiter, rng=lambda: 0.5, rotate_timeout=5.0, **kwargs))
        waiter.client = made[-1]
        return made[-1]

    with FakeRelay() as relay:
        db.set_setting('culvert_server_url', relay.url, is_default=False)
        service = CulvertService(object(), db, status=CulvertStatus(), client_factory=factory)
        try:
            service.reconcile()
            client = made[0]
            conn = connect(relay, client)
            rotation, _ = begin(relay, client, db)
            conn.send({'type': 'rotated'})
            assert rotation.wait().outcome is RotationOutcome.ROTATED
            service.reconcile()
            service.reconcile()
            assert made == [client] and not conn.closed.is_set() and len(relay.attempts) == 1
        finally:
            waiter.release()
            service.stop()


def test_the_lifecycle_rotates_the_running_client(db):
    db.set_setting('culvert_enabled', 'true', is_default=False)
    waiter = Waiter(instant_calls=0)
    with FakeRelay() as relay:
        db.set_setting('culvert_server_url', relay.url, is_default=False)
        service = CulvertService(object(), db, status=CulvertStatus(),
                                 client_factory=lambda *a, **k: CulvertClient(*a, wait=waiter, **k))
        assert service.rotate_secret().outcome is RotationOutcome.NOT_CONNECTED
        try:
            service.reconcile()
            conn = relay.wait_conn(0)
            conn.send_ready()
            wait_for(lambda: service._status.snapshot().state is State.CONNECTED, what='connected')
            outcome = []
            thread = threading.Thread(target=lambda: outcome.append(service.rotate_secret()), name='test-rotate')
            thread.start()
            conn.recv_text('rotate')
            conn.send({'type': 'rotated'})
            thread.join(10)
            assert outcome and outcome[0].outcome is RotationOutcome.ROTATED
        finally:
            waiter.release()
            service.stop()


# unknown outcome

def drop_after_rotate(relay, client, db, waiter):
    """Drop mid-rotation, assert the unsettled state, then open the reconnect gate."""
    rotation, candidate = begin(relay, client, db)
    relay.wait_conn(0).close(1011)
    result = rotation.wait()
    assert result.outcome is RotationOutcome.UNKNOWN
    after = stored(db)
    assert after.identity == OLD and after.pending == candidate and client.identity == OLD
    waiter.release()
    return candidate


def test_a_drop_keeps_the_candidate_and_the_relay_accepting_the_old_secret_clears_it(db):
    waiter = Waiter(instant_calls=0)  # holds the reconnect until the test releases it
    with FakeRelay([None, None]) as relay, open_client(relay, db, waiter=waiter) as client:
        connect(relay, client)
        drop_after_rotate(relay, client, db, waiter)
        relay.wait_attempts(2)
        assert relay.attempts[1]['x-culvert-secret'] == SECRET
        connect(relay, client, 1)
        wait_for(lambda: stored(db).pending_state is PendingState.NONE, what='the pending secret to clear')
        assert stored(db).identity == OLD and client.identity == OLD and not client.status.snapshot().rotation_pending


def test_a_drop_then_old_rejected_and_pending_accepted_promotes_it(db):
    waiter = Waiter(instant_calls=0)
    with FakeRelay([None, REJECTED, None]) as relay, open_client(relay, db, waiter=waiter) as client:
        connect(relay, client)
        candidate = drop_after_rotate(relay, client, db, waiter)
        relay.wait_attempts(3)
        assert [a['x-culvert-secret'] for a in relay.attempts[1:]] == [SECRET, candidate]
        connect(relay, client, 1)
        promoted = OLD._replace(instance_secret=candidate)
        wait_for(lambda: stored(db).identity == promoted and stored(db).pending_state is PendingState.NONE,
                 what='the pending secret to be promoted')
        assert client.identity == promoted and not client.terminal


def test_a_drop_then_both_secrets_rejected_is_secret_rejected_and_keeps_both(db):
    waiter = Waiter(instant_calls=0)
    with FakeRelay([None, REJECTED, REJECTED]) as relay, open_client(relay, db, waiter=waiter) as client:
        connect(relay, client)
        candidate = drop_after_rotate(relay, client, db, waiter)
        wait_state(client, State.SECRET_REJECTED)
        wait_for(lambda: client.terminal, what='the client to stop retrying')
        after = stored(db)
        assert after.identity == OLD and after.pending == candidate
        assert len(relay.attempts) == 3 and client.status.snapshot().rotation_pending


def test_a_timeout_is_unknown_and_reconnecting_settles_it(db):
    waiter = Waiter(instant_calls=0)
    with FakeRelay([None, None]) as relay, open_client(relay, db, waiter=waiter, rotate_timeout=FAST) as client:
        conn = connect(relay, client)
        rotation, candidate = begin(relay, client, db)
        result = rotation.wait()
        assert result.outcome is RotationOutcome.UNKNOWN and result.reason == 'timeout'
        assert stored(db).pending == candidate
        conn.wait_closed()
        waiter.release()
        relay.wait_attempts(2)
        connect(relay, client, 1)
        wait_for(lambda: stored(db).pending_state is PendingState.NONE, what='the pending secret to clear')


def test_stopping_the_client_during_a_rotation_is_unknown(db):
    with FakeRelay() as relay, open_client(relay, db) as client:
        connect(relay, client)
        rotation, candidate = begin(relay, client, db)
        client.stop()
        assert rotation.wait().outcome is RotationOutcome.UNKNOWN
        assert stored(db).pending == candidate


@pytest.mark.parametrize('handshakes, expect_promoted', [([None], False), ([REJECTED, None], True)])
def test_a_new_client_with_a_pending_value_on_disk_resolves_it_on_connect(db, handshakes, expect_promoted):
    candidate = ident.begin_rotation(db)
    identity = ident.load_identity(db).identity
    with FakeRelay(handshakes) as relay, open_client(relay, db, identity=identity,
                                                     waiter=Waiter(instant_calls=1)) as client:
        relay.wait_attempts(len(handshakes))
        connect(relay, client)
        wait_for(lambda: stored(db).pending_state is PendingState.NONE, what='the pending secret to be settled')
        want = OLD._replace(instance_secret=candidate) if expect_promoted else OLD
        assert stored(db).identity == want and client.identity == want
        sent = [a['x-culvert-secret'] for a in relay.attempts]
        assert sent == ([SECRET, candidate] if expect_promoted else [SECRET])


def test_an_unreadable_pending_value_is_never_touched_and_connect_uses_the_current_secret(db):
    db.set_setting(ident.PENDING_SECRET_KEY, 'enc:v1:not-a-real-envelope', is_default=False)
    with FakeRelay() as relay, open_client(relay, db) as client:
        conn = connect(relay, client)
        assert relay.attempts[0]['x-culvert-secret'] == SECRET and client.status.snapshot().rotation_pending
        assert Rotation(client).wait().outcome is RotationOutcome.BUSY
        assert drain(conn) == []
    assert db.get_setting(ident.PENDING_SECRET_KEY) == 'enc:v1:not-a-real-envelope'


# refusals

def test_a_second_rotation_while_one_is_pending_is_busy(db):
    with FakeRelay() as relay, open_client(relay, db) as client:
        conn = connect(relay, client)
        first, candidate = begin(relay, client, db)
        second = Rotation(client).wait()
        assert second.outcome is RotationOutcome.BUSY and stored(db).pending == candidate
        conn.send({'type': 'rotated'})
        assert first.wait().outcome is RotationOutcome.ROTATED
        assert [f for kind, f in drain(conn) if kind == 'text' and f['type'] == 'rotate'] == []


def test_rotating_without_a_connection_is_not_connected(db):
    with FakeRelay() as relay, open_client(relay, db) as client:
        relay.wait_attempts(1)  # accepted at the handshake but no ready frame yet
        assert client.rotate_secret().outcome is RotationOutcome.NOT_CONNECTED
        assert stored(db).pending_state is PendingState.NONE
    assert client.rotate_secret().outcome is RotationOutcome.NOT_CONNECTED


def test_a_client_without_a_store_cannot_rotate():
    with FakeRelay() as relay, running_client(relay.url) as client:
        connect(relay, client)
        assert client.rotate_secret().outcome is RotationOutcome.FAILED


def test_no_encryption_refuses_before_anything_is_sent(db, monkeypatch):
    with FakeRelay() as relay, open_client(relay, db) as client:
        conn = connect(relay, client)
        monkeypatch.setattr(ident, 'crypto_available', lambda: False)
        result = client.rotate_secret()
        assert result.outcome is RotationOutcome.FAILED and result.reason == 'encryption_unavailable'
        assert drain(conn) == []
    monkeypatch.undo()
    assert stored(db).pending_state is PendingState.NONE


def test_an_identity_that_is_not_ok_refuses_before_anything_is_sent(db):
    with FakeRelay() as relay, open_client(relay, db) as client:
        conn = connect(relay, client)
        db.clear_setting(ident.SLUG_KEY_KEY)
        result = client.rotate_secret()
        assert result.outcome is RotationOutcome.FAILED and result.reason == 'identity_partial'
        assert drain(conn) == []
        assert db.get_setting(ident.PENDING_SECRET_KEY) is None


def test_a_failed_local_commit_after_rotated_is_unknown_and_keeps_the_pending_value(db, monkeypatch):
    with FakeRelay() as relay, open_client(relay, db) as client:
        conn = connect(relay, client)
        rotation, candidate = begin(relay, client, db)
        monkeypatch.setattr(ident, 'commit_rotation', lambda *a: (_ for _ in ()).throw(RuntimeError('boom')))
        conn.send({'type': 'rotated'})
        result = rotation.wait()
        assert result.outcome is RotationOutcome.UNKNOWN and result.reason == 'store_failed'
        assert stored(db).pending == candidate and client.identity == OLD


# streams and logs

def test_a_rotation_during_eight_streams_leaves_them_alone(db):
    gate = threading.Event()

    def dispatch(method, path, query, headers, ip, chunk_bytes):
        return StubResponse(200, {}, [b'a' * 100, b'b' * 100], on_chunk=lambda chunk: gate.wait(10))

    with FakeRelay() as relay, running_client(relay.url, dispatch, db=db, release=[gate], rotate_timeout=5.0) as client:
        conn = connect(relay, client)
        for stream_id in range(1, 9):
            conn.send(req(stream_id, f'/{stream_id}'))
        wait_for(lambda: len(client._session._streams) == 8, what='eight open streams')
        rotation, _ = begin(relay, client, db)
        conn.send({'type': 'rotated'})
        assert rotation.wait().outcome is RotationOutcome.ROTATED
        gate.set()
        seen = frames_until_end(conn, range(1, 9))
        assert all(s['end'] and b''.join(s['chunks']) == b'a' * 100 + b'b' * 100 for s in seen.values())
        assert len(relay.conns) == 1 and not conn.closed.is_set()


def test_no_secret_reaches_a_log_during_a_rotation_at_debug(db, caplog):
    for name in ('', 'websockets', 'websockets.client', 'podcast.culvert.ws', 'podcast.culvert.client'):
        caplog.set_level(logging.DEBUG, logger=name)
    with FakeRelay([None, REJECTED, None]) as relay, open_client(relay, db, waiter=Waiter(instant_calls=1)) as client:
        conn = connect(relay, client)
        rotation, candidate = begin(relay, client, db)
        conn.send({'type': 'err', 'code': f'bad {candidate}'})
        conn.send({'type': 'err', 'code': 'rotate_failed'})
        assert rotation.wait().outcome is RotationOutcome.FAILED
        second = Rotation(client)
        frame = conn.recv_text('rotate')['secret']
        conn.close(1011)
        assert second.wait().outcome is RotationOutcome.UNKNOWN
        connect(relay, client, 1)
        wait_for(lambda: client.identity.instance_secret == frame, what='the pending secret to be promoted')
    assert 'Culvert connected' in caplog.text
    for value in (SECRET, TOKEN, candidate, frame):
        assert value not in caplog.text
    snapshot = repr(client.status.snapshot())
    assert SECRET not in snapshot and frame not in snapshot


def test_a_confirmed_rotation_logs_one_info_line_without_the_secret(db, caplog):
    caplog.set_level(logging.INFO, logger='podcast.culvert.client')
    with FakeRelay() as relay, open_client(relay, db) as client:
        conn = connect(relay, client)
        rotation, candidate = begin(relay, client, db)
        conn.send({'type': 'rotated'})
        assert rotation.wait().outcome is RotationOutcome.ROTATED
    lines = [r for r in caplog.records if 'rotat' in r.getMessage()]
    assert [(r.levelno, r.getMessage()) for r in lines] == [(logging.INFO, 'Culvert secret rotated')]
    assert candidate not in caplog.text and SECRET not in caplog.text


def test_a_rejected_or_timed_out_rotation_logs_a_warning_without_the_secret(db, caplog):
    caplog.set_level(logging.INFO, logger='podcast.culvert.client')
    with FakeRelay([None, None]) as relay, open_client(relay, db, rotate_timeout=FAST, waiter=Waiter(instant_calls=1)) as client:
        conn = connect(relay, client)
        rotation, candidate = begin(relay, client, db)
        conn.send({'type': 'err', 'code': 'rotate_failed'})
        assert rotation.wait().outcome is RotationOutcome.FAILED
        second = Rotation(client)
        frame = conn.recv_text('rotate')['secret']
        assert second.wait().reason == 'timeout'
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == ['Culvert secret rotation failed (relay_rejected)', 'Culvert secret rotation unknown (timeout)']
    for value in (candidate, frame, SECRET):
        assert value not in caplog.text
