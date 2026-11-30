"""A provider that answers 429 with no reset time for minutes (#1122): early pass stop, consecutive-429 hold,
shared streak, and the retry cap."""
import threading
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
    RATE_LIMIT_STREAK_COOLDOWN_SECONDS, RATE_LIMIT_STREAK_THRESHOLD,
    get_active_hold, get_rate_limit_streak, hold_queue_for_provider_limit,
)
from tests.unit.provider_error_fakes import FakeProviderError, FakeResponse, call_window
from utils import llm_call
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
    conn.execute("DELETE FROM settings WHERE key LIKE 'rate_limit_429_streak%'")
    conn.commit()
    yield
    _set_hold_enabled(False)


def _provider():
    return llm_client.get_effective_provider()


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
        assert 'windows failed' in failure['error'] and 'provider rate limit reached' in failure['error']
        assert visited == [0, 1, 2]  # 3/10 > 0.25
        assert out[2] == 10  # the 7 skipped windows are unexamined, so counted failed
        assert out[7] == {'rate_limit': 10}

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
        assert out[2] == 40  # unexamined windows count as failed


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


class TestRetryCap:
    ERROR = Exception('Ad detection failed: 4/10 detection windows failed '
                      '(last error: FakeProviderError, status=429: provider rate limit reached)')

    def test_rate_limited_failures_count_toward_the_cap(self, seeded):
        _fail(seeded, self.ERROR)
        episode = db.get_episode(SLUG, seeded)
        assert episode['retry_count'] == 1
        assert episode['status'] == 'failed'

    def test_cap_ends_in_permanent_failure_naming_rate_limiting(self, seeded):
        from config import MAX_EPISODE_RETRIES
        db.upsert_episode(SLUG, seeded, retry_count=MAX_EPISODE_RETRIES - 1)
        with patch('main_app.pipeline.failure.fire_event') as fired:
            _fail(seeded, self.ERROR)
        episode = db.get_episode(SLUG, seeded)
        assert episode['status'] == 'permanently_failed'
        assert 'rate limit' in episode['error_message'].lower()
        assert 'giving up' in episode['error_message'].lower()
        assert fired.called

    def test_a_held_episode_is_not_counted(self, seeded):
        _set_hold_enabled(True)
        db.set_setting('rate_limit_hold_enabled', 'true')
        _fail(seeded, ProviderRateLimitedError(
            'provider rate limit reached', retry_after_seconds=600.0,
            provider_key='anthropic', credential_slot='primary'))
        episode = db.get_episode(SLUG, seeded)
        assert episode['status'] == 'pending'
        assert episode['retry_count'] == 0
        rate_limit_hold.clear_hold(db, 'anthropic:primary')
        db.set_setting('rate_limit_hold_enabled', 'false')
