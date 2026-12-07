"""The AdSieve contract check: the compatibility rule, the hourly cached /health read and the pause."""
import json
from datetime import timedelta

import pytest

import community_client
import community_contract as contract
import community_outbox as outbox
import community_reachability as reach
import community_consent
import community_status
import secrets_crypto
from community_client import Result
from database import Database
from tests.unit.adsieve_fixtures import load_body
from tests.unit.test_community_outbox import FakeClient as OutboxClient, queue_vote, row
from utils.community_tags import PINNED_CONTRACT_VERSION
from utils.time import iso_after

HEALTH = load_body('adsieve', 'get_health', '200_ok.response.json')
LEGACY = load_body('adsieve_legacy', 'health_pre_0.2.0.json')
INSTANCE_ID = 'ab' * 32


@pytest.mark.parametrize('server, pin, expected', [
    ('0.15.0', '0.15.0', True), ('0.015.0', '0.15.0', True), ('00.15.0', '0.15.0', True), ('0.15.9', '0.15.0', True),
    ('0.16.0', '0.15.0', True), ('0.20.1', '0.15.0', True), ('0.14.0', '0.15.0', False), ('1.15.0', '0.15.0', False),
    (None, '0.15.0', None), ('', '0.15.0', None), ('0.15', '0.15.0', None), ('v0.15.0', '0.15.0', None),
    ('0.15.0-rc1', '0.15.0', None), ('abc', '0.15.0', None), (15, '0.15.0', None),
    ('0.16.0', '0.16.0', True), ('0.16.3', '0.16.0', True), ('0.17.0', '0.16.0', True), ('0.20.1', '0.16.0', True),
    ('0.15.9', '0.16.0', False), ('1.0.0', '0.16.0', False),
    (None, '0.16.0', None), ('', '0.16.0', None), ('0.17', '0.16.0', None), ('latest', '0.16.0', None),
])
def test_contract_rule(server, pin, expected):
    assert contract.contract_compatible(server, pin) is expected


@pytest.mark.parametrize('stored, expected', [
    (None, False), ('0.16.0', False), ('0.17.0', True), ('0.17.4', True), ('0.20.1', True), ('1.0.0', False),
    ('0.17', False), ('latest', False), ('0.17.0-rc1', False),
])
def test_server_supports_needs_a_known_same_major_and_a_minor_at_least_the_required(db, stored, expected):
    if stored is not None:
        contract.store_contract(db, stored)
    assert contract.server_supports(db, '0.17.0') is expected


def test_server_supports_ignores_a_version_stored_for_another_server(db):
    contract.store_contract(db, '0.17.0', 'https://other.example.com')
    assert contract.server_supports(db, '0.17.0') is False


@pytest.mark.parametrize('stored, paused', [('0.17.0', False), ('0.15.0', True), ('1.0.0', True)])
def test_writes_pause_only_for_an_older_minor_or_another_major(db, stored, paused):
    contract.store_contract(db, stored)
    assert contract.writes_paused(db) is paused


def test_the_pin_is_0_16_0_so_a_server_on_0_16_0_is_compatible_and_0_15_2_is_not():
    assert PINNED_CONTRACT_VERSION == '0.16.0'
    assert contract.contract_compatible(HEALTH['contract_version'], PINNED_CONTRACT_VERSION) is True
    assert contract.contract_compatible('0.15.2', PINNED_CONTRACT_VERSION) is False


@pytest.mark.parametrize('server, pinned', [('0.16.0', '0.16.1'), ('0.16.1', '0.16.0')])
def test_a_patch_difference_is_compatible_in_both_directions(server, pinned):
    assert contract.contract_compatible(server, pinned) is True
    assert contract.contract_compatible(pinned, server) is True


@pytest.mark.parametrize('server, expected', [('2.1.0', True), ('2.9.1', True), ('2.0.0', False), ('3.0.0', False), ('1.9.0', False)])
def test_the_same_minor_rule_applies_from_major_one_up(server, expected):
    assert contract.contract_compatible(server, '2.1.0') is expected


def test_the_vendored_health_fixture_matches_the_pin():
    assert HEALTH['contract_version'] == PINNED_CONTRACT_VERSION
    assert contract.contract_compatible(HEALTH['contract_version']) is True
    assert 'contract_version' not in LEGACY


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-contract')
    secrets_crypto.reset_cache()
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.set_setting('community_consent', 'contribute', is_default=False)
    community_consent.store_instance_id(instance, INSTANCE_ID)
    community_status.reset_cache()
    yield instance
    community_status.reset_cache()
    Database._instance = None  # type: ignore[attr-defined]
    secrets_crypto.reset_cache()


class HealthClient(OutboxClient):
    def __init__(self, health=None, *answers):
        super().__init__(*answers)
        self.health = health
        self.health_calls = 0

    def get_health(self, base_url):
        self.health_calls += 1
        return self.health if self.health is not None else Result('ok', 200, dict(HEALTH))


def ok(body):
    return Result('ok', 200, body)


def test_a_fresh_check_reads_and_stores_the_version(db):
    client = HealthClient()
    contract.refresh(db, client)
    assert client.health_calls == 1 and contract.stored_contract(db) == PINNED_CONTRACT_VERSION
    assert db.get_setting(contract.CONTRACT_CHECKED_KEY) and not contract.writes_paused(db)


def test_a_check_inside_the_hour_does_not_read_again(db):
    client = HealthClient()
    contract.refresh(db, client)
    contract.refresh(db, client)
    assert client.health_calls == 1


def test_a_stale_check_reads_again_and_a_changed_server_updates_the_pause(db):
    contract.refresh(db, HealthClient())
    contract.store_checked(db, iso_after(-timedelta(hours=2)))
    client = HealthClient(ok({**HEALTH, 'contract_version': '0.15.0'}))
    contract.refresh(db, client)
    assert client.health_calls == 1 and contract.writes_paused(db)
    assert contract.paused_view(db) == {'reason': 'contract_mismatch', 'server': '0.15.0', 'pinned': PINNED_CONTRACT_VERSION}


def test_clearing_the_stamp_after_a_url_change_forces_a_read(db):
    contract.refresh(db, HealthClient())
    db.clear_setting(contract.CONTRACT_KEY)
    db.clear_setting(contract.CONTRACT_CHECKED_KEY)
    client = HealthClient()
    contract.refresh(db, client)
    assert client.health_calls == 1


def test_an_older_server_without_the_field_is_unknown_and_pauses_nothing(db):
    contract.refresh(db, HealthClient(ok(LEGACY)))
    assert contract.stored_contract(db) is None and not contract.writes_paused(db)
    assert contract.paused_view(db) is None


def test_a_malformed_version_is_unknown(db):
    contract.refresh(db, HealthClient(ok({**HEALTH, 'contract_version': 'latest'})))
    assert contract.stored_contract(db) is None and not contract.writes_paused(db)


def test_an_unreachable_server_pauses_nothing_and_keeps_the_last_known_version(db):
    contract.refresh(db, HealthClient())
    contract.store_checked(db, iso_after(-timedelta(hours=2)))
    contract.refresh(db, HealthClient(Result('error', None, None, None, 'request failed')))
    assert contract.stored_contract(db) == PINNED_CONTRACT_VERSION and not contract.writes_paused(db)


def test_a_client_that_raises_never_propagates(db):
    class Boom:
        def get_health(self, base_url):
            raise RuntimeError('x')
    contract.refresh(db, Boom())
    assert not contract.writes_paused(db)


def test_the_real_client_reads_the_fixture_through_get_health(db, monkeypatch):
    class Response:
        status_code = 200
        headers = {}
        def iter_content(self, chunk_size=65536):
            yield json.dumps(HEALTH).encode()
        def close(self):
            pass
    monkeypatch.setattr(community_client, 'safe_get', lambda url, trust, **kw: Response())
    contract.refresh(db, community_client)
    assert contract.stored_contract(db) == PINNED_CONTRACT_VERSION


def test_drain_leaves_rows_untouched_while_paused_then_sends_after_resume(db):
    oid = queue_vote(db)
    paused = HealthClient(ok({**HEALTH, 'contract_version': '0.15.0'}))
    assert outbox.drain(db, client=paused) == {'sent': 0, 'failed': 0, 'deferred': 0}
    stored = row(db, oid)
    assert paused.calls == [] and stored['status'] == 'pending' and stored['attempts'] == 0
    assert stored['next_attempt_at'] is None or stored['next_attempt_at'] <= iso_after(timedelta(0))
    contract.store_checked(db, iso_after(-timedelta(hours=2)))
    resumed = HealthClient()
    assert outbox.drain(db, client=resumed)['sent'] == 1
    assert row(db, oid)['status'] == 'done'


def test_an_unknown_contract_does_not_stop_the_drain(db):
    queue_vote(db)
    assert outbox.drain(db, client=HealthClient(ok(LEGACY)))['sent'] == 1


@pytest.mark.real_background('outbox_tick')
def test_the_tick_skips_a_paused_queue_until_the_check_is_due(db, monkeypatch):
    queue_vote(db)
    contract.store_contract(db, '0.15.0')
    contract.store_checked(db, iso_after(timedelta(0)))
    started = []
    monkeypatch.setattr(outbox.threading, 'Thread', lambda **kw: type('T', (), {'start': lambda s: started.append(1)})())
    outbox.outbox_tick(db, client=HealthClient())
    assert started == []
    contract.store_checked(db, iso_after(-timedelta(hours=2)))
    outbox.outbox_tick(db, client=HealthClient())
    assert started == [1]
    outbox._send_lock.release()


def test_sync_reads_the_contract_first_and_a_failed_read_does_not_stop_it(db):
    import community_sync_engine as engine
    db.set_setting('community_consent', 'receive', is_default=False)
    client = HealthClient(Result('error', None, None, None, 'down'))
    engine.sync_now(db, client=client)
    assert client.health_calls == 1


def test_status_block_reports_the_pause(db):
    contract.store_contract(db, '0.15.0')
    block = community_status.status_block(db)
    assert block['writesPaused'] is True and block['contractCompatible'] is False
    community_status.reset_cache()
    db.clear_setting(contract.CONTRACT_KEY)
    block = community_status.status_block(db)
    assert block['writesPaused'] is False and block['contractCompatible'] is None
    community_status.reset_cache()
    contract.store_contract(db, '0.16.3')
    block = community_status.status_block(db)
    assert block['writesPaused'] is False and block['contractCompatible'] is True


def test_a_result_read_for_another_server_is_ignored(db):
    contract.store_contract(db, '0.15.0', server='https://a.example.com')
    db.set_setting(community_consent.SERVER_URL_KEY, 'https://b.example.com', is_default=False)
    assert contract.stored_contract(db) is None and not contract.writes_paused(db)


def test_a_stamp_for_another_server_does_not_delay_the_first_check(db):
    contract.store_checked(db, iso_after(timedelta(0)), server='https://a.example.com')
    db.set_setting(community_consent.SERVER_URL_KEY, 'https://b.example.com', is_default=False)
    assert contract.check_due(db)
    client = HealthClient()
    contract.refresh(db, client)
    assert client.health_calls == 1


def test_a_late_write_from_the_old_server_cannot_pause_the_new_one(db):
    class Switching(HealthClient):
        def get_health(self, base_url):
            db.set_setting(community_consent.SERVER_URL_KEY, 'https://b.example.com', is_default=False)
            return ok({**HEALTH, 'contract_version': '0.15.0'})
    contract.refresh(db, Switching())
    assert not contract.writes_paused(db) and contract.check_due(db)


@pytest.mark.parametrize('consent', ['neither', 'receive'])
def test_the_pause_only_applies_while_contributing(db, consent):
    contract.store_contract(db, '0.15.0')
    assert contract.writes_paused(db) and contract.paused_view(db)
    db.set_setting('community_consent', consent, is_default=False)
    assert not contract.writes_paused(db) and contract.paused_view(db) is None
    community_status.reset_cache()
    block = community_status.status_block(db)
    assert block is None or block['writesPaused'] is False


def test_changing_consent_clears_the_stored_contract_so_the_next_check_is_fresh(db):
    contract.refresh(db, HealthClient(ok({**HEALTH, 'contract_version': '0.15.0'})))
    community_consent.apply_consent(db, 'receive')
    assert contract.stored_contract(db) is None and contract.check_due(db)
    contract.refresh(db, HealthClient(ok({**HEALTH, 'contract_version': '0.15.0'})))
    community_consent.apply_consent(db, 'contribute')
    assert contract.stored_contract(db) is None and contract.check_due(db)
    community_consent.apply_consent(db, 'contribute')


def _reachable_state(db):
    return tuple(db.get_setting(k) for k in (reach.REACHABLE_KEY, reach.CHECKED_AT_KEY, reach.DETAIL_KEY))


def test_a_healthy_liveness_check_does_not_upgrade_a_stored_database_outage(db):
    reach.note_reachable(db, False, '2026-12-03T10:00:00Z', detail=reach.DATABASE_DOWN)
    before = _reachable_state(db)
    contract.refresh(db, HealthClient(), force=True)
    assert _reachable_state(db) == before == ('0', '2026-12-03T10:00:00Z', reach.DATABASE_DOWN)
    assert contract.stored_contract(db) == PINNED_CONTRACT_VERSION


@pytest.mark.parametrize('stored', [None, True])
def test_a_healthy_liveness_check_leaves_reachability_untouched(db, stored):
    if stored:
        reach.note_reachable(db, True, '2026-12-03T10:00:00Z')
    before = _reachable_state(db)
    contract.refresh(db, HealthClient(), force=True)
    assert _reachable_state(db) == before


def test_a_failing_liveness_check_records_not_reachable(db):
    reach.note_reachable(db, True, '2026-12-03T10:00:00Z')
    contract.refresh(db, HealthClient(Result('unavailable', 500)), force=True)
    assert db.get_setting(reach.REACHABLE_KEY) == '0'
    assert db.get_setting(reach.DETAIL_KEY) == 'the server answered 500'


def test_facts_for_a_replaced_server_url_are_not_written(db):
    old = community_consent.server_url(db)
    community_consent.save_server_url(db, 'https://other.example.com')
    contract.record_health(db, Result('ok', 200, {**HEALTH, 'contract_version': '0.15.0'}), old)
    assert db.get_setting(contract.CONTRACT_KEY) is None and db.get_setting(contract.CONTRACT_CHECKED_KEY) is None
