"""Culvert status and rotation requests cross workers through the settings table."""
import json
import threading
from datetime import timedelta

import pytest

import culvert_identity
import secrets_crypto
import culvert_status_store as store
from culvert_client import RotationOutcome, RotationResult
from culvert_lifecycle import CulvertService
from culvert_status import CulvertStatus, State
from tests.conftest import _new_isolated_database
from utils.time import ISO_FORMAT, utc_now


@pytest.fixture
def pair(temp_db, temp_dir):
    """Two handles on one database file, standing in for the leader and another worker."""
    other = _new_isolated_database(temp_dir)
    yield temp_db, other


def _identity_fingerprint(db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-culvert-status')
    secrets_crypto.reset_cache()
    return store.fingerprint(culvert_identity.ensure_identity(db).identity)


def publish(db, status):
    store.StatusPublisher(db).publish(status.snapshot(), 'abc')


def test_another_worker_reads_what_the_leader_published(pair):
    leader, worker = pair
    status = CulvertStatus()
    status.connected(21)
    status.set(State.OFFLINE, 'connect_OSError')
    publish(leader, status)
    view = store.status_view(worker, True, True)
    assert view['state'] == 'offline' and view['lastError'] == 'connect_OSError'
    assert view['idleExpiryDays'] == 21 and view['lastConnectedAt']
    assert 'abc' not in json.dumps(view)


def test_a_silent_leader_reads_as_unknown(pair):
    leader, worker = pair
    publish(leader, CulvertStatus(State.CONNECTED))
    old = (utc_now() - timedelta(seconds=store.STALE_SECONDS + 5)).strftime(ISO_FORMAT)
    leader.set_setting(store.STATUS_SETTING, json.dumps({'state': 'connected', 'observedAt': old}))
    assert store.status_view(worker, True, True)['state'] == 'unknown'
    assert store.status_view(worker, False, True)['state'] == 'disabled'


def test_disabled_expiry_is_last_connect_plus_idle_days(pair):
    leader, worker = pair
    leader.set_setting(store.STATUS_SETTING, json.dumps({
        'state': 'disabled', 'lastConnectedAt': '2026-03-01T12:00:00Z', 'idleExpiryDays': 14,
        'observedAt': '2026-03-02T00:00:00Z'}))
    assert store.status_view(worker, False, True)['expiresAt'] == '2026-03-15T12:00:00Z'
    assert store.status_view(worker, False, False)['expiresAt'] is None
    assert store.status_view(worker, True, True)['expiresAt'] is None


@pytest.mark.parametrize('days', [10**9, 2**70, 3651])
def test_out_of_range_stored_idle_expiry_is_clamped_on_load_and_view(pair, days):
    leader, worker = pair
    leader.set_setting(store.STATUS_SETTING, json.dumps({
        'state': 'disabled', 'lastConnectedAt': '2026-03-01T12:00:00Z', 'idleExpiryDays': days,
        'identity': 'abc', 'observedAt': '2026-03-02T00:00:00Z'}))
    assert store.load_history(worker, 'abc') == ('2026-03-01T12:00:00Z', 3650, None)
    view = store.status_view(worker, False, True)
    assert view['idleExpiryDays'] == 3650 and view['expiresAt']


def test_expiry_past_the_last_representable_date_is_none_not_an_error():
    assert store._expires_at('9999-12-31T00:00:00Z', 3650) is None


def test_publisher_skips_unchanged_status_until_the_heartbeat(temp_db):
    status = CulvertStatus(State.CONNECTING)
    publisher = store.StatusPublisher(temp_db)
    publisher.publish(status.snapshot(), 'abc')
    first = temp_db.get_setting(store.STATUS_SETTING)
    publisher.publish(status.snapshot(), 'abc')
    assert temp_db.get_setting(store.STATUS_SETTING) == first
    status.set(State.CONNECTED)
    publisher.publish(status.snapshot(), 'abc')
    assert json.loads(temp_db.get_setting(store.STATUS_SETTING))['state'] == 'connected'


def test_publisher_writes_the_heartbeat_only_while_enabled(temp_db, monkeypatch):
    now = [utc_now()]
    monkeypatch.setattr(store, 'utc_now', lambda: now[0])
    status = CulvertStatus(State.DISABLED)
    publisher = store.StatusPublisher(temp_db)
    publisher.publish(status.snapshot(), None)
    first = temp_db.get_setting(store.STATUS_SETTING)
    now[0] += timedelta(seconds=store.HEARTBEAT_SECONDS + 1)
    publisher.publish(status.snapshot(), None)
    assert temp_db.get_setting(store.STATUS_SETTING) == first
    status.set(State.CONNECTING)
    publisher.publish(status.snapshot(), None)
    second = temp_db.get_setting(store.STATUS_SETTING)
    assert second != first
    now[0] += timedelta(seconds=store.HEARTBEAT_SECONDS + 1)
    publisher.publish(status.snapshot(), None)
    assert temp_db.get_setting(store.STATUS_SETTING) != second


def test_current_state_matches_the_status_view(pair):
    leader, worker = pair
    publish(leader, CulvertStatus(State.CONNECTED))
    for enabled in (True, False):
        assert store.current_state(worker, enabled) == store.status_view(worker, enabled, True)['state']


def test_rotation_request_needs_a_connected_leader_and_is_single_flight(pair):
    leader, worker = pair
    assert store.request_rotation(worker) == 'not_connected'
    publish(leader, CulvertStatus(State.CONNECTED))
    assert store.request_rotation(worker) == 'accepted'
    assert store.request_rotation(leader) == 'busy'
    request_id = store.claim_rotation(leader)
    assert request_id and store.claim_rotation(leader) is None
    assert store.rotation_view(worker)['status'] == 'running'
    store.finish_rotation(leader, request_id, 'rotated', None)
    view = store.rotation_view(worker)
    assert view['status'] == 'done' and view['outcome'] == 'rotated' and 'requestId' not in view
    assert store.request_rotation(worker) == 'accepted'


def test_an_abandoned_request_expires(pair):
    leader, worker = pair
    old = (utc_now() - timedelta(seconds=store.REQUEST_EXPIRY_SECONDS + 5)).strftime(ISO_FORMAT)
    leader.set_setting(store.ROTATE_SETTING, json.dumps({'requestId': 'x', 'status': 'running', 'requestedAt': old}))
    view = store.rotation_view(worker)
    assert view['status'] == 'done' and view['outcome'] == 'failed' and view['reason'] == 'expired'


def test_reconnect_request_is_served_once_and_a_stale_one_is_dropped(pair):
    leader, worker = pair
    assert store.claim_reconnect(leader) is False
    store.request_reconnect(worker)
    assert store.claim_reconnect(leader) is True
    assert store.claim_reconnect(leader) is False
    old = (utc_now() - timedelta(seconds=store.REQUEST_EXPIRY_SECONDS + 5)).strftime(ISO_FORMAT)
    leader.set_setting(store.RECONNECT_SETTING, json.dumps({'requestId': 'x', 'requestedAt': old}))
    assert store.claim_reconnect(leader) is False
    assert leader.get_setting(store.RECONNECT_SETTING) in (None, '')


class RotatingClient:
    def __init__(self, *args, **kwargs):
        self.identity_guard = threading.RLock()
        self.identity = args[1]

    def start(self):
        pass

    def stop(self):
        pass

    def rotate_secret(self):
        return RotationResult(RotationOutcome.ROTATED)


def test_the_leader_tick_publishes_and_serves_a_queued_rotation(pair, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-culvert-status')
    import secrets_crypto
    secrets_crypto.reset_cache()
    leader, worker = pair
    culvert_identity.ensure_identity(leader)
    leader.set_setting('culvert_enabled', 'true', is_default=False)
    service = CulvertService(object(), leader, status=CulvertStatus(), client_factory=RotatingClient)
    service.tick()
    service._status.connected(30)
    service.tick()
    assert store.status_view(worker, True, True)['state'] == 'connected'
    assert store.request_rotation(worker) == 'accepted'
    service.tick()
    service._rotation_thread.join(5)
    view = store.status_view(worker, True, True)['rotation']
    assert view['status'] == 'done' and view['outcome'] == 'rotated'


def test_history_survives_a_restart_and_is_dropped_with_the_address(pair, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-culvert-status')
    import secrets_crypto
    secrets_crypto.reset_cache()
    leader, _ = pair
    culvert_identity.ensure_identity(leader)
    first = CulvertService(object(), leader, status=CulvertStatus(), client_factory=RotatingClient)
    first.restore_history()
    first._status.connected(30)
    first.tick()
    second = CulvertService(object(), leader, status=CulvertStatus(), client_factory=RotatingClient)
    second.restore_history()
    assert second._status.snapshot().idle_expiry_days == 30
    culvert_identity.reset_identity(leader)
    second.tick()
    assert second._status.snapshot().last_connected_at is None


class ReconnectingClient(RotatingClient):
    reconnects = 0

    def reconnect_now(self):
        type(self).reconnects += 1


def test_leader_tick_wakes_the_client_for_a_reconnect_request(pair, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-culvert-status')
    import secrets_crypto
    secrets_crypto.reset_cache()
    leader, worker = pair
    culvert_identity.ensure_identity(leader)
    leader.set_setting('culvert_enabled', 'true')
    service = CulvertService(object(), leader, status=CulvertStatus(), client_factory=ReconnectingClient)
    ReconnectingClient.reconnects = 0
    service.tick()
    assert ReconnectingClient.reconnects == 0
    store.request_reconnect(worker)
    service.tick()
    service.tick()
    assert ReconnectingClient.reconnects == 1


@pytest.mark.parametrize('contract, expected', [
    ('0.1.0', False), ('0.2.0', True), ('0.10.0', True), ('1.0.0', False), ('junk', False), (None, False)])
def test_add_page_needs_a_reported_contract_of_0_2_0_or_newer_in_the_same_major(pair, contract, expected, monkeypatch):
    leader, worker = pair
    address = _identity_fingerprint(leader, monkeypatch)
    status = CulvertStatus()
    status.connected(21, contract)
    store.StatusPublisher(leader).publish(status.snapshot(), address)
    assert store.status_view(worker, True, True)['addPage'] is expected
    assert store.add_page(worker, True) is expected
    assert store.status_view(worker, False, True)['addPage'] is False
    assert store.load_history(worker, address)[2] == contract


def test_add_page_is_false_once_the_address_changes_until_the_leader_republishes(pair, monkeypatch):
    leader, worker = pair
    status = CulvertStatus()
    status.connected(21, '0.2.0')
    store.StatusPublisher(leader).publish(status.snapshot(), _identity_fingerprint(leader, monkeypatch))
    assert store.add_page(worker, True) is True
    culvert_identity.reset_identity(leader)
    assert store.add_page(worker, True) is False
    assert store.status_view(worker, True, True)['addPage'] is False


def test_add_page_is_false_before_the_leader_reports_anything(pair):
    assert store.status_view(pair[1], True, True)['addPage'] is False


def test_forgetting_the_connection_forgets_the_relay_contract():
    status = CulvertStatus()
    status.connected(21, '0.2.0')
    status.forget_connection()
    assert status.snapshot().relay_contract is None


def test_expired_pending_rotation_is_not_executed(pair):
    leader, worker = pair
    publish(leader, CulvertStatus(State.CONNECTED))
    assert store.request_rotation(worker) == 'accepted'
    row = json.loads(leader.get_setting(store.ROTATE_SETTING))
    row['requestedAt'] = (utc_now() - timedelta(
        seconds=store.REQUEST_EXPIRY_SECONDS + 5)).strftime(ISO_FORMAT)
    leader.set_setting(store.ROTATE_SETTING, json.dumps(row))
    assert store.claim_rotation(leader) is None
    assert store.rotation_view(worker)['reason'] == 'expired'
    assert store.request_rotation(worker) == 'accepted'
    assert store.claim_rotation(leader) is not None
