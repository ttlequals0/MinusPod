"""A provider that answers 429 with no reset time for minutes (#1122): early pass stop, consecutive-429 hold,
shared streak, and the retry cap."""
import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('persistent_429_test_')

import llm_client
import rate_limit_hold
from ad_detector import AdDetector, WindowResult
from database import Database
from llm_capabilities import PASS_AD_DETECTION_1
from llm_client import ProviderRateLimitedError
from main_app import db
from main_app.pipeline.failure import _handle_processing_failure
from rate_limit_hold import (
    RATE_LIMIT_STREAK_COOLDOWN_SECONDS, RATE_LIMIT_STREAK_KEY, RATE_LIMIT_STREAK_THRESHOLD,
    get_active_hold, hold_queue_for_provider_limit,
)
from tests.unit.provider_error_fakes import FakeProviderError, FakeResponse, call_window
from utils import llm_call

_REAL_SLEEP = llm_call._sleep_before_retry


def get_rate_limit_streak(database, provider_key, credential_slot):
    return database.get_setting_int(f'{RATE_LIMIT_STREAK_KEY}:{provider_key}:{credential_slot}', 0)
from utils.circuit_breaker import CircuitBreaker


class _Throttled(FakeProviderError):
    """A proxy concurrency limit: 429, no Retry-After, no reset field."""
    def __init__(self, message='429 rate limit: max parallel requests reached'):
        super().__init__(message, status_code=429)


class _Client:
    def __init__(self, *results):
        self.results = results
        self.calls = 0

    def messages_create(self, **kwargs):
        result = self.results[min(self.calls, len(self.results) - 1)]
        self.calls += 1
        if isinstance(result, Exception):
            raise result
        return result


class _Ok:
    content = '[]'
    usage = None
    finish_reason = 'stop'
    model = 'test-model'


def _set_hold_enabled(enabled):
    Database().set_setting('rate_limit_hold_enabled', 'true' if enabled else 'false')
    llm_client.invalidate_provider_cache()


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setattr(llm_call.time, 'sleep', lambda s: None)
    monkeypatch.setattr(llm_call, '_sleep_before_retry', lambda delay, **kw: True)
    _set_hold_enabled(True)
    conn = Database().get_connection()
    conn.execute("DELETE FROM settings WHERE key LIKE 'rate_limit_429_%'")
    conn.commit()
    # Most tests need a streak old enough to hold; the span tests restore the real clock.
    monkeypatch.setattr(llm_call, 'streak_age_seconds', lambda *a: 60.0)
    yield
    _set_hold_enabled(False)


def _provider():
    return llm_client.get_effective_provider()


def _expire_streak_hold():
    database = Database()
    database.set_setting(f'rate_limit_429_until:{_provider()}:primary', '2000-01-01T00:00:00Z')


class TestWindowAttempts:
    def test_unspecified_429_spends_five_attempts_per_window(self):
        # Fixed by neither change: the per-window ladder is 3 loop attempts plus 2 rungs at max_retries=2.
        _set_hold_enabled(False)
        client = _Client(_Throttled())
        response, error = call_window(client, max_retries=2)
        assert response is None
        assert client.calls == 5
        assert llm_client.is_rate_limit_error(error)

    def test_breaker_does_not_count_429(self):
        client = llm_client.AnthropicClient(api_key='k')
        client._client = MagicMock()
        client._client.messages.create.side_effect = _Throttled()
        breaker = CircuitBreaker('t', failure_threshold=3, recovery_timeout=60)
        client.set_circuit_breaker(breaker)
        for _ in range(10):
            with pytest.raises(FakeProviderError):
                client.messages_create(model='m', max_tokens=10, system='s',
                                       messages=[{'role': 'user', 'content': 'x'}])
        assert breaker.state == 'closed'


class TestConsecutive429Hold:
    def test_threshold_unspecified_429s_return_a_hold_error(self):
        client = _Client(_Throttled())
        response, error = call_window(client, max_retries=5)
        assert response is None
        assert client.calls == RATE_LIMIT_STREAK_THRESHOLD
        assert isinstance(error, ProviderRateLimitedError)
        assert error.retry_after_seconds == RATE_LIMIT_STREAK_COOLDOWN_SECONDS
        assert error.provider_key == _provider()
        assert error.credential_slot == 'primary'

    def test_below_threshold_is_not_held(self):
        client = _Client(*([_Throttled()] * (RATE_LIMIT_STREAK_THRESHOLD - 1)), _Ok())
        response, error = call_window(client, max_retries=5)
        assert response is not None and error is None

    def test_success_resets_the_count(self):
        results = [_Throttled()] * (RATE_LIMIT_STREAK_THRESHOLD - 1) + [_Ok()]
        call_window(_Client(*results), max_retries=5)
        assert get_rate_limit_streak(Database(), _provider(), 'primary') == 0
        response, error = call_window(_Client(*results), max_retries=5)
        assert response is not None and error is None

    def test_count_lives_in_the_shared_database(self):
        call_window(_Client(_Throttled()), max_retries=1)
        assert get_rate_limit_streak(Database(), _provider(), 'primary') > 0
        row = Database().get_connection().execute(
            "SELECT value FROM settings WHERE key = ?",
            (f'rate_limit_429_streak:{_provider()}:primary',)).fetchone()
        assert row is not None

    def test_stale_count_starts_over(self):
        database = Database()
        rate_limit_hold.count_unspecified_rate_limit(database, 'p', 'primary')
        database.get_connection().execute(
            "UPDATE settings SET updated_at = '2000-01-01T00:00:00Z' WHERE key LIKE 'rate_limit_429_streak%'")
        database.get_connection().commit()
        assert rate_limit_hold.count_unspecified_rate_limit(database, 'p', 'primary') == 1

    def test_429_with_a_reset_time_is_not_counted(self):
        err = _Throttled()
        err.response = FakeResponse(headers={'Retry-After': '30'})
        client = _Client(err)
        response, error = call_window(client, max_retries=1)
        assert response is None
        assert not isinstance(error, ProviderRateLimitedError)
        assert get_rate_limit_streak(Database(), _provider(), 'primary') == 0

    def test_hold_toggle_off_never_holds(self):
        _set_hold_enabled(False)
        client = _Client(_Throttled())
        response, error = call_window(client, max_retries=5)
        assert not isinstance(error, ProviderRateLimitedError)
        assert client.calls > RATE_LIMIT_STREAK_THRESHOLD

    def test_failover_429_holds_only_the_failover_slot(self):
        client = _Client(_Throttled())
        response, error = llm_call.call_llm_for_window(
            llm_client=client, model='test-model', system_prompt='s', prompt='u',
            llm_timeout=1.0, max_retries=5, max_tokens=100, slug='t', episode_id='e',
            window_label='w', phase_key='test', provider='openrouter', credential_slot='failover')
        assert isinstance(error, ProviderRateLimitedError)
        assert error.credential_slot == 'failover'
        assert get_rate_limit_streak(Database(), 'openrouter', 'primary') == 0
        database = Database()
        hold_queue_for_provider_limit(
            database, error, slug='t', episode_id='e', podcast_name='p',
            provider_key=error.provider_key, credential_slot=error.credential_slot)
        assert get_active_hold(database, 'openrouter', 'primary') == (None, None)
        assert get_active_hold(database, 'openrouter', 'failover')[0]
        rate_limit_hold.clear_hold(database, 'openrouter:failover')

    def test_cooldown_doubles_per_streak_hold_and_success_resets_it(self):
        cooldowns = []
        for _ in range(5):
            _response, error = call_window(_Client(_Throttled()), max_retries=5)
            cooldowns.append(error.retry_after_seconds)
            _expire_streak_hold()
        assert cooldowns == [600.0, 1200.0, 2400.0, 3600.0, 3600.0]
        call_window(_Client(_Ok()), max_retries=5)
        _response, error = call_window(_Client(_Throttled()), max_retries=5)
        assert error.retry_after_seconds == 600.0

    def test_a_burst_inside_the_minimum_span_does_not_hold(self, monkeypatch):
        monkeypatch.setattr(llm_call, 'streak_age_seconds', rate_limit_hold.streak_age_seconds)
        client = _Client(_Throttled(), _Throttled(), _Throttled(), _Throttled(),
                         _Throttled(), _Throttled(), _Ok())
        response, error = call_window(client, max_retries=6)
        assert response is not None and error is None

    def test_parallel_windows_each_throttled_once_do_not_hold(self, monkeypatch):
        monkeypatch.setattr(llm_call, 'streak_age_seconds', rate_limit_hold.streak_age_seconds)
        outcomes = []
        barrier = threading.Barrier(5)

        def window():
            client = _Client(_Throttled(), _Ok())
            barrier.wait()
            outcomes.append(call_window(client, max_retries=3))

        threads = [threading.Thread(target=window) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(outcomes) == 5
        assert all(response is not None and error is None for response, error in outcomes)

    def test_parallel_windows_after_a_hold_expires_share_one_hold_and_one_log_line(self, caplog):
        call_window(_Client(_Throttled()), max_retries=5)
        _expire_streak_hold()
        caplog.clear()
        outcomes = []
        barrier = threading.Barrier(4)

        def window():
            barrier.wait()
            outcomes.append(call_window(_Client(_Throttled()), max_retries=5)[1])

        threads = [threading.Thread(target=window) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(outcomes) == 4
        assert all(1190.0 <= error.retry_after_seconds <= 1200.0 for error in outcomes)
        assert max(error.retry_after_seconds for error in outcomes) == 1200.0
        assert sum('holding queue' in r.getMessage() for r in caplog.records) == 1
        assert Database().get_setting_int(f'rate_limit_429_level:{_provider()}:primary', 0) == 2

    def test_the_hold_log_names_a_streak_once_and_a_later_episode_joins_quietly(self, caplog):
        database = Database()
        _response, error = call_window(_Client(_Throttled()), max_retries=5)
        assert error.streak is True
        caplog.clear()
        with caplog.at_level('INFO', logger='rate_limit_hold'):
            for slug in ('a', 'b'):
                hold_queue_for_provider_limit(
                    database, error, slug=slug, episode_id='e', podcast_name='p',
                    provider_key=error.provider_key, credential_slot=error.credential_slot)
        warned = [r for r in caplog.records if r.levelname == 'WARNING' and 'paused until' in r.getMessage()]
        joined = [r for r in caplog.records if r.levelname == 'INFO' and 'joined the hold' in r.getMessage()]
        assert len(warned) == 1 and 'consecutive rate limits' in warned[0].getMessage()
        assert 'provider reset' not in warned[0].getMessage()
        assert len(joined) == 1
        rate_limit_hold.clear_hold(database, f'{error.provider_key}:{error.credential_slot}')

    def test_an_expired_hold_clears_a_claim_that_outlives_it(self):
        database = Database()
        call_window(_Client(_Throttled()), max_retries=5)
        key = f'{_provider()}:primary'
        rate_limit_hold.record_hold_until(database, _provider(), '2000-01-01T00:00:00Z', force=True)
        rate_limit_hold.rate_limit_hold_tick(database)
        assert not database.get_setting(f'rate_limit_429_until:{key}')

    def test_lifting_a_hold_clears_the_streak(self):
        call_window(_Client(_Throttled()), max_retries=5)
        database = Database()
        assert get_rate_limit_streak(database, _provider(), 'primary') >= RATE_LIMIT_STREAK_THRESHOLD
        rate_limit_hold._lift_hold(database, _provider(), 'primary')
        assert get_rate_limit_streak(database, _provider(), 'primary') == 0
        _response, error = call_window(_Client(_Throttled()), max_retries=5)
        assert error.retry_after_seconds == 600.0  # level reset too

    def test_clearing_all_holds_clears_every_streak(self):
        call_window(_Client(_Throttled()), max_retries=5)
        rate_limit_hold.clear_all_holds(Database())
        row = Database().get_connection().execute(
            "SELECT COUNT(*) AS n FROM settings WHERE key LIKE 'rate_limit_429_%'").fetchone()
        assert row['n'] == 0

    def test_stop_signal_restores_the_previous_value(self):
        outer, inner = threading.Event(), threading.Event()
        with llm_call.window_stop_signal(outer):
            with llm_call.window_stop_signal(inner):
                pass
            outer.set()
            assert llm_call._retry_should_stop()
        assert not llm_call._retry_should_stop()

    def test_a_stop_signal_ends_the_retry_wait(self, monkeypatch):
        monkeypatch.setattr(llm_call, '_sleep_before_retry', _REAL_SLEEP)
        _set_hold_enabled(False)
        stop = threading.Event()
        stop.set()
        client = _Client(_Throttled())
        with llm_call.window_stop_signal(stop):
            response, error = call_window(client, max_retries=5)
        assert response is None
        assert client.calls == 1
        assert llm_client.is_rate_limit_error(error)


def _windows(n):
    return [{'start': i * 60.0, 'end': i * 60.0 + 60.0,
             'segments': [{'start': i * 60.0 + 1.0, 'end': i * 60.0 + 5.0, 'text': f'w{i}'}]}
            for i in range(n)]


def _failed(idx, error):
    return WindowResult(window_idx=idx, window_start=idx * 60.0, window_end=idx * 60.0 + 60.0,
                        ads=[], raw_response=None, failed=True, last_error=error)


def _ok(idx):
    return WindowResult(window_idx=idx, window_start=idx * 60.0, window_end=idx * 60.0 + 60.0,
                        ads=[], raw_response='r', failed=False, last_error=None)


def _run(detector, n):
    return detector._run_detection_pass(
        _windows(n), pass_label='Detection', model='x', system_prompt='x',
        description_section='x', podcast_name='p', episode_title='e', audio_analysis=None,
        progress_callback=None, progress_base=0, progress_range=100, slug='s', episode_id='1',
        pass_name=PASS_AD_DETECTION_1, window_label_prefix='Window', validate_timestamps=False)


@pytest.fixture
def sequential():
    with patch('ad_detector._resolve_parallel_windows', return_value=1):
        yield


@pytest.mark.usefixtures('sequential')
class TestEarlyStop:
    def _worker(self, results, visited):
        def worker(window_idx, **kwargs):
            visited.append(window_idx)
            return results(window_idx)
        return worker

    def test_stops_once_the_failed_window_threshold_is_met(self):
        detector = AdDetector(api_key='test-key')
        visited = []
        err = _Throttled()
        with patch.object(detector, '_process_single_window',
                          side_effect=self._worker(lambda i: _failed(i, err), visited)):
            out = _run(detector, 10)
        failure = out[3]
        assert failure is not None and failure['status'] == 'failed'
        assert failure['retryable'] is True
        assert '3/10 detection windows failed and 7 were not sent' in failure['error']
        assert 'provider rate limit reached' in failure['error']
        assert 'All 10' not in failure['error']
        assert failure['stopped_early'] is True and failure['windows_not_sent'] == 7
        assert visited == [0, 1, 2]  # 3/10 > 0.25
        assert out[2] == 3
        assert out[7] == {'rate_limit': 3}

    def test_a_recoverable_outage_class_is_not_cut_short(self):
        detector = AdDetector(api_key='test-key')
        visited = []
        err = FakeProviderError('boom', status_code=503)
        with patch.object(detector, '_process_single_window',
                          side_effect=self._worker(lambda i: _failed(i, err), visited)):
            _run(detector, 6)
        assert visited == list(range(6))  # the lost-window sweep may still recover these

    def test_a_held_window_stops_the_pass(self):
        detector = AdDetector(api_key='test-key')
        visited = []
        err = ProviderRateLimitedError('held', retry_after_seconds=600.0)
        with patch.object(detector, '_process_single_window',
                          side_effect=self._worker(lambda i: _failed(i, err), visited)):
            out = _run(detector, 10)
        assert visited == [0]
        assert out[3]['rate_limited_hold'] is True

    def test_a_hold_from_an_in_flight_window_is_not_lost(self):
        detector = AdDetector(api_key='test-key')
        held = ProviderRateLimitedError('held', retry_after_seconds=600.0)

        def worker(window_idx, **kwargs):
            if window_idx == 0:
                return _failed(0, _Throttled())
            threading.Event().wait(0.1)
            return _failed(window_idx, held if window_idx == 1 else _Throttled())

        with patch.object(detector, '_process_single_window', side_effect=worker), \
             patch('ad_detector._resolve_parallel_windows', return_value=2), \
             patch('ad_detector._resolve_max_failed_window_ratio', return_value=0.0):
            out = _run(detector, 6)
        assert out[3]['rate_limited_hold'] is True

    def test_a_passing_pass_still_runs_every_window(self):
        detector = AdDetector(api_key='test-key')
        visited = []
        with patch.object(detector, '_process_single_window',
                          side_effect=self._worker(_ok, visited)):
            out = _run(detector, 6)
        assert out[3] is None
        assert visited == list(range(6))

    def test_parallel_pass_stops_dispatching(self):
        detector = AdDetector(api_key='test-key')
        visited = []
        err = _Throttled()

        def slow(i):
            threading.Event().wait(0.02)
            return _failed(i, err)

        with patch.object(detector, '_process_single_window',
                          side_effect=self._worker(slow, visited)), \
             patch('ad_detector._resolve_parallel_windows', return_value=2):
            out = _run(detector, 40)
        assert out[3] is not None
        assert len(visited) < 40
        assert out[3]['stopped_early'] is True


SLUG = 'persistent-429-feed'


@pytest.fixture
def seeded():
    db.create_podcast(SLUG, 'https://example.com/feed.xml', title='Persistent 429 Test')
    db.upsert_episode(SLUG, 'ep-1', title='Episode 1', status='processing',
                      original_url='https://example.com/ep1.mp3', retry_count=0)
    yield 'ep-1'
    db.delete_podcast(SLUG)


def _fail(episode_id, error):
    episode_data = db.get_episode(SLUG, episode_id)
    with patch('main_app.processing.status_service'):
        _handle_processing_failure(SLUG, episode_id, 'Episode 1', 'Persistent 429 Test',
                                   episode_data, error, start_time=0.0)


class TestRateLimitAge:
    ERROR = Exception('Ad detection failed: 4/10 detection windows failed '
                      '(last error: FakeProviderError, status=429: provider rate limit reached)')

    def _since(self, episode_id):
        return db.get_episode(SLUG, episode_id).get('rate_limited_since')

    def _age(self, episode_id, hours):
        stamp = (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime('%Y-%m-%dT%H:%M:%SZ')
        db.upsert_episode(SLUG, episode_id, rate_limited_since=stamp)
        return stamp

    def test_first_rate_limited_failure_stamps_and_keeps_retry_count(self, seeded):
        _fail(seeded, self.ERROR)
        episode = db.get_episode(SLUG, seeded)
        assert episode['status'] == 'failed'
        assert episode['retry_count'] == 0
        assert episode['rate_limited_since']

    @pytest.mark.parametrize('hours', [1, 12, 47])
    def test_retried_without_counting_inside_48_hours(self, seeded, hours):
        stamp = self._age(seeded, hours)
        _fail(seeded, self.ERROR)
        episode = db.get_episode(SLUG, seeded)
        assert episode['status'] == 'failed'
        assert episode['retry_count'] == 0
        assert episode['rate_limited_since'] == stamp

    def test_given_up_after_48_hours_with_one_webhook(self, seeded):
        self._age(seeded, 49)
        with patch('main_app.pipeline.failure.fire_event') as fired:
            _fail(seeded, self.ERROR)
        episode = db.get_episode(SLUG, seeded)
        assert episode['status'] == 'permanently_failed'
        assert episode['error_message'].startswith('Giving up after 48 hours of provider rate limiting')
        assert fired.call_count == 1

    def test_a_different_failure_keeps_the_stamp_and_uses_retry_count(self, seeded):
        stamp = self._age(seeded, 5)
        _fail(seeded, ConnectionError('network down'))
        episode = db.get_episode(SLUG, seeded)
        assert episode['rate_limited_since'] == stamp
        assert episode['retry_count'] == 1

    def test_a_429_past_48_hours_after_another_transient_failure_is_given_up(self, seeded):
        stamp = self._age(seeded, 49)
        _fail(seeded, ConnectionError('network down'))
        assert self._since(seeded) == stamp
        db.upsert_episode(SLUG, seeded, status='processing')
        _fail(seeded, self.ERROR)
        assert db.get_episode(SLUG, seeded)['status'] == 'permanently_failed'

    def test_a_success_clears_the_stamp(self, seeded):
        from main_app.pipeline import finalize
        self._age(seeded, 5)
        with patch.object(finalize.common, '_require_publication_owner'), \
             patch.object(finalize, 'storage') as storage:
            storage.get_episode_path.return_value.stat.side_effect = OSError
            finalize._persist_episode_state(SLUG, seeded, 0, 0, 0, 60.0, 50.0, 1)
        assert self._since(seeded) is None

    def test_a_hold_stamps_the_age_but_is_not_a_failed_attempt(self, seeded):
        db.set_setting('rate_limit_hold_enabled', 'true')
        _fail(seeded, ProviderRateLimitedError(
            'provider rate limit reached', retry_after_seconds=600.0,
            provider_key='anthropic', credential_slot='primary'))
        episode = db.get_episode(SLUG, seeded)
        assert episode['status'] == 'pending'
        assert episode['retry_count'] == 0
        assert episode['rate_limited_since']
        rate_limit_hold.clear_hold(db, 'anthropic:primary')
        db.set_setting('rate_limit_hold_enabled', 'false')

    def test_a_hold_due_past_the_limit_gives_the_episode_up_and_keeps_the_hold(self, seeded):
        db.set_setting('rate_limit_hold_enabled', 'true')
        self._age(seeded, 100)
        with patch('main_app.pipeline.failure.fire_event') as fired:
            _fail(seeded, ProviderRateLimitedError(
                '5 consecutive rate limits', retry_after_seconds=3600.0,
                provider_key='anthropic', credential_slot='primary'))
        episode = db.get_episode(SLUG, seeded)
        assert episode['status'] == 'permanently_failed'
        assert episode['error_message'].startswith('Giving up after 48 hours of provider rate limiting')
        assert fired.call_count == 1
        assert rate_limit_hold.get_active_hold(db, 'anthropic', 'primary')[0]
        rate_limit_hold.clear_hold(db, 'anthropic:primary')
        db.set_setting('rate_limit_hold_enabled', 'false')

    def test_a_hold_at_47_hours_is_still_held(self, seeded):
        db.set_setting('rate_limit_hold_enabled', 'true')
        self._age(seeded, 47)
        _fail(seeded, ProviderRateLimitedError(
            '5 consecutive rate limits', retry_after_seconds=3600.0,
            provider_key='anthropic', credential_slot='primary'))
        assert db.get_episode(SLUG, seeded)['status'] == 'pending'
        rate_limit_hold.clear_hold(db, 'anthropic:primary')
        db.set_setting('rate_limit_hold_enabled', 'false')

    def test_the_jit_path_does_not_reach_permanent_failure_by_rate_limiting(self, seeded):
        # The play-request path fails an episode at retry_count >= the cap; rate limiting never raises it.
        for _ in range(8):
            db.upsert_episode(SLUG, seeded, status='processing')
            _fail(seeded, self.ERROR)
        episode = db.get_episode(SLUG, seeded)
        assert episode['retry_count'] == 0
        assert episode['status'] == 'failed'


class TestRateLimitedSinceColumn:
    def test_an_older_database_gains_the_column_without_losing_rows(self):
        conn = Database().get_connection()
        conn.execute("ALTER TABLE episodes DROP COLUMN rate_limited_since")
        conn.commit()
        db.create_podcast('column-feed', 'https://example.com/feed.xml', title='Column')
        db.upsert_episode('column-feed', 'ep-1', title='Keep me', status='failed',
                          original_url='https://example.com/ep1.mp3')
        for _ in range(2):
            Database()._add_episode_columns(conn)
        cols = [row['name'] for row in conn.execute("PRAGMA table_info(episodes)")]
        assert cols.count('rate_limited_since') == 1
        assert db.get_episode('column-feed', 'ep-1')['title'] == 'Keep me'
        db.delete_podcast('column-feed')


class TestFreshStartsClearTheStamp:
    """Operator and system restarts clear the stamp; automatic retries keep it."""
    STAMP = '2020-01-01T00:00:00Z'

    def _stamped(self, episode_id, **fields):
        db.upsert_episode(SLUG, episode_id, rate_limited_since=self.STAMP, **fields)

    def _since(self, episode_id):
        return db.get_episode(SLUG, episode_id)['rate_limited_since']

    def test_single_reprocess_clears_and_a_429_does_not_give_up_at_once(self, seeded):
        from reprocess_modes import reset_episode_for_reprocess
        self._stamped(seeded, status='permanently_failed')
        reset_episode_for_reprocess(db, SLUG, seeded, 'reprocess')
        assert self._since(seeded) is None
        db.upsert_episode(SLUG, seeded, status='processing')
        _fail(seeded, TestRateLimitAge.ERROR)
        assert db.get_episode(SLUG, seeded)['status'] == 'failed'

    def test_batch_reprocess_clears(self, seeded):
        from main_app import app
        self._stamped(seeded, status='processed')
        with app.test_client() as client, \
             patch('api.episodes.runs.clear_episode_for_mode'):
            with client.session_transaction() as sess:
                sess['authenticated'] = True
            response = client.post(f'/api/v1/feeds/{SLUG}/reprocess-all', json={'mode': 'reprocess'})
        assert response.status_code == 200
        assert self._since(seeded) is None

    def test_recut_clears(self, seeded):
        from api.episodes import runs
        self._stamped(seeded, status='failed')
        with patch('main_app.processing.start_background_processing', return_value=(True, None)):
            runs._queue_recut(db, SLUG, seeded, db.get_episode(SLUG, seeded),
                              db.get_podcast_by_slug(SLUG), bulk=False)
        assert self._since(seeded) is None

    def test_stranded_pending_requeue_clears(self, seeded):
        self._stamped(seeded, status='pending')
        db.get_connection().execute("DELETE FROM auto_process_queue")
        db.get_connection().commit()
        db.requeue_stranded_pending_episodes(
            SLUG, [{'episode_id': seeded, 'priority': 0}], '2026-01-01T00:00:00Z')
        assert self._since(seeded) is None

    def test_delete_episodes_reset_clears(self, seeded):
        self._stamped(seeded, status='failed')
        db.batch_reset_episodes_to_discovered(SLUG, [seeded])
        assert self._since(seeded) is None

    def test_automatic_retry_and_hold_requeue_keep_the_stamp(self, seeded):
        db.set_setting('rate_limit_hold_enabled', 'true')
        recent = (datetime.now(timezone.utc) - timedelta(hours=5)).strftime('%Y-%m-%dT%H:%M:%SZ')
        db.upsert_episode(SLUG, seeded, status='failed', retry_count=1, rate_limited_since=recent)
        podcast = db.get_podcast_by_slug(SLUG)
        conn = db.get_connection()
        conn.execute("DELETE FROM auto_process_queue")
        conn.execute(
            """INSERT INTO auto_process_queue (podcast_id, episode_id, original_url, title, status, attempts, updated_at)
               VALUES (?, ?, 'https://example.com/ep1.mp3', 'E', 'failed', 1, '2000-01-01T00:00:00Z')""",
            (podcast['id'], seeded))
        conn.commit()
        db.reset_failed_queue_items(max_retries=4, max_age_hours=10**6)
        assert self._since(seeded) == recent
        db.upsert_episode(SLUG, seeded, status='processing')
        _fail(seeded, ProviderRateLimitedError(
            'held', retry_after_seconds=600.0, provider_key='anthropic', credential_slot='primary'))
        episode = db.get_episode(SLUG, seeded)
        assert episode['rate_limited_since'] == recent
        assert episode['status'] == 'pending'
        rate_limit_hold.clear_hold(db, 'anthropic:primary')
        db.set_setting('rate_limit_hold_enabled', 'false')

    def test_entering_the_offline_queue_clears_the_stamp(self, seeded):
        from utils.errors import ServiceUnavailableError
        db.set_setting('offline_queue_enabled', 'true')
        self._stamped(seeded, status='processing')
        _fail(seeded, ServiceUnavailableError('llm', 'endpoint down'))
        episode = db.get_episode(SLUG, seeded)
        assert episode['status'] == 'deferred'
        assert episode['rate_limited_since'] is None
        db.set_setting('offline_queue_enabled', 'false')

    def test_a_sponsorblock_deferral_clears_the_stamp(self, seeded):
        from main_app.pipeline.sponsorblock import SponsorBlockDeferred
        self._stamped(seeded, status='processing')
        _fail(seeded, SponsorBlockDeferred('No SponsorBlock marks yet', '2030-01-01T00:00:00Z'))
        assert self._since(seeded) is None


class TestRealPassToDetectStage:
    def test_stopped_pass_with_pattern_markers_ends_as_a_retryable_failure(self):
        from tests.unit.test_degraded_detection import PATTERN_ADS, _call_detect
        detector = AdDetector(api_key='test-key')
        with patch('ad_detector._resolve_parallel_windows', return_value=1), \
             patch.object(detector, '_call_llm_for_window', return_value=(None, _Throttled())):
            out = detector._run_detection_pass(
                _windows(10), pass_label='Detection', model='x', system_prompt='x',
                description_section='x', podcast_name='p', episode_title='e', audio_analysis=None,
                progress_callback=None, progress_base=0, progress_range=100, slug='s', episode_id='1',
                pass_name=PASS_AD_DETECTION_1, window_label_prefix='Window', validate_timestamps=False)
        envelope = out[3]
        assert envelope['stopped_early'] is True
        run_stats = {}
        with pytest.raises(Exception, match='Ad detection failed') as raised:
            _call_detect({**envelope, 'ads': list(PATTERN_ADS), 'detection_stats': {}}, run_stats)
        assert 'detection_degraded' not in run_stats
        assert envelope['retryable'] is True
        from main_app.pipeline import common
        assert common.is_transient_error(raised.value)
