"""The Culvert service follows the settings, runs only in the background leader and never writes identity values."""
import threading
from unittest.mock import MagicMock

import pytest

import culvert_identity
import culvert_lifecycle
from culvert_client import RotationOutcome, RotationResult
from culvert_identity import Identity
from culvert_lifecycle import CulvertService
from culvert_status import CulvertStatus, State
from tests.helper_fake_culvert import wait_for

HEX = {key: char * 64 for key, char in zip(culvert_identity.IDENTITY_KEYS, 'abc', strict=True)}


class FakeDb:
    def __init__(self, enabled=True, url='https://relay.example.com', values=None):
        self.settings = {'culvert_enabled': 'true' if enabled else 'false'}
        if url is not None:
            self.settings['culvert_server_url'] = url
        self.settings.update(HEX if values is None else values)
        self.reads = 0
        self.rows_reads = 0

    def get_setting(self, key):
        self.reads += 1
        return self.settings.get(key)

    def set_setting(self, key, value, is_default=False):
        self.settings[key] = value

    def settings_with_prefix(self, prefix):
        self.rows_reads += 1
        return {key: value for key, value in self.settings.items() if key.startswith(prefix)}

    def decode_secret(self, raw):
        return raw or None

    def clear_leaked_transaction(self, log, where):
        pass


class FakeClient:
    instances = []

    def __init__(self, url, identity, dispatcher, *, status, db=None):
        self.url, self.identity, self.dispatcher, self.status, self.db = url, identity, dispatcher, status, db
        self.identity_guard = threading.RLock()
        self.started = self.stopped = 0
        FakeClient.instances.append(self)

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1

    def rotate_secret(self):
        return RotationResult(RotationOutcome.ROTATED)


@pytest.fixture(autouse=True)
def _clients():
    FakeClient.instances = []


def service(db):
    return CulvertService(object(), db, status=CulvertStatus(), client_factory=FakeClient)


def test_enabling_starts_one_client_and_disabling_stops_it():
    db = FakeDb(enabled=False)
    svc = service(db)
    svc.reconcile()
    assert not FakeClient.instances and svc._status.snapshot().state is State.DISABLED
    db.settings['culvert_enabled'] = 'true'
    svc.reconcile()
    svc.reconcile()
    assert len(FakeClient.instances) == 1 and FakeClient.instances[0].started == 1
    assert FakeClient.instances[0].identity == Identity(*HEX.values())
    db.settings['culvert_enabled'] = 'false'
    svc.reconcile()
    assert FakeClient.instances[0].stopped == 1 and svc._status.snapshot().state is State.DISABLED


def test_changing_the_server_url_restarts_the_client():
    db = FakeDb()
    svc = service(db)
    svc.reconcile()
    db.settings['culvert_server_url'] = 'https://other.example.com'
    svc.reconcile()
    first, second = FakeClient.instances
    assert first.stopped == 1 and second.url == 'https://other.example.com' and second.started == 1


def test_a_changed_identity_restarts_the_client():
    db = FakeDb()
    svc = service(db)
    svc.reconcile()
    db.settings[culvert_identity.INSTANCE_SECRET_KEY] = 'd' * 64
    svc.reconcile()
    assert len(FakeClient.instances) == 2 and FakeClient.instances[0].stopped == 1


def test_a_rotation_committed_by_the_client_does_not_restart_it():
    db = FakeDb()
    svc = service(db)
    svc.reconcile()
    client = FakeClient.instances[0]
    with client.identity_guard:
        db.settings[culvert_identity.INSTANCE_SECRET_KEY] = 'd' * 64
        client.identity = client.identity._replace(instance_secret='d' * 64)
    svc.reconcile()
    assert len(FakeClient.instances) == 1 and client.stopped == 0


def test_the_client_is_given_the_database():
    db = FakeDb()
    svc = service(db)
    svc.reconcile()
    assert FakeClient.instances[0].db is db


def test_rotating_without_a_client_is_not_connected():
    svc = service(FakeDb())
    assert svc.rotate_secret().outcome is RotationOutcome.NOT_CONNECTED
    svc.reconcile()
    assert svc.rotate_secret() == RotationResult(RotationOutcome.ROTATED)


def test_an_unset_url_uses_the_default():
    svc = service(FakeDb(url=None))
    svc.reconcile()
    assert FakeClient.instances[0].url == 'https://culvert.minuspod.app'


def test_an_invalid_url_shows_offline_and_starts_nothing():
    class Rejecting(FakeClient):
        def __init__(self, *args, **kwargs):
            raise ValueError('invalid')

    svc = CulvertService(object(), FakeDb(), status=CulvertStatus(), client_factory=Rejecting)
    svc.reconcile()
    assert svc._status.snapshot().state is State.OFFLINE and svc._status.snapshot().last_error == 'bad_url'


def test_an_invalid_url_the_url_builder_rejects_starts_no_client():
    svc = service(FakeDb(url='http://relay.example.com'))
    svc.reconcile()
    snapshot = svc._status.snapshot()
    assert not FakeClient.instances and snapshot.state is State.OFFLINE and snapshot.last_error == 'bad_url'


def test_a_tick_reads_the_culvert_rows_once_and_skips_idle_requests():
    db = FakeDb()
    svc = service(db)
    svc.tick()
    svc.tick()
    assert db.rows_reads == 2 and db.reads == 0


def test_a_disabled_tick_does_not_decrypt_the_identity_again(monkeypatch):
    db = FakeDb(enabled=False)
    svc = service(db)
    svc.restore_history()
    svc.tick()
    loads = []
    real = culvert_lifecycle.load_identity
    monkeypatch.setattr(culvert_lifecycle, 'load_identity', lambda *a, **k: loads.append(1) or real(*a, **k))
    svc.tick()
    svc.tick()
    assert not loads
    db.settings[culvert_identity.ROUTE_TOKEN_KEY] = 'd' * 64
    svc.tick()
    assert len(loads) == 1


@pytest.mark.parametrize('values, error', [
    ({}, 'identity_missing'),
    ({culvert_identity.ROUTE_TOKEN_KEY: 'a' * 64}, 'identity_partial'),
    ({**HEX, culvert_identity.SLUG_KEY_KEY: 'not hex'}, 'identity_unreadable'),
])
def test_a_missing_partial_or_unreadable_identity_is_address_lost_and_nothing_is_written(values, error, monkeypatch):
    writers = {name: MagicMock(side_effect=AssertionError(f'{name} must not run'))
               for name in ('ensure_identity', 'reset_identity', 'begin_rotation', 'commit_rotation', 'abort_rotation')}
    for name, mock in writers.items():
        monkeypatch.setattr(culvert_identity, name, mock)
        monkeypatch.setattr(culvert_lifecycle, name, mock, raising=False)
    db = FakeDb(values=values)
    db.set_setting = db.set_secret = MagicMock(side_effect=AssertionError('identity must not be written'))
    svc = service(db)
    svc.reconcile()
    snapshot = svc._status.snapshot()
    assert snapshot.state is State.ADDRESS_LOST and snapshot.last_error == error
    assert not FakeClient.instances
    assert all(not mock.called for mock in writers.values())


def test_losing_the_identity_stops_a_running_client():
    db = FakeDb()
    svc = service(db)
    svc.reconcile()
    for key in culvert_identity.IDENTITY_KEYS:
        del db.settings[key]
    svc.reconcile()
    assert FakeClient.instances[0].stopped == 1 and svc._status.snapshot().state is State.ADDRESS_LOST


def test_stop_is_final():
    svc = service(FakeDb())
    svc.reconcile()
    svc.stop()
    svc.reconcile()
    assert len(FakeClient.instances) == 1 and FakeClient.instances[0].stopped == 1


def test_the_loop_reconciles_until_shutdown_and_then_stops_the_client():
    db = FakeDb()
    svc = service(db)
    shutdown = threading.Event()
    thread = threading.Thread(target=culvert_lifecycle.culvert_loop, args=(object(), db, shutdown, svc), name='test-culvert-loop')
    thread.start()
    try:
        wait_for(lambda: FakeClient.instances, what='the client to start')
    finally:
        shutdown.set()
        thread.join(5)
    assert not thread.is_alive() and FakeClient.instances[0].stopped == 1


def test_stop_active_closes_the_running_service():
    db = FakeDb()
    svc = service(db)
    shutdown = threading.Event()
    thread = threading.Thread(target=culvert_lifecycle.culvert_loop, args=(object(), db, shutdown, svc), name='test-culvert-loop')
    thread.start()
    try:
        wait_for(lambda: FakeClient.instances, what='the client to start')
        culvert_lifecycle.stop_active()
        assert FakeClient.instances[0].stopped == 1
    finally:
        shutdown.set()
        thread.join(5)


def test_the_dispatcher_is_bound_to_the_app_db_and_slug_key():
    svc = service(FakeDb())
    svc.reconcile()
    partial = FakeClient.instances[0].dispatcher
    assert partial.args[2] == HEX[culvert_identity.SLUG_KEY_KEY] and partial.func is culvert_lifecycle.dispatch
