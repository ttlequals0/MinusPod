"""The AdSieve sync scheduler tick: slots, retry, no consent and never blocking the caller."""
import pathlib
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

import community_consent
import community_sync_engine as engine
from community_client import Result
from database import Database
from tests.unit.test_community_sync_engine import page
from tests.unit.test_community_sync_shows import GUID, ShowsClient, digest, feed

pytestmark = pytest.mark.real_background('adsieve_sync')

NOW = datetime(2026, 12, 3, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.set_setting('community_consent', 'receive', is_default=False)
    instance.set_setting('community_sync_slot', '600', is_default=False)
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def finish_threads():
    for thread in threading.enumerate():
        if thread.name == 'adsieve-sync':
            thread.join(timeout=10)


@pytest.fixture(autouse=True)
def _no_stray_threads():
    yield
    finish_threads()


class Recorder(ShowsClient):
    """Counts reads; get_changes waits on `gate` when one is given."""

    def __init__(self, gate=None, buckets=None):
        super().__init__(buckets or {})
        self.gate = gate
        self.changes_calls = 0

    def get_changes(self, base_url, since):
        self.changes_calls += 1
        if self.gate is not None:
            self.gate.wait(10)
        return page([], next_=5)

    def get_ad_scopes(self, base_url):
        return Result('unavailable', 503, None, None, 'down')


def synced_recently(db, now=None):
    db.set_setting('community_sync_cursor', '5', is_default=False)
    db.set_setting('community_sync_last_success_at', (now or datetime.now(timezone.utc)).strftime('%Y-%m-%dT%H:%M:%SZ'),
                   is_default=False)


def test_tick_returns_immediately_while_sync_hangs(db):
    gate = threading.Event()
    client = Recorder(gate)
    started = time.monotonic()
    assert engine.community_sync_tick(db, client=client) == 'sync'
    assert time.monotonic() - started < 0.5 and engine.sync_running()
    gate.set()
    finish_threads()
    assert not engine.sync_running() and client.changes_calls == 1


def test_a_second_start_while_one_runs_is_a_noop(db):
    gate = threading.Event()
    client = Recorder(gate)
    assert engine.start_sync(db, client=client) is True
    assert engine.start_sync(db, client=client) is False
    assert engine.community_sync_tick(db, client=client) is None
    gate.set()
    finish_threads()
    assert client.changes_calls == 1


def test_next_sync_daily_and_weekly_slots():
    iso = '2026-12-02T05:00:00Z'  # a Wednesday
    # slot 1500 is minute 60 of the day: daily fires at 01:00 UTC
    assert community_consent.next_sync_at('daily', 1500, iso, NOW) == datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)
    # weekly slot 1500 is Tuesday 01:00 UTC
    assert community_consent.next_sync_at('weekly', 1500, iso, NOW) == datetime(2026, 12, 8, 1, 0, tzinfo=timezone.utc)


def test_not_due_before_the_slot_and_due_after(db):
    now = datetime.now(timezone.utc)
    synced_recently(db, now)
    db.set_setting('community_sync_frequency', 'daily', is_default=False)
    assert engine.community_sync_tick(db, client=Recorder()) is None
    synced_recently(db, now - timedelta(days=2))
    assert engine.community_sync_tick(db, client=Recorder()) == 'sync'


def test_retry_after_failure_backs_off_from_one_hour(db):
    before = datetime.now(timezone.utc)
    client = Recorder()
    client.get_changes = lambda base, since: Result('unavailable', 503, None, None, 'down')
    engine.sync_now(db, client=client)
    retry_at = datetime.strptime(db.get_setting('community_sync_retry_at'), '%Y-%m-%dT%H:%M:%SZ').replace(
        tzinfo=timezone.utc)
    assert timedelta(minutes=59) < retry_at - before < timedelta(minutes=61)
    engine.sync_now(db, client=client)
    second = datetime.strptime(db.get_setting('community_sync_retry_at'), '%Y-%m-%dT%H:%M:%SZ').replace(tzinfo=timezone.utc)
    assert timedelta(minutes=59) < second - datetime.now(timezone.utc) < timedelta(minutes=61)
    assert engine.community_sync_tick(db, client=Recorder()) is None  # waits for the retry time
    db.set_setting('community_sync_retry_at', '2020-01-01T00:00:00Z', is_default=False)
    assert engine.community_sync_tick(db, client=Recorder()) == 'sync'


def test_full_pending_is_due_at_once(db):
    synced_recently(db)
    db.set_setting('community_sync_full_pending', '1', is_default=False)
    assert engine.community_sync_tick(db, client=Recorder()) == 'sync'


def test_no_consent_no_thread(db):
    db.clear_setting('community_consent')
    client = Recorder()
    assert engine.community_sync_tick(db, client=client) is None
    assert not any(t.name == 'adsieve-sync' for t in threading.enumerate())
    assert client.changes_calls == 0 and client.calls == []
    db.set_setting('community_consent', 'neither', is_default=False)
    assert engine.community_sync_tick(db, client=client) is None and client.changes_calls == 0


def test_new_source_guid_triggers_shows_only_run(db):
    synced_recently(db)
    feed(db, 'example-podcast', GUID)
    client = Recorder(buckets={digest(GUID)[:4]: {GUID: []}})
    assert engine.community_sync_tick(db, client=client) == 'shows'
    finish_threads()
    assert client.calls == [digest(GUID)[:4]] and client.changes_calls == 0
    assert engine.community_sync_tick(db, client=client) is None  # the show is known now


def test_idle_passes_do_not_scan_the_feeds(db, monkeypatch):
    synced_recently(db)
    assert engine.community_sync_tick(db, client=Recorder()) is None
    scans = []
    original = db.get_slugs_by_source_guid
    monkeypatch.setattr(db, 'get_slugs_by_source_guid', lambda: scans.append(1) or original())
    for _ in range(3):
        assert engine.community_sync_tick(db, client=Recorder()) is None
    assert scans == []
    feed(db, 'example-podcast', GUID)
    assert engine.community_sync_tick(db, client=Recorder(buckets={digest(GUID)[:4]: {GUID: []}})) == 'shows'
    finish_threads()
    assert scans  # the tick scans once; the lookup thread it starts may scan again


def test_new_feed_is_looked_up_by_the_next_due_sync_when_no_tick_saw_it(db):
    synced_recently(db, datetime.now(timezone.utc) - timedelta(days=2))
    feed(db, 'example-podcast', GUID)
    client = Recorder(buckets={digest(GUID)[:4]: {GUID: []}})
    assert engine.community_sync_tick(db, client=client) == 'sync'
    finish_threads()
    assert client.calls == [digest(GUID)[:4]]


def test_failed_show_run_waits_an_hour(db):
    synced_recently(db)
    feed(db, 'example-podcast', GUID)
    client = Recorder(buckets={digest(GUID)[:4]: Result('unavailable', 503, None, None, 'down')})
    assert engine.community_sync_tick(db, client=client) == 'shows'
    finish_threads()
    assert db.get_setting('community_sync_retry_at')
    assert engine.community_sync_tick(db, client=client) is None


def test_missing_slot_is_created_on_first_use(db):
    db.clear_setting('community_sync_slot')
    synced_recently(db)
    engine.community_sync_tick(db, client=Recorder())
    assert 0 <= int(db.get_setting('community_sync_slot')) < community_consent.SLOTS_PER_WEEK


@pytest.mark.parametrize('failure', [
    Result('error', None, None, None, 'request failed: Timeout'),
    Result('unavailable', 503, None, None, 'down'),
    Result('rate_limited', 429, None, '2099-01-01T00:00:00Z', 'slow down'),
    Result('error', 200, None, None, 'malformed response'),
    'raise',
])
def test_the_tick_survives_a_failing_client_and_leaves_the_cursor(db, failure):
    synced_recently(db)
    db.set_setting('community_sync_full_pending', '1', is_default=False)
    client = Recorder()

    def fail(base, since):
        if failure == 'raise':
            raise RuntimeError('socket exploded')
        return failure

    client.get_changes = fail
    assert engine.community_sync_tick(db, client=client) == 'sync'
    finish_threads()
    assert db.get_setting('community_sync_cursor') == '5' and not engine.sync_running()


def test_the_tick_is_wired_into_the_leader_refresh_loop():
    source = (pathlib.Path(__file__).parents[2] / 'src' / 'main_app' / 'background.py').read_text()
    loop = source[source.index('def background_rss_refresh'):]
    assert "_run_tick(community_sync_tick, 'community_sync_tick')" in loop
