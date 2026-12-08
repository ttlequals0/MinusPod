"""The pattern server status block and its hold summary."""
import threading
import time
from datetime import timedelta

import pytest

import community_client
import community_consent
import community_contract
import community_hold
import community_reachability
import community_status
from database import Database
from tests.unit.adsieve_fixtures import NOT_READY, READY
from utils.time import iso_after, utc_now_iso

pytestmark = pytest.mark.real_background('adsieve_probe')

FUTURE = '2099-01-01T00:00:00Z'


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    community_status.reset_cache()
    yield instance
    community_status.reset_cache()
    Database._instance = None  # type: ignore[attr-defined]


@pytest.mark.parametrize('consent', [None, 'neither'])
def test_block_is_null_without_receiving(db, consent):
    if consent:
        db.set_setting('community_consent', consent, is_default=False)
    assert community_status.status_block(db) is None and community_status.hold_summary(db) is None


def test_block_reports_state(db):
    db.set_setting('community_consent', 'contribute', is_default=False)
    db.set_setting('community_server_reachable', '1', is_default=False)
    db.set_setting('community_server_checked_at', '2026-12-03T10:00:00Z', is_default=False)
    db.set_setting('community_sync_last_success_at', '2026-12-03T10:00:00Z', is_default=False)
    db.set_setting('community_sync_last_changed', '12', is_default=False)
    db.enqueue_outbox('vote', '{"vote": "up"}', community_id='a1b2c3d4-0000-4000-8000-000000000001')
    community_hold.record_hold(db, FUTURE)
    block = community_status.status_block(db)
    assert block == {
        'mode': 'contribute', 'reachable': True, 'reachableDetail': None, 'checkedAt': '2026-12-03T10:00:00Z',
        'lastSuccessAt': '2026-12-03T10:00:00Z', 'lastChanged': 12, 'holdUntil': FUTURE,
        'holdSince': block['holdSince'], 'outboxCount': 1, 'contractCompatible': None, 'writesPaused': False,
    }
    assert block['holdSince'] and community_status.hold_summary(db) == {'holdUntil': FUTURE, 'holdSince': block['holdSince']}


def test_unknown_reachability_reads_null_and_failure_false(db):
    db.set_setting('community_consent', 'receive', is_default=False)
    assert community_status.status_block(db)['reachable'] is None
    community_status.reset_cache()
    db.set_setting('community_server_reachable', '0', is_default=False)
    assert community_status.status_block(db)['reachable'] is False


def test_hold_summary_is_null_without_an_active_hold(db):
    db.set_setting('community_consent', 'receive', is_default=False)
    community_hold.record_hold(db, '2000-01-01T00:00:00Z')
    assert community_status.hold_summary(db) is None


def test_block_is_cached_for_a_short_time(db):
    db.set_setting('community_consent', 'receive', is_default=False)
    first = community_status.status_block(db)
    db.set_setting('community_server_reachable', '0', is_default=False)
    assert community_status.status_block(db) is first
    community_status.reset_cache()
    assert community_status.status_block(db)['reachable'] is False


def test_a_failing_read_returns_none_and_never_raises(db, monkeypatch):
    db.set_setting('community_consent', 'receive', is_default=False)

    def boom():
        raise RuntimeError('db locked')

    monkeypatch.setattr(db, 'count_pending_outbox', boom)
    assert community_status.status_block(db) is None


STALE = '2026-12-03T10:00:00Z'
HEALTHY = community_client.Result('ok', 200, READY)


class Probe:
    def __init__(self, *results):
        self.results, self.calls = list(results), []

    def get_health_ready(self, base_url, timeout=None):
        self.calls.append((base_url, timeout))
        return self.results.pop(0) if len(self.results) > 1 else self.results[0]


def _stale(db, consent='receive', reachable=True, at=STALE):
    db.set_setting('community_consent', consent, is_default=False)
    community_reachability.note_reachable(db, reachable, at)


def test_stale_reachable_with_a_failing_server_reads_not_reachable_now(db):
    _stale(db)
    probe = Probe(community_client.Result('unavailable', 500, None, None, 'server_error: private text'))
    community_status.refresh_reachable(db, probe)
    block = community_status.status_block(db)
    assert block['reachable'] is False and block['reachableDetail'] == 'the server answered 500'
    assert block['checkedAt'] > STALE and probe.calls[0][1] == community_status.PROBE_TIMEOUT_S


def test_fresh_check_sends_nothing(db):
    db.set_setting('community_consent', 'receive', is_default=False)
    community_reachability.note_reachable(db, True, utc_now_iso())
    probe = Probe(HEALTHY)
    community_status.refresh_reachable(db, probe)
    assert probe.calls == []


def test_a_checked_at_in_the_future_counts_as_stale(db):
    _stale(db, at=iso_after(timedelta(hours=2)))
    probe = Probe(HEALTHY)
    community_status.refresh_reachable(db, probe)
    assert len(probe.calls) == 1


def test_an_active_hold_sends_nothing_and_keeps_the_stored_state(db):
    _stale(db, reachable=False)
    community_hold.record_hold(db, FUTURE)
    probe = Probe(HEALTHY)
    community_status.refresh_reachable(db, probe)
    block = community_status.status_block(db)
    assert probe.calls == [] and block['reachable'] is False and block['holdUntil'] == FUTURE


@pytest.mark.parametrize('consent', [None, 'neither'])
def test_no_consent_sends_nothing(db, consent):
    _stale(db, consent or 'neither')
    if consent is None:
        db.clear_setting('community_consent')
    probe = Probe(HEALTHY)
    community_status.refresh_reachable(db, probe)
    assert probe.calls == [] and community_status.status_block(db) is None


@pytest.mark.parametrize('result,detail', [
    (community_client.Result('error', 200, None, None, 'malformed response'), 'unexpected health response'),
    (community_client.Result('ok', 200, {'status': 'degraded'}), 'the server reports it is not healthy'),
    (community_client.Result('unavailable', 503, NOT_READY), community_reachability.DATABASE_DOWN),
    (community_client.Result('ok', 200, {'version': '1'}), 'unexpected health response'),
    (community_client.Result('error', None, None, None, 'request failed: ConnectTimeout'), 'timed out'),
    (community_client.Result('error', None, None, None, 'request failed: ConnectionError'), 'could not connect'),
    (community_client.Result('refused', None, None, None, 'invalid server URL'), 'the server address is not valid'),
])
def test_unhealthy_answers_count_as_not_reachable_with_a_fixed_reason(db, result, detail):
    _stale(db)
    community_status.refresh_reachable(db, Probe(result))
    block = community_status.status_block(db)
    assert block['reachable'] is False and block['reachableDetail'] == detail


def test_recovery_flips_back_and_clears_the_reason(db):
    _stale(db, reachable=False)
    db.set_setting(community_reachability.DETAIL_KEY, 'the server answered 500', is_default=False)
    community_status.refresh_reachable(db, Probe(HEALTHY))
    block = community_status.status_block(db)
    assert block['reachable'] is True and block['reachableDetail'] is None


@pytest.mark.parametrize('result', [
    community_client.Result('rate_limited', 429, None, FUTURE),
    community_client.Result('not_found', 404, None, None, 'not_found: x'),
    community_client.Result('error', 401),
])
def test_an_answer_that_says_nothing_about_the_database_leaves_the_row_alone(db, result):
    _stale(db, reachable=False)
    db.set_setting(community_reachability.DETAIL_KEY, community_reachability.DATABASE_DOWN, is_default=False)
    community_status.refresh_reachable(db, Probe(result))
    block = community_status.status_block(db)
    assert block['reachable'] is False and block['checkedAt'] == STALE
    assert block['reachableDetail'] == community_reachability.DATABASE_DOWN


def test_two_calls_inside_the_window_make_one_request(db):
    _stale(db)
    probe = Probe(HEALTHY)
    community_status.refresh_reachable(db, probe)
    community_status.refresh_reachable(db, probe)
    assert len(probe.calls) == 1


def test_a_probe_also_stores_the_contract_facts(db):
    _stale(db)
    community_status.refresh_reachable(db, Probe(HEALTHY))
    assert community_contract.stored_contract(db) == '0.18.0' and not community_contract.check_due(db)


@pytest.mark.parametrize('result', [
    community_client.Result('unavailable', 500),
    community_client.Result('unavailable', 503, NOT_READY),
    community_client.Result('rate_limited', 429, None, FUTURE),
    community_client.Result('ok', 200, {'status': 'not_ready', 'contract_version': '0.18.0'}),
])
def test_a_failed_probe_leaves_the_contract_facts_alone(db, result):
    _stale(db)
    community_status.refresh_reachable(db, Probe(result))
    assert community_contract.stored_contract(db) is None and community_contract.check_due(db)


class Gated(Probe):
    def __init__(self, *results, before=None):
        super().__init__(*results)
        self.before = before
        self.started, self.release = threading.Event(), threading.Event()

    def get_health_ready(self, base_url, timeout=None):
        self.started.set()
        if self.before:
            self.before()
        assert self.release.wait(5)
        return super().get_health_ready(base_url, timeout)


def _probe_thread():
    return [t for t in threading.enumerate() if t.name == 'adsieve-probe']


def _switch_url(db):
    community_consent.save_server_url(db, 'https://other.example.com')


def test_a_probe_that_outlasts_the_wait_returns_the_stored_state_and_records_later(db, monkeypatch):
    monkeypatch.setattr(community_status, 'PROBE_WAIT_S', 0.05)
    _stale(db)
    probe = Gated(community_client.Result('unavailable', 500))
    started_at = time.monotonic()
    community_status.refresh_reachable(db, probe)
    assert time.monotonic() - started_at < 2
    assert probe.started.wait(5) and community_status.status_block(db)['reachable'] is True
    community_status.refresh_reachable(db, probe)
    assert len(probe.calls) == 0 and len(_probe_thread()) == 1
    probe.release.set()
    _probe_thread()[0].join(5)
    community_status.reset_cache()
    assert community_status.status_block(db)['reachable'] is False and len(probe.calls) == 1
    assert not community_status._probe_lock.locked()


@pytest.mark.parametrize('during_call', [True, False])
def test_a_result_for_a_replaced_url_is_dropped_and_not_retried(db, monkeypatch, during_call):
    monkeypatch.setattr(community_status, 'PROBE_WAIT_S', 0.05)
    _stale(db)
    probe = Gated(community_client.Result('unavailable', 500), before=(lambda: _switch_url(db)) if during_call else None)
    if during_call:
        probe.release.set()
    community_status.refresh_reachable(db, probe)
    if not during_call:
        _switch_url(db)
        probe.release.set()
    for thread in _probe_thread():
        thread.join(5)
    assert db.get_setting(community_reachability.DETAIL_KEY) is None
    assert db.get_setting(community_reachability.REACHABLE_KEY) is None
    retry = Probe(HEALTHY)
    community_status.refresh_reachable(db, retry)
    assert retry.calls == []


def test_a_probe_that_raises_frees_the_lock_and_is_not_retried_inside_the_window(db):
    _stale(db)

    class Boom:
        def get_health_ready(self, base_url, timeout=None):
            raise RuntimeError('boom')

    community_status.refresh_reachable(db, Boom())
    assert community_status.status_block(db)['reachable'] is True
    assert not community_status._probe_lock.locked() and not _probe_thread()
    retry = Probe(HEALTHY)
    community_status.refresh_reachable(db, retry)
    assert retry.calls == []


def test_a_probe_is_allowed_again_once_the_window_has_passed(db, monkeypatch):
    _stale(db)
    community_status.refresh_reachable(db, Probe(community_client.Result('error', 401)))
    monkeypatch.setattr(community_status, '_last_attempt', time.monotonic() - 301)
    again = Probe(HEALTHY)
    community_status.refresh_reachable(db, again)
    assert len(again.calls) == 1


def test_a_probe_thread_that_cannot_start_does_not_suppress_the_next_probe(db, monkeypatch):
    _stale(db)
    monkeypatch.setattr(community_status, '_last_attempt', None)

    def refuse(self):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(threading.Thread, 'start', refuse)
    community_status.refresh_reachable(db, Probe(HEALTHY))
    monkeypatch.undo()
    assert community_status._last_attempt is None and not community_status._probe_lock.locked()
