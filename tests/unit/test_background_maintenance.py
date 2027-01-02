"""Background loop pacing: a shared RSS outage backs off across passes, and a failed search-index
rebuild waits out a bounded cooldown instead of retrying every cleanup pass."""
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('background_maintenance_test_')
import main_app
from main_app import background
from utils.log_format import QueryStringRedactingFilter
from utils.time import ISO_FORMAT, parse_iso_utc


class _FakeEvent:
    """shutdown_event stand-in that ends the loop after `passes` waits."""

    def __init__(self, passes):
        self.passes = passes
        self.waits: list[float] = []

    def is_set(self):
        return len(self.waits) >= self.passes

    def wait(self, timeout=None):
        self.waits.append(timeout)
        return False


def _outage_result(detected, seconds=200):
    retry_at = datetime.now(timezone.utc) + timedelta(seconds=seconds)
    return {'success': not detected, 'succeeded': 0, 'failed': 3,
            'outcomes': {},
            'outage': {'detected': detected, 'affectedCount': 3,
                       'nextRetryAt': retry_at.isoformat() if detected else None}}


def _run_refresh_loop(monkeypatch, results, passes, run_tick=lambda fn, name: None):
    """Run background_rss_refresh for `passes` iterations and return the waits."""
    event = _FakeEvent(passes)
    monkeypatch.setattr(background, 'shutdown_event', event)
    monkeypatch.setattr(background, 'run_cleanup', lambda: None)
    monkeypatch.setattr(background, '_run_tick', run_tick)
    db = MagicMock()
    db.get_setting.return_value = '15'
    db.get_setting_int.return_value = 15
    db.count_subscribed_feeds.return_value = 3
    monkeypatch.setattr(background, 'db', db)
    calls = {'n': 0}

    def _refresh_due_feeds(*_args, **_kwargs):
        result = results[min(calls['n'], len(results) - 1)]
        calls['n'] += 1
        return result

    monkeypatch.setattr('main_app.feeds.refresh_due_feeds', _refresh_due_feeds)
    monkeypatch.setattr('pricing_fetcher.refresh_pricing_if_stale', lambda: None)
    background.background_rss_refresh()
    return event.waits, db


def test_scheduler_ticks_the_outbox_through_the_module_attribute(monkeypatch):
    ticks = {}
    sentinel = lambda tick_db: None  # noqa: E731
    monkeypatch.setattr('community_outbox.outbox_tick', sentinel)
    _run_refresh_loop(monkeypatch, [_outage_result(False)], 1, run_tick=lambda fn, name: ticks.setdefault(name, fn))
    assert ticks['community_outbox_tick'] is sentinel


class TestSharedOutageBackoff:
    def test_consecutive_outage_passes_do_not_reset_the_retry_window(self, monkeypatch):
        waits, _ = _run_refresh_loop(monkeypatch, [_outage_result(True)], 3)
        assert waits[0] < waits[1] < waits[2]

    def test_backoff_is_capped_at_the_normal_refresh_interval(self, monkeypatch):
        waits, _ = _run_refresh_loop(monkeypatch, [_outage_result(True)], 6)
        assert waits[-1] == 900

    def test_recovery_resets_the_attempt_counter(self, monkeypatch):
        results = [_outage_result(True), _outage_result(True),
                   _outage_result(False), _outage_result(True)]
        waits, _ = _run_refresh_loop(monkeypatch, results, 4)
        # Recovery drops back to the normal tick, and the next outage backs off
        # from the base delay again rather than continuing the doubling.
        assert waits[2] == background.REFRESH_TICK_SECONDS
        assert waits[3] == pytest.approx(waits[0], abs=5)


    def test_advertised_retry_time_tracks_the_backed_off_wait(self, monkeypatch):
        """The health panel renders feeds_next_refresh_retry_at, so it must name
        the attempt the loop will actually make, not the base delay."""
        waits, db = _run_refresh_loop(monkeypatch, [_outage_result(True)], 3)
        stamps = [call.args[1] for call in db.set_setting.call_args_list
                  if call.args[0] == 'feeds_next_refresh_retry_at']
        assert len(stamps) == len(waits)
        for stamp, wait in zip(stamps, waits, strict=True):
            advertised = (parse_iso_utc(stamp)
                          - datetime.now(timezone.utc)).total_seconds()
            assert advertised == pytest.approx(wait, abs=5)


class TestSearchIndexRebuildBackoff:
    @pytest.fixture(autouse=True)
    def _restore_rebuild_stamp(self):
        """Leaving a cadence stamp behind would silently suppress a rebuild in another suite."""
        previous = dict(background._INDEX_STATE)
        yield
        background._INDEX_STATE.update(previous)

    def _run_cleanup(self, monkeypatch, *, rebuild, slots=0, last=0.0, full_last=0.0, refresh=None):
        db = MagicMock()
        db.cleanup_old_episodes.return_value = (0, 0.0)
        db.get_all_podcast_rows.return_value = []
        db.rebuild_search_index.side_effect = rebuild
        db.refresh_search_index.side_effect = refresh
        db.get_system_setting.return_value = str(full_last) if full_last else None
        monkeypatch.setattr(background, 'db', db)
        monkeypatch.setattr(background.recents_feed, 'rebuild_recents_feed', lambda: None)
        background._INDEX_STATE['last_refresh'] = last
        background._INDEX_STATE['last_full'] = full_last
        queue = MagicMock()
        queue.slot_count.return_value = slots
        with patch('processing_queue.ProcessingQueue', return_value=queue):
            background.run_cleanup()
        return db

    def test_failed_rebuild_is_not_retried_on_the_next_pass(self, monkeypatch):
        boom = lambda: (_ for _ in ()).throw(Exception('database is locked'))
        self._run_cleanup(monkeypatch, rebuild=boom)
        db = self._run_cleanup(
            monkeypatch, rebuild=boom,
            last=background._INDEX_STATE['last_refresh'])
        db.rebuild_search_index.assert_not_called()

    def test_six_hour_tick_refreshes_when_full_rebuild_not_due(self, monkeypatch):
        db = self._run_cleanup(monkeypatch, rebuild=lambda: None, full_last=time.time())
        db.refresh_search_index.assert_called_once()
        db.rebuild_search_index.assert_not_called()

    def test_weekly_tick_runs_the_full_rebuild(self, monkeypatch):
        full_last = time.time() - background.INDEX_FULL_REBUILD_INTERVAL_SECONDS - 60
        db = self._run_cleanup(monkeypatch, rebuild=lambda: None, full_last=full_last)
        db.rebuild_search_index.assert_called_once()
        db.refresh_search_index.assert_not_called()

    def test_refresh_lock_conflict_backs_off_without_retrying(self, monkeypatch):
        busy = RuntimeError('Search index rebuild already in progress')
        fail = MagicMock(side_effect=busy)
        self._run_cleanup(monkeypatch, rebuild=None, full_last=time.time(), refresh=fail)
        stamp = background._INDEX_STATE['last_refresh']
        assert stamp > time.time() - background.INDEX_REBUILD_INTERVAL_SECONDS
        db = self._run_cleanup(monkeypatch, rebuild=None, full_last=time.time(),
                               refresh=fail, last=stamp)
        db.refresh_search_index.assert_not_called()

    def test_active_run_defers_the_rebuild(self, monkeypatch):
        due = time.time() - background.INDEX_REBUILD_INTERVAL_SECONDS - 60
        db = self._run_cleanup(monkeypatch, rebuild=lambda: None, slots=1, last=due)
        db.rebuild_search_index.assert_not_called()

    def test_a_never_idle_instance_rebuilds_past_the_deferral_ceiling(self, monkeypatch):
        """Deferring to active runs forever means an always-busy instance never
        rebuilds its index."""
        overdue = time.time() - background.INDEX_REBUILD_MAX_DEFERRAL_SECONDS - 60
        db = self._run_cleanup(monkeypatch, rebuild=lambda: None, slots=1,
                               last=overdue)
        db.rebuild_search_index.assert_called_once()

    def test_a_failed_slot_lookup_keeps_the_cadence(self, monkeypatch):
        """Only a failed rebuild earns the cooldown; a failed queue lookup left
        the index untouched."""
        db = MagicMock()
        db.cleanup_old_episodes.return_value = (0, 0.0)
        db.get_all_podcast_rows.return_value = []
        monkeypatch.setattr(background, 'db', db)
        monkeypatch.setattr(background.recents_feed, 'rebuild_recents_feed', lambda: None)
        last = time.time() - background.INDEX_REBUILD_INTERVAL_SECONDS - 60
        background._INDEX_STATE['last_refresh'] = last
        with patch('processing_queue.ProcessingQueue',
                   side_effect=Exception('database is locked')):
            background.run_cleanup()
        assert background._INDEX_STATE['last_refresh'] == last
        db.rebuild_search_index.assert_not_called()

    def test_success_keeps_the_six_hour_cadence(self, monkeypatch):
        self._run_cleanup(monkeypatch, rebuild=lambda: None)
        stamp = background._INDEX_STATE['last_refresh']
        assert stamp == pytest.approx(time.time(), abs=5)
        db = self._run_cleanup(monkeypatch, rebuild=lambda: None, last=stamp)
        db.rebuild_search_index.assert_not_called()


class TestDownloadPruneCadence:
    @pytest.fixture(autouse=True)
    def _restore_prune_stamp(self):
        previous = dict(background._DOWNLOAD_STATE)
        yield
        background._DOWNLOAD_STATE.update(previous)

    def _run(self, monkeypatch):
        db = MagicMock()
        db.cleanup_old_episodes.return_value = (0, 0.0)
        db.get_all_podcast_rows.return_value = []
        db.get_setting_int.return_value = 90
        monkeypatch.setattr(background, 'db', db)
        monkeypatch.setattr(background.recents_feed, 'rebuild_recents_feed', lambda: None)
        queue = MagicMock()
        queue.slot_count.return_value = 1
        with patch('processing_queue.ProcessingQueue', return_value=queue):
            background.run_cleanup()
        return db

    def test_prune_runs_once_a_day(self, monkeypatch):
        background._DOWNLOAD_STATE['last_prune'] = 0
        assert self._run(monkeypatch).prune_downloads.call_count == 1
        assert self._run(monkeypatch).prune_downloads.call_count == 0


@pytest.mark.parametrize('value, expected', [('0', False), ('1', True), (None, False)])
def test_background_thread_flag_honors_explicit_disable(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv('MINUSPOD_BACKGROUND_THREADS', raising=False)
    else:
        monkeypatch.setenv('MINUSPOD_BACKGROUND_THREADS', value)
    assert main_app._background_threads_enabled() is expected


class TestGeoLookupThread:
    @pytest.fixture(autouse=True)
    def _reset(self):
        previous = background._GEO_STATE['thread']
        background._GEO_STATE['thread'] = None
        yield
        background._GEO_STATE['thread'] = previous

    def test_starts_one_thread_and_skips_while_running(self, monkeypatch):
        import threading
        release = threading.Event()
        started = []
        monkeypatch.setattr(background.geo_lookup, 'run_geo_lookup',
                            lambda db: (started.append(1), release.wait(5)))
        background._start_geo_lookup()
        first = background._GEO_STATE['thread']
        while not started:
            time.sleep(0.01)
        background._start_geo_lookup()
        assert background._GEO_STATE['thread'] is first
        assert started == [1]
        release.set()
        first.join(5)
        background._start_geo_lookup()
        assert background._GEO_STATE['thread'] is not first
        background._GEO_STATE['thread'].join(5)

    def test_runs_on_the_five_minute_tick_not_the_cleanup_cadence(self, monkeypatch):
        fake_db = MagicMock()
        fake_db.reset_orphaned_queue_items.return_value = (0, 0)
        fake_db.reset_failed_queue_items.return_value = 0
        fake_db.clear_expired_failed_queue_items.return_value = 0
        monkeypatch.setattr(background, 'db', fake_db)
        monkeypatch.setattr(background, 'reset_stuck_processing_episodes', lambda: None)
        monkeypatch.setattr(background, '_run_tick', lambda fn, name: None)
        started = []
        monkeypatch.setattr(background, '_start_geo_lookup', lambda: started.append(1))
        background._run_maintenance_tick(MagicMock())
        assert started == [1]

    def test_tick_ends_with_the_wal_checkpoint(self, monkeypatch):
        fake_db = MagicMock()
        fake_db.reset_orphaned_queue_items.return_value = (0, 0)
        fake_db.reset_failed_queue_items.return_value = 0
        fake_db.clear_expired_failed_queue_items.return_value = 0
        monkeypatch.setattr(background, 'db', fake_db)
        monkeypatch.setattr(background, 'reset_stuck_processing_episodes', lambda: None)
        monkeypatch.setattr(background, '_run_tick', lambda fn, name: None)
        monkeypatch.setattr(background, '_start_geo_lookup', lambda: None)
        seen = []
        monkeypatch.setattr(background, '_maybe_checkpoint_wal', seen.append)
        registry = MagicMock()
        background._run_maintenance_tick(registry)
        assert seen == [registry]

    def test_failure_is_logged_not_raised(self, monkeypatch):
        monkeypatch.setattr(background.geo_lookup, 'run_geo_lookup',
                            lambda db: (_ for _ in ()).throw(RuntimeError('boom')))
        background._run_geo_lookup_safely()


class TestYouTubeTicksWired:
    def test_sponsorblock_and_ytdlp_ticks_run_each_pass(self, monkeypatch):
        names = []
        _run_refresh_loop(monkeypatch, [_outage_result(False)], 1)
        monkeypatch.setattr(background, '_run_tick', lambda fn, name: names.append(name))
        monkeypatch.setattr(background, 'shutdown_event', _FakeEvent(1))
        background.background_rss_refresh()
        assert 'youtube_sponsorblock_tick' in names
        assert 'youtube_ytdlp_update_tick' in names


class _InlineThread:
    """Runs the target when started, so the test needs no wait."""

    def __init__(self, target, name=None, daemon=None):
        self.target = target
        self.started = False

    def start(self):
        self.started = True
        self.target()

    def is_alive(self):
        return False


def _upgrade_harness(monkeypatch, pending, ok=True):
    fake_db = MagicMock()
    fake_db.pending_upgrade_steps.return_value = pending
    fake_db.run_deferred_upgrade_steps.return_value = ok
    monkeypatch.setattr(background, 'db', fake_db)
    monkeypatch.setattr(background.threading, 'Thread', _InlineThread)
    monkeypatch.setitem(background._UPGRADE_STATE, 'thread', None)
    monkeypatch.setitem(background._UPGRADE_STATE, 'retry_at', None)
    return fake_db


def test_pending_upgrade_steps_run_on_a_background_thread(monkeypatch):
    fake_db = _upgrade_harness(monkeypatch, ['redact_stored_error_text'])
    background.start_deferred_upgrade_steps()
    fake_db.run_deferred_upgrade_steps.assert_called_once()


def test_nothing_starts_when_no_step_is_pending(monkeypatch):
    fake_db = _upgrade_harness(monkeypatch, [])
    background.start_deferred_upgrade_steps()
    fake_db.run_deferred_upgrade_steps.assert_not_called()


def test_a_failed_step_is_retried_after_an_hour_not_before(monkeypatch):
    fake_db = _upgrade_harness(monkeypatch, ['redact_stored_error_text'], ok=False)
    background.start_deferred_upgrade_steps(clock=lambda: 1000.0)
    background.start_deferred_upgrade_steps(clock=lambda: 1000.0 + 3599.0)
    assert fake_db.run_deferred_upgrade_steps.call_count == 1
    fake_db.run_deferred_upgrade_steps.return_value = True
    background.start_deferred_upgrade_steps(clock=lambda: 1000.0 + 3600.0)
    assert fake_db.run_deferred_upgrade_steps.call_count == 2
    assert background._UPGRADE_STATE['retry_at'] is None


def test_a_still_failing_step_keeps_the_hourly_interval(monkeypatch):
    fake_db = _upgrade_harness(monkeypatch, ['redact_stored_error_text'], ok=False)
    background.start_deferred_upgrade_steps(clock=lambda: 0.0)
    background.start_deferred_upgrade_steps(clock=lambda: 3600.0)
    assert background._UPGRADE_STATE['retry_at'] == 7200.0
    background.start_deferred_upgrade_steps(clock=lambda: 7199.0)
    assert fake_db.run_deferred_upgrade_steps.call_count == 2


def test_a_raising_run_logs_type_and_message_redacted_and_schedules_a_retry(monkeypatch, caplog):
    fake_db = _upgrade_harness(monkeypatch, ['redact_stored_error_text'])
    key = 'ab' * 32
    fake_db.run_deferred_upgrade_steps.side_effect = RuntimeError(
        f'boom fetching https://user:hunter2@example.com/feed?token=qq&k=1 key {key}')
    caplog.handler.addFilter(QueryStringRedactingFilter())
    with caplog.at_level('WARNING'):
        background.start_deferred_upgrade_steps(clock=lambda: 10.0)
    assert background._UPGRADE_STATE['retry_at'] == 3610.0
    assert 'Deferred upgrade steps failed with RuntimeError: boom fetching' in caplog.text
    assert 'hunter2' not in caplog.text and 'token=qq' not in caplog.text and key not in caplog.text


def test_the_maintenance_tick_starts_the_upgrade_steps(monkeypatch):
    started = []
    monkeypatch.setattr(background, 'start_deferred_upgrade_steps', lambda: started.append(1))
    monkeypatch.setattr(background, '_start_geo_lookup', lambda: None)
    monkeypatch.setattr(background, '_maybe_checkpoint_wal', lambda registry: None)
    monkeypatch.setattr(background, 'reset_stuck_processing_episodes', lambda: None)
    monkeypatch.setattr(background, '_run_tick', lambda fn, name: None)
    fake_db = MagicMock()
    fake_db.reset_orphaned_queue_items.return_value = (0, 0)
    fake_db.reset_failed_queue_items.return_value = 0
    fake_db.clear_expired_failed_queue_items.return_value = 0
    monkeypatch.setattr(background, 'db', fake_db)
    background._run_maintenance_tick(MagicMock())
    assert started == [1]


class TestAuthFailureCleanup:
    @pytest.fixture
    def conn(self, monkeypatch):
        monkeypatch.setattr(background.db, 'cleanup_old_episodes', lambda storage=None: (0, 0.0))
        monkeypatch.setattr(background.db, 'get_all_podcasts', lambda: [])
        monkeypatch.setattr(background.run_log, 'sweep_expired_logs', lambda *a: (0, 0))
        monkeypatch.setattr(background.storage, 'sweep_peaks_temp_files', lambda: 0)
        conn = background.db.get_connection()
        conn.execute("DELETE FROM auth_failures")
        conn.commit()
        yield conn
        conn.execute("DELETE FROM auth_failures")
        conn.commit()

    @staticmethod
    def _insert(conn, ip, last_failed_at, locked_until=None):
        conn.execute(
            "INSERT INTO auth_failures (ip, failed_count, first_failed_at, last_failed_at, locked_until) "
            "VALUES (?, 1, ?, ?, ?)", (ip, last_failed_at, last_failed_at, locked_until))
        conn.commit()

    @staticmethod
    def _ips(conn):
        return {r[0] for r in conn.execute("SELECT ip FROM auth_failures")}

    def test_expired_row_is_removed_and_live_rows_are_kept(self, conn):
        now = datetime.now(timezone.utc)
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        old = (now - timedelta(days=2)).strftime(fmt)
        recent = now.strftime(fmt)
        future = (now + timedelta(hours=1)).strftime(fmt)
        self._insert(conn, '203.0.113.1', old)
        self._insert(conn, '203.0.113.2', recent)
        self._insert(conn, '203.0.113.3', old, locked_until=future)

        background.run_cleanup()

        assert self._ips(conn) == {'203.0.113.2', '203.0.113.3'}

    def test_a_failing_sweep_does_not_stop_the_rest_of_the_pass(self, conn, monkeypatch):
        def boom():
            raise RuntimeError('db busy')
        monkeypatch.setattr(background.db, 'cleanup_auth_failures', boom)
        pruned = []
        monkeypatch.setattr(background.db, 'prune_downloads', lambda days: pruned.append(days))
        monkeypatch.setitem(background._DOWNLOAD_STATE, 'last_prune', 0)

        background.run_cleanup()

        assert pruned


def test_a_signed_out_session_is_kept_as_long_as_its_cookie_could_be_accepted(monkeypatch):
    monkeypatch.setattr(background.db, 'cleanup_old_episodes', lambda storage=None: (0, 0.0))
    monkeypatch.setattr(background.db, 'get_all_podcasts', lambda: [])
    monkeypatch.setattr(background.run_log, 'sweep_expired_logs', lambda *a: (0, 0))
    monkeypatch.setattr(background.storage, 'sweep_peaks_temp_files', lambda: 0)
    conn = background.db.get_connection()
    lifetime = main_app.app.permanent_session_lifetime
    # Kept a day longer, in case the clock is set back.
    ages = {'a' * 64: lifetime + timedelta(hours=23), 'b' * 64: lifetime + timedelta(hours=25)}
    conn.execute("DELETE FROM signed_out_sessions")
    for session_hash, age in ages.items():
        conn.execute("INSERT INTO signed_out_sessions (session_hash, signed_out_at) VALUES (?, ?)",
                     (session_hash, (datetime.now(timezone.utc) - age).strftime(ISO_FORMAT)))
    conn.commit()

    background.run_cleanup()

    assert {r[0] for r in conn.execute("SELECT session_hash FROM signed_out_sessions")} == {'a' * 64}
