"""Tests for the circuit breaker utility."""
import pytest
from unittest.mock import patch

from utils.circuit_breaker import CircuitBreaker, CircuitBreakerOpen

# Mutable time for deterministic tests without sleeping
_mock_time = 0.0


def _get_mock_time():
    return _mock_time


def _advance_time(seconds):
    global _mock_time
    _mock_time += seconds


@pytest.fixture(autouse=True)
def reset_mock_time():
    global _mock_time
    _mock_time = 0.0


class TestCircuitBreakerStates:
    """Test circuit breaker state transitions."""

    def test_starts_closed(self):
        cb = CircuitBreaker("test", failure_threshold=3, recovery_timeout=10)
        assert cb.state == CircuitBreaker.CLOSED

    def test_stays_closed_below_threshold(self):
        cb = CircuitBreaker("test", failure_threshold=3, recovery_timeout=10)
        cb.record_failure()
        cb.record_failure()
        assert cb.state == CircuitBreaker.CLOSED

    def test_opens_at_threshold(self):
        cb = CircuitBreaker("test", failure_threshold=3, recovery_timeout=10)
        cb.record_failure()
        cb.record_failure()
        cb.record_failure()
        assert cb.state == CircuitBreaker.OPEN

    def test_success_resets_failure_count(self):
        cb = CircuitBreaker("test", failure_threshold=3, recovery_timeout=10)
        cb.record_failure()
        cb.record_failure()
        cb.record_success()
        cb.record_failure()
        cb.record_failure()
        assert cb.state == CircuitBreaker.CLOSED

    def test_check_raises_when_open(self):
        cb = CircuitBreaker("test", failure_threshold=2, recovery_timeout=60)
        cb.record_failure()
        cb.record_failure()
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()
        assert "test" in str(exc_info.value)
        assert exc_info.value.seconds_until_retry > 0

    def test_check_passes_when_closed(self):
        cb = CircuitBreaker("test", failure_threshold=3, recovery_timeout=10)
        cb.check()  # Should not raise

    @patch('utils.circuit_breaker.time.time', side_effect=_get_mock_time)
    def test_transitions_to_half_open_after_timeout(self, mock_time):
        cb = CircuitBreaker("test", failure_threshold=2, recovery_timeout=60)
        cb.record_failure()
        cb.record_failure()
        assert cb.state == CircuitBreaker.OPEN

        _advance_time(61)
        assert cb.state == CircuitBreaker.HALF_OPEN

    @patch('utils.circuit_breaker.time.time', side_effect=_get_mock_time)
    def test_half_open_success_closes(self, mock_time):
        cb = CircuitBreaker("test", failure_threshold=2, recovery_timeout=60)
        cb.record_failure()
        cb.record_failure()
        _advance_time(61)
        assert cb.state == CircuitBreaker.HALF_OPEN

        cb.record_success()
        assert cb.state == CircuitBreaker.CLOSED

    @patch('utils.circuit_breaker.time.time', side_effect=_get_mock_time)
    def test_half_open_failure_reopens(self, mock_time):
        cb = CircuitBreaker("test", failure_threshold=2, recovery_timeout=60)
        cb.record_failure()
        cb.record_failure()
        _advance_time(61)
        assert cb.state == CircuitBreaker.HALF_OPEN

        cb.record_failure()
        assert cb.state == CircuitBreaker.OPEN

    def test_reset(self):
        cb = CircuitBreaker("test", failure_threshold=2, recovery_timeout=60)
        cb.record_failure()
        cb.record_failure()
        assert cb.state == CircuitBreaker.OPEN

        cb.reset()
        assert cb.state == CircuitBreaker.CLOSED
        cb.check()  # Should not raise


class TestCircuitBreakerCheck:
    """Test the check method behavior."""

    @patch('utils.circuit_breaker.time.time', side_effect=_get_mock_time)
    def test_check_allows_half_open_probe(self, mock_time):
        cb = CircuitBreaker("test", failure_threshold=2, recovery_timeout=60)
        cb.record_failure()
        cb.record_failure()
        _advance_time(61)
        # Should not raise - allows one probe in half_open
        cb.check()

    @patch('utils.circuit_breaker.time.time', side_effect=_get_mock_time)
    def test_only_one_half_open_probe_runs_at_a_time(self, mock_time):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        cb.record_failure()
        _advance_time(61)

        cb.check()
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()

        assert exc_info.value.seconds_until_retry == 60

    @patch('utils.circuit_breaker.time.time', side_effect=_get_mock_time)
    def test_abandoned_half_open_probe_lease_expires(self, mock_time):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        cb.record_failure()
        _advance_time(61)
        cb.check()

        _advance_time(60)

        cb.check()

    @patch('utils.circuit_breaker.time.time', side_effect=_get_mock_time)
    def test_stale_probe_cannot_release_replacement_lease(self, mock_time):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        cb.record_failure()
        _advance_time(61)
        stale_token = cb.check()
        _advance_time(60)
        current_token = cb.check()

        cb.release_probe(stale_token)

        with pytest.raises(CircuitBreakerOpen):
            cb.check()
        cb.release_probe(current_token)
        cb.check()

    @patch('utils.circuit_breaker.time.time', side_effect=_get_mock_time)
    def test_stale_probe_result_cannot_change_replacement_state(self, mock_time):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        cb.record_failure()
        _advance_time(61)
        stale_token = cb.check()
        _advance_time(60)
        current_token = cb.check()

        cb.record_success(token=stale_token)
        with pytest.raises(CircuitBreakerOpen):
            cb.check()
        cb.record_failure(Exception("probe failed"), token=current_token)
        assert cb.state == CircuitBreaker.OPEN

    def test_exception_includes_name(self):
        cb = CircuitBreaker("my-service", failure_threshold=1, recovery_timeout=30)
        cb.record_failure()
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()
        assert exc_info.value.name == "my-service"


class TestCircuitBreakerCause:
    """The triggering failure's text should ride along on the open exception."""

    def test_cause_included_in_open_exception(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        cb.record_failure(Exception("Error code: 401 - claude_cli_not_authenticated"))
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()
        assert "claude_cli_not_authenticated" in str(exc_info.value)
        assert exc_info.value.cause == "Error code: 401 - claude_cli_not_authenticated"

    def test_no_cause_when_failure_recorded_without_error(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        cb.record_failure()
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()
        assert exc_info.value.cause is None
        assert "opened by" not in str(exc_info.value)

    def test_cause_truncated_to_200_chars(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        cb.record_failure(Exception("x" * 300))
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()
        assert len(exc_info.value.cause) == 203  # 200 chars + '...'
        assert exc_info.value.cause == "x" * 200 + "..."

    def test_cause_cleared_on_record_success(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        cb.record_failure(Exception("original failure"))
        cb.record_success()
        cb.record_failure()
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()
        assert exc_info.value.cause is None
        assert "original failure" not in str(exc_info.value)

    def test_cause_cleared_on_reset(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        cb.record_failure(Exception("original failure"))
        cb.reset()
        cb.record_failure()
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()
        assert exc_info.value.cause is None
        assert "original failure" not in str(exc_info.value)

    @patch('utils.circuit_breaker.time.time', side_effect=_get_mock_time)
    def test_cause_updated_on_half_open_probe_failure(self, mock_time):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        cb.record_failure(Exception("first failure"))
        _advance_time(61)
        assert cb.state == CircuitBreaker.HALF_OPEN
        cb.record_failure(Exception("probe failure"))
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()
        assert exc_info.value.cause == "probe failure"


class TestCircuitBreakerCauseClassifier:
    """cause_classifier runs on the full, untruncated trigger error, so its
    verdict (CircuitBreakerOpen.auth_cause) does not depend on the truncated
    `cause` text embedded in the exception message."""

    def test_classifier_runs_on_full_untruncated_error(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60,
                             cause_classifier=lambda e: 'marker' in str(e))
        long_text = ("x" * 250) + "marker"
        cb.record_failure(Exception(long_text))
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()
        # The truncated message drops the marker...
        assert "marker" not in str(exc_info.value)
        # ...but the classifier still saw it and stamped the verdict.
        assert exc_info.value.auth_cause is True

    def test_classifier_false_verdict_carried(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60,
                             cause_classifier=lambda e: 'marker' in str(e))
        cb.record_failure(Exception("unrelated failure"))
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()
        assert exc_info.value.auth_cause is False

    def test_no_classifier_defaults_to_false(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        cb.record_failure(Exception("Error code: 401 - claude_cli_not_authenticated"))
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()
        assert exc_info.value.auth_cause is False

    def test_auth_cause_cleared_on_record_success(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60,
                             cause_classifier=lambda e: 'marker' in str(e))
        cb.record_failure(Exception("marker present"))
        cb.record_success()
        cb.record_failure(Exception("unrelated failure"))
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()
        assert exc_info.value.auth_cause is False

    def test_auth_cause_cleared_on_reset(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60,
                             cause_classifier=lambda e: 'marker' in str(e))
        cb.record_failure(Exception("marker present"))
        cb.reset()
        cb.record_failure(Exception("unrelated failure"))
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()
        assert exc_info.value.auth_cause is False

    def test_raising_classifier_still_opens_breaker_with_auth_cause_false(self):
        def _boom(e):
            raise ValueError("classifier blew up")

        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60,
                             cause_classifier=_boom)
        cb.record_failure(Exception("some failure"))
        with pytest.raises(CircuitBreakerOpen) as exc_info:
            cb.check()
        assert exc_info.value.auth_cause is False


class TestForcedProbe:
    def test_force_probes_through_an_open_circuit_and_closes_on_success(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        cb.record_failure()
        with pytest.raises(CircuitBreakerOpen):
            cb.check()
        token = cb.check(force=True)
        assert token is not None
        cb.record_success(token=token)
        assert cb.state == CircuitBreaker.CLOSED
        assert cb.check() is None

    def test_a_failed_forced_probe_reopens_the_circuit(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        cb.record_failure()
        cb.record_failure(token=cb.check(force=True))
        assert cb.state == CircuitBreaker.OPEN
        with pytest.raises(CircuitBreakerOpen):
            cb.check()

    def _half_open_with_live_probe(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        with patch("utils.circuit_breaker.time.time", side_effect=_get_mock_time):
            cb.record_failure()
            _advance_time(61)
            auto = cb.check()
            forced = cb.check(force=True)
        return cb, auto, forced

    def test_force_shares_a_live_probe_token(self):
        cb, auto, forced = self._half_open_with_live_probe()
        assert auto is not None and forced == auto

    def test_automatic_success_closes_and_forced_result_is_then_ignored(self):
        cb, auto, forced = self._half_open_with_live_probe()
        cb.record_success(token=auto)
        assert cb.state == CircuitBreaker.CLOSED
        cb.record_failure(token=forced)
        assert cb.state == CircuitBreaker.CLOSED

    def test_automatic_failure_reopens_and_forced_result_is_then_ignored(self):
        cb, auto, forced = self._half_open_with_live_probe()
        cb.record_failure(token=auto)
        assert cb.state == CircuitBreaker.OPEN
        cb.record_success(token=forced)
        assert cb.state == CircuitBreaker.OPEN

    def test_forced_success_first_closes_and_automatic_failure_is_ignored(self):
        cb, auto, forced = self._half_open_with_live_probe()
        cb.record_success(token=forced)
        cb.record_failure(token=auto)
        assert cb.state == CircuitBreaker.CLOSED

    def test_force_on_a_closed_circuit_is_a_no_op(self):
        cb = CircuitBreaker("test", failure_threshold=1, recovery_timeout=60)
        assert cb.check(force=True) is None
        assert cb.state == CircuitBreaker.CLOSED


def test_auth_cause_survives_failed_half_open_probe():
    cb = CircuitBreaker("probe-auth", failure_threshold=1, recovery_timeout=0,
                        cause_classifier=lambda e: '401' in str(e))
    auth_error = Exception("Error code: 401 - User not found.")
    cb.record_failure(auth_error)
    token = cb.check()
    cb.record_failure(auth_error, token=token)
    cb.recovery_timeout = 60
    with pytest.raises(CircuitBreakerOpen) as exc_info:
        cb.check()
    assert exc_info.value.auth_cause is True
