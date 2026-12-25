"""Manual caps: daily count of requests that returned work, reset timezone, per-minute in-place wait."""
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from tests.app_bootstrap import authenticate_test_client, bootstrap

bootstrap('manual_cap_semantics_test_')

import run_context
from cancel import ProcessingCancelled
from llm_client import LLMResponse, ProviderRateLimitedError
from provider_budget import daily_window, manual_rate_limit_caps
from rate_limit_hold import (
    MANUAL_WAIT_TOTAL_SECONDS, enforce_provider_rate_limit, evaluate_provider_rate_limit,
    is_queue_paused, rate_limit_hold_tick, reserve_provider_request,
)
from utils import llm_call
from utils.time import ISO_FORMAT, utc_now


def _row(db, attempt_id, age_s, *, state='success', finalized=True, output_tokens=None,
         error_class=None, dispatch_count=1, slot='primary', created_at=None):
    created = created_at or (utc_now() - timedelta(seconds=age_s)).strftime(ISO_FORMAT)
    db.get_connection().execute(
        "INSERT INTO llm_call_usage (attempt_id, provider_key, credential_slot, configured_model, "
        "phase_key, created_at, finalized_at, state, output_tokens, error_class, dispatch_count) "
        "VALUES (?, 'anthropic', ?, 'm', 'detect', ?, ?, ?, ?, ?, ?)",
        (attempt_id, slot, created, created if finalized else None, state,
         output_tokens, error_class, dispatch_count))
    db.get_connection().commit()


def _attempt(label='w'):
    return dict(run_id='r', podcast_id=1, episode_id='e', phase_key='detection',
                invoking_pass=1, configured_model='m', window_label=label)


class TestDailyCountsReturnedWork:
    def test_rejected_rows_do_not_count_but_work_does(self, temp_db):
        since = (utc_now() - timedelta(hours=1)).strftime(ISO_FORMAT)
        _row(temp_db, 'ok', 30)
        _row(temp_db, 'cut', 30, state='failure', output_tokens=900,
             error_class='OutputTruncatedError')
        _row(temp_db, 'flight', 30, state='in_flight', finalized=False)
        for i, err in enumerate(('RateLimitError', 'InternalServerError',
                                 'APIConnectionError', 'APITimeoutError')):
            _row(temp_db, f'bad{i}', 30, state='failure', error_class=err)
        assert temp_db.count_daily_llm_requests('anthropic', 'primary', since) == 3

    def test_minute_window_still_counts_every_dispatch(self, temp_db):
        since = (utc_now() - timedelta(seconds=60)).strftime(ISO_FORMAT)
        _row(temp_db, 'ok', 10)
        _row(temp_db, 'bad', 10, state='failure', error_class='RateLimitError')
        assert temp_db.count_recent_llm_attempts('anthropic', 'primary', since) == 2

    def test_multi_dispatch_rows(self, temp_db):
        since = (utc_now() - timedelta(hours=1)).strftime(ISO_FORMAT)
        _row(temp_db, 'done', 10, dispatch_count=3)
        _row(temp_db, 'flight', 10, state='in_flight', finalized=False, dispatch_count=2)
        assert temp_db.count_daily_llm_requests('anthropic', 'primary', since) == 3

    def test_reservation_ignores_rejected_rows_for_the_day(self, temp_db):
        for i in range(3):
            _row(temp_db, f'bad{i}', 10, state='failure', error_class='RateLimitError')
        temp_db.set_setting('provider_requests_per_day', '1', is_default=False)
        caps = manual_rate_limit_caps('primary')
        first = temp_db.reserve_llm_attempt(
            provider_key='anthropic', credential_slot='primary', caps=caps, **_attempt())
        assert first['attempt_id'] is not None
        second = temp_db.reserve_llm_attempt(
            provider_key='anthropic', credential_slot='primary', caps=caps, **_attempt())
        assert second['blocked'] == 'rpd'

    def test_pre_start_check_uses_the_same_rule(self, temp_db):
        temp_db.set_setting('provider_requests_per_day', '2', is_default=False)
        _row(temp_db, 'bad1', 10, state='failure', error_class='RateLimitError')
        _row(temp_db, 'bad2', 10, state='failure', error_class='InternalServerError')
        _row(temp_db, 'ok', 10)
        assert evaluate_provider_rate_limit(temp_db, 'anthropic', 'primary') is None
        _row(temp_db, 'cut', 10, state='failure', output_tokens=5,
             error_class='OutputTruncatedError')
        assert evaluate_provider_rate_limit(temp_db, 'anthropic', 'primary') is not None

    def test_failed_reservation_releases_daily_hold(self, temp_db):
        temp_db.set_setting('provider_requests_per_day', '1', is_default=False)
        attempt, _ = reserve_provider_request(temp_db, 'anthropic', attempt=_attempt())
        assert enforce_provider_rate_limit(temp_db, 'anthropic')
        rate_limit_hold_tick(temp_db)
        assert is_queue_paused(temp_db, 'anthropic')
        temp_db.finalize_llm_attempt(attempt, state='failure', error_class='RateLimitError')
        rate_limit_hold_tick(temp_db)
        assert not is_queue_paused(temp_db, 'anthropic')


class TestHoldTickChecksStoredCap:
    """The tick re-checks only the cap that tripped, and falls back to a full check before lifting."""

    @staticmethod
    def _daily_hold(db):
        db.set_setting('provider_requests_per_day', '1', is_default=False)
        _row(db, 'ok', 10)
        assert enforce_provider_rate_limit(db, 'anthropic')
        assert db.get_setting('rate_limit_hold_cap:anthropic:primary') == 'rpd'

    @staticmethod
    def _spies(db):
        return {name: patch.object(db, name, wraps=getattr(db, name)) for name in (
            'count_daily_llm_requests', 'count_recent_llm_attempts', 'sum_recent_llm_tokens')}

    def _tick(self, db):
        patches = self._spies(db)
        mocks = {name: p.start() for name, p in patches.items()}
        try:
            rate_limit_hold_tick(db)
        finally:
            for p in patches.values():
                p.stop()
        return mocks

    def test_daily_hold_tick_runs_only_the_daily_count(self, temp_db):
        self._daily_hold(temp_db)
        temp_db.set_setting('provider_requests_per_min', '100', is_default=False)
        temp_db.set_setting('provider_tokens_per_min', '100000', is_default=False)
        mocks = self._tick(temp_db)
        assert mocks['count_daily_llm_requests'].call_count == 1
        assert mocks['count_recent_llm_attempts'].call_count == 0
        assert mocks['sum_recent_llm_tokens'].call_count == 0
        assert is_queue_paused(temp_db, 'anthropic')

    def test_hold_without_stored_cap_runs_the_full_evaluation(self, temp_db):
        self._daily_hold(temp_db)
        temp_db.clear_setting('rate_limit_hold_cap:anthropic:primary')
        temp_db.set_setting('provider_requests_per_min', '100', is_default=False)
        temp_db.set_setting('provider_tokens_per_min', '100000', is_default=False)
        mocks = self._tick(temp_db)
        assert mocks['count_daily_llm_requests'].call_count == 1
        assert mocks['count_recent_llm_attempts'].call_count == 1
        assert mocks['sum_recent_llm_tokens'].call_count == 1
        assert is_queue_paused(temp_db, 'anthropic')

    def test_cleared_cap_with_another_tripped_stays_held(self, temp_db):
        self._daily_hold(temp_db)
        temp_db.set_setting('provider_requests_per_day', '5', is_default=False)
        temp_db.set_setting('provider_requests_per_min', '1', is_default=False)
        rate_limit_hold_tick(temp_db)
        assert is_queue_paused(temp_db, 'anthropic')

    def test_cleared_cap_with_nothing_else_tripped_lifts(self, temp_db):
        self._daily_hold(temp_db)
        temp_db.set_setting('provider_requests_per_day', '5', is_default=False)
        rate_limit_hold_tick(temp_db)
        assert not is_queue_paused(temp_db, 'anthropic')
        assert temp_db.get_setting('rate_limit_hold_cap:anthropic:primary') is None

    def test_reservation_refusal_stores_the_blocked_cap(self, temp_db):
        temp_db.set_setting('provider_requests_per_day', '1', is_default=False)
        reserve_provider_request(temp_db, 'anthropic', attempt=_attempt())
        _, hold_until = reserve_provider_request(temp_db, 'anthropic', attempt=_attempt())
        assert hold_until
        assert temp_db.get_setting('rate_limit_hold_cap:anthropic:primary') == 'rpd'


class TestResetTimezone:
    LA = 'America/Los_Angeles'

    def test_utc_window_is_utc_midnight(self):
        now = datetime(2026, 12, 24, 10, 30, tzinfo=timezone.utc)
        start, end = daily_window('UTC', now)
        assert start == datetime(2026, 12, 24, tzinfo=timezone.utc)
        assert end == datetime(2026, 12, 25, tzinfo=timezone.utc)

    def test_pacific_standard_window(self):
        now = datetime(2026, 12, 24, 3, 0, tzinfo=timezone.utc)
        start, end = daily_window(self.LA, now)
        assert start == datetime(2026, 12, 23, 8, 0, tzinfo=timezone.utc)
        assert end == datetime(2026, 12, 24, 8, 0, tzinfo=timezone.utc)

    def test_fall_back_day_is_25_hours(self):
        now = datetime(2026, 11, 1, 12, 0, tzinfo=timezone.utc)
        start, end = daily_window(self.LA, now)
        assert start == datetime(2026, 11, 1, 7, 0, tzinfo=timezone.utc)
        assert end == datetime(2026, 11, 2, 8, 0, tzinfo=timezone.utc)

    def test_spring_forward_day_is_23_hours(self):
        now = datetime(2026, 3, 8, 12, 0, tzinfo=timezone.utc)
        start, end = daily_window(self.LA, now)
        assert start == datetime(2026, 3, 8, 8, 0, tzinfo=timezone.utc)
        assert end == datetime(2026, 3, 9, 7, 0, tzinfo=timezone.utc)

    def test_caps_use_each_slots_own_timezone(self, temp_db):
        temp_db.set_setting('secondary_provider_requests_per_day_reset_timezone', self.LA,
                            is_default=False)
        temp_db.set_setting('secondary_provider_requests_per_day', '1', is_default=False)
        temp_db.set_setting('provider_requests_per_day', '1', is_default=False)
        now = datetime(2026, 12, 24, 3, 0, tzinfo=timezone.utc)
        with patch('provider_budget.utc_now', return_value=now):
            secondary = manual_rate_limit_caps('secondary')
            primary = manual_rate_limit_caps('primary')
        assert secondary['day_since'] == '2026-12-23T08:00:00Z'
        assert secondary['day_reset_at'] == datetime(2026, 12, 24, 8, tzinfo=timezone.utc)
        assert primary['day_since'] == '2026-12-24T00:00:00Z'

    def test_reset_and_hold_follow_the_timezone(self, temp_db):
        temp_db.set_setting('provider_requests_per_day', '1', is_default=False)
        temp_db.set_setting('provider_requests_per_day_reset_timezone', self.LA, is_default=False)
        _row(temp_db, 'ok', 10)
        now = utc_now()
        _, end = daily_window(self.LA, now)
        assert evaluate_provider_rate_limit(temp_db, 'anthropic', 'primary') == end.strftime(ISO_FORMAT)

    def test_count_window_starts_at_local_midnight(self, temp_db):
        temp_db.set_setting('provider_requests_per_day', '1', is_default=False)
        temp_db.set_setting('provider_requests_per_day_reset_timezone', self.LA, is_default=False)
        start, _ = daily_window(self.LA, utc_now())
        before = (start - timedelta(minutes=5)).strftime(ISO_FORMAT)
        _row(temp_db, 'yesterday', 0, created_at=before)
        assert evaluate_provider_rate_limit(temp_db, 'anthropic', 'primary') is None


@pytest.fixture
def hdr(app_client):
    token = authenticate_test_client(app_client)
    yield token
    from api import get_database
    for key in ('provider_requests_per_day_reset_timezone',
                'secondary_provider_requests_per_day_reset_timezone'):
        get_database().clear_setting(key)


class TestTimezoneSettingsApi:
    def test_round_trip_and_default(self, app_client, hdr):
        body = app_client.get('/api/v1/settings').get_json()
        assert body['providerRequestsPerDayResetTimezone']['value'] == 'UTC'
        assert body['secondaryProviderRequestsPerDayResetTimezone']['value'] == 'UTC'
        r = app_client.put('/api/v1/settings/ad-detection', json={
            'providerRequestsPerDayResetTimezone': 'America/Los_Angeles',
            'providerBRequestsPerDayResetTimezone': 'Europe/London'}, headers=hdr)
        assert r.status_code == 200, r.get_json()
        body = app_client.get('/api/v1/settings').get_json()
        assert body['providerRequestsPerDayResetTimezone']['value'] == 'America/Los_Angeles'
        assert body['secondaryProviderRequestsPerDayResetTimezone']['value'] == 'Europe/London'

    @pytest.mark.parametrize('value', ['Mars/Base', '', 5, None])
    def test_invalid_name_is_rejected_without_writes(self, app_client, hdr, value):
        r = app_client.put('/api/v1/settings/ad-detection', json={
            'providerRequestsPerMin': 9,
            'secondaryProviderRequestsPerDayResetTimezone': value}, headers=hdr)
        assert r.status_code == 400
        assert 'secondaryProviderRequestsPerDayResetTimezone' in r.get_json()['error']
        body = app_client.get('/api/v1/settings').get_json()
        assert body['providerRequestsPerMin']['value'] != 9
        assert body['secondaryProviderRequestsPerDayResetTimezone']['value'] == 'UTC'


def _fill_minute(db, n=1):
    for i in range(n):
        _row(db, f'min{i}', 5, state='in_flight', finalized=False)


def _caps_patch(**caps):
    def fake(slot='primary'):
        base = manual_rate_limit_caps(slot)
        base.update(rpm=0, rpd=0, tpm=0)
        base.update(caps)
        if base['rpd'] > 0 and base['day_since'] is None:
            start, base['day_reset_at'] = daily_window('UTC', utc_now())
            base['day_since'] = start.strftime(ISO_FORMAT)
        return base
    return patch('rate_limit_hold.manual_rate_limit_caps', side_effect=fake)


class TestPerMinuteCapWaitsInPlace:
    def test_rpm_waits_then_reserves_without_a_hold(self, temp_db):
        _fill_minute(temp_db)
        waits = []

        def wait(seconds):
            waits.append(seconds)
            temp_db.get_connection().execute("DELETE FROM llm_call_usage")
            temp_db.get_connection().commit()
            return True

        with _caps_patch(rpm=1):
            attempt_id, hold = reserve_provider_request(
                temp_db, 'anthropic', 'primary', attempt=_attempt(), wait=wait)
        assert attempt_id is not None and hold is None
        assert len(waits) == 1 and 0 < waits[0] <= 60
        assert not is_queue_paused(temp_db, 'anthropic', 'primary')

    def test_tpm_waits_then_reserves_without_a_hold(self, temp_db):
        temp_db.get_connection().execute(
            "INSERT INTO llm_call_usage (attempt_id, provider_key, credential_slot, "
            "configured_model, phase_key, state, reserved_tokens) "
            "VALUES ('big', 'anthropic', 'primary', 'm', 'detect', 'in_flight', 500)")
        temp_db.get_connection().commit()
        waits = []

        def wait(seconds):
            waits.append(seconds)
            temp_db.get_connection().execute("DELETE FROM llm_call_usage")
            temp_db.get_connection().commit()
            return True

        with _caps_patch(tpm=100):
            attempt_id, hold = reserve_provider_request(
                temp_db, 'anthropic', 'primary', attempt=_attempt(), wait=wait)
        assert attempt_id is not None and hold is None
        assert len(waits) == 1 and 0 < waits[0] <= 60
        assert not is_queue_paused(temp_db, 'anthropic', 'primary')

    def test_rpd_still_holds_without_waiting(self, temp_db):
        _row(temp_db, 'ok', 10)
        waits = []
        with _caps_patch(rpd=1, rpm=1):
            attempt_id, hold = reserve_provider_request(
                temp_db, 'anthropic', 'primary', attempt=_attempt(),
                wait=lambda s: waits.append(s) or True)
        assert attempt_id is None and hold
        assert waits == []
        assert is_queue_paused(temp_db, 'anthropic', 'primary')

    def test_wait_is_bounded_then_falls_back_to_the_hold(self, temp_db):
        _fill_minute(temp_db)
        waits = []
        with _caps_patch(rpm=1):
            attempt_id, hold = reserve_provider_request(
                temp_db, 'anthropic', 'primary', attempt=_attempt(),
                wait=lambda s: waits.append(s) or True)
        assert attempt_id is None and hold
        assert sum(waits) == pytest.approx(MANUAL_WAIT_TOTAL_SECONDS)
        assert len(waits) >= 2
        assert is_queue_paused(temp_db, 'anthropic', 'primary')

    def test_gave_up_wait_falls_back_to_the_hold(self, temp_db):
        _fill_minute(temp_db)
        with _caps_patch(rpm=1):
            attempt_id, hold = reserve_provider_request(
                temp_db, 'anthropic', 'primary', attempt=_attempt(), wait=lambda s: False)
        assert attempt_id is None and hold

    def test_without_a_waiter_the_hold_is_recorded(self, temp_db):
        _fill_minute(temp_db)
        with _caps_patch(rpm=1):
            attempt_id, hold = reserve_provider_request(
                temp_db, 'anthropic', 'primary', attempt=_attempt())
        assert attempt_id is None and hold

    def test_pre_start_check_stamps_no_hold_for_a_short_minute_wait(self, temp_db):
        temp_db.set_setting('provider_requests_per_min', '1', is_default=False)
        _fill_minute(temp_db)
        assert enforce_provider_rate_limit(temp_db, 'anthropic', 'primary') is None
        assert not is_queue_paused(temp_db, 'anthropic', 'primary')

    def test_pre_start_check_still_holds_for_the_daily_cap(self, temp_db):
        temp_db.set_setting('provider_requests_per_day', '1', is_default=False)
        _row(temp_db, 'ok', 10)
        assert enforce_provider_rate_limit(temp_db, 'anthropic', 'primary') is not None
        assert is_queue_paused(temp_db, 'anthropic', 'primary')


class _Client:
    def __init__(self):
        self.calls = 0

    def messages_create(self, **kwargs):
        self.calls += 1
        return LLMResponse(content='ok', model='m', usage={'input_tokens': 1, 'output_tokens': 1})


def _dispatch(client):
    return llm_call._ledger_call_once(
        client, {}, 'm', phase_key='detection', invoking_pass=1,
        provider_key='anthropic', credential_slot='primary',
        slug='example-podcast', episode_id='a1b2c3d4e5f6', call_label='window')


class TestDispatchWaiting:
    def test_rpm_refusal_sleeps_then_dispatches_with_no_hold(self, temp_db, monkeypatch):
        _fill_minute(temp_db)
        slept = []

        def fake_sleep(seconds):
            slept.append(seconds)
            temp_db.get_connection().execute("DELETE FROM llm_call_usage")
            temp_db.get_connection().commit()

        monkeypatch.setattr(llm_call.time, 'sleep', fake_sleep)
        client = _Client()
        with _caps_patch(rpm=1):
            assert _dispatch(client).content == 'ok'
        assert client.calls == 1 and slept
        assert not is_queue_paused(temp_db, 'anthropic', 'primary')

    def test_rpd_refusal_raises_and_holds(self, temp_db, monkeypatch):
        _row(temp_db, 'ok', 10)
        monkeypatch.setattr(llm_call.time, 'sleep', lambda s: pytest.fail('must not sleep'))
        with _caps_patch(rpd=1), pytest.raises(ProviderRateLimitedError) as caught:
            _dispatch(_Client())
        assert caught.value.manual is True
        assert is_queue_paused(temp_db, 'anthropic', 'primary')

    def test_cancellation_during_the_wait_raises(self, temp_db, monkeypatch):
        _fill_minute(temp_db)

        def cancelled():
            raise ProcessingCancelled('stop')

        monkeypatch.setattr(run_context, 'raise_if_cancelled', cancelled)
        monkeypatch.setattr(llm_call.time, 'sleep', lambda s: pytest.fail('must not sleep'))
        client = _Client()
        with _caps_patch(rpm=1), pytest.raises(ProcessingCancelled):
            _dispatch(client)
        assert client.calls == 0
        assert not is_queue_paused(temp_db, 'anthropic', 'primary')
