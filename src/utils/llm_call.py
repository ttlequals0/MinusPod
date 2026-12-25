"""Shared LLM-call helper with retry, rate-limit, and auth-error handling."""
import logging
import random
import threading
import time
import uuid
from contextlib import contextmanager
from typing import Union

import failover
from database.error_text import redact_error
import llm_route
import run_context
from config import (
    PROVIDER_ANTHROPIC,
    anthropic_model_requires_adaptive_thinking,
    resolve_reasoning_fallback_level,
    resolve_stage_reasoning,
)
from llm_capabilities import (
    auto_reasoning_fallback_level, low_effort_differs_from_none,
    requires_adaptive_thinking, supports_json_schema,
)
from llm_capabilities import systemone_supported_phases
from llm_audio import AudioClip, content_chars_and_audio_tokens, provider_encodes_audio, strip_audio, user_content
from llm_client import (
    is_retryable_error,
    is_connectivity_error,
    is_rate_limit_error,
    classify_structural_rate_limit,
    classify_daily_quota_exhaustion,
    is_auth_error,
    is_limit_exceeded_error,
    is_failover_trigger_error,
    get_llm_timeout,
    get_llm_max_retries,
    llm_retries_disabled,
    extract_retry_after,
    get_effective_provider,
    StructuralRateLimitError,
    ProviderAccountChangedError,
    ProviderRateLimitedError,
    supports_json_schema_for_calls,
)
from llm_route import (
    Route, apply_failover, account_identity, client_for_route, SLOT_FAILOVER, PHASES,
)
from rate_limit_hold import (
    MAX_RESET_SECONDS, MIN_HOLD_RESET_SECONDS,
    RATE_LIMIT_STREAK_MIN_SPAN_SECONDS, RATE_LIMIT_STREAK_THRESHOLD, clear_rate_limit_streak,
    count_unspecified_rate_limit, enforce_provider_rate_limit, claim_streak_hold,
    streak_age_seconds, is_rate_limit_hold_enabled, reserve_provider_request,
)
from context_limits import CHARS_PER_TOKEN, ContextOverflowError
from utils.shutdown import shutdown_event
from utils.time import parse_iso_utc, utc_now, utc_now_iso
# webhook_service, database and cancel are lazy-imported at call sites: database pulls in Flask
# (via AuthLockoutMixin) and cancel pulls in database, which the offline benchmark in
# benchmarks/llm/ must avoid when importing ad_detector -> utils.llm_call.
from utils.llm_response import json_object_is_blank
from utils.retry import calculate_backoff
from utils.circuit_breaker import CircuitBreakerOpen

logger = logging.getLogger(__name__)

# Longest in-process wait: a reset past MIN_HOLD_RESET_SECONDS becomes a
# queue-level hold instead, so sleeping longer than that here skips the review
# that hold exists to trigger.
FALLBACK_RETRY_AFTER_CAP_SECONDS = float(MIN_HOLD_RESET_SECONDS)
# Slice that wait so a container stop is not sat out.
RETRY_SLEEP_SLICE_SECONDS = 5.0
# Headroom past the breaker's reported cooldown so jitter never lands a
# retry back inside the cooldown window.
BREAKER_RETRY_MARGIN_SECONDS = 1.0
# Longest a per-window retry will wait out a breaker cooldown; past this the
# outage is treated as ongoing and the window is given up on as before.
BREAKER_WAIT_CAP_SECONDS = 90.0


def json_schema_format(name: str, schema: dict, description: str | None = None) -> dict:
    """response_format payload for schema-enforced structured output (#694)."""
    payload = {"name": name, "schema": schema}
    if description:
        payload["description"] = description
    return {"type": "json_schema", "json_schema": payload}


def schema_format_for(model, name: str, schema: dict,
                      description: str | None = None,
                      allow_provider_schema: bool = False,
                      provider: str | None = None) -> dict:
    """Use a model-probed schema or an explicitly allowed provider schema."""
    if supports_json_schema_for_calls(model, provider) or (
            allow_provider_schema
            and supports_json_schema(provider or get_effective_provider())):
        return json_schema_format(name, schema, description)
    return {"type": "json_object"}


class EmptyCompletionError(Exception):
    """The provider returned a completion with no content.

    Distinct from a valid empty ad list (``[]``): an empty body means no answer was produced
    (truncation, refusal, flaky endpoint). Retryable, and if it persists it surfaces as a failed
    window, not "no ads" (#358). Carries the raw response so the ledger can record billed tokens.
    """

    def __init__(self, *args, response=None):
        super().__init__(*args)
        self.response = response


class ReasoningExhaustedError(EmptyCompletionError):
    """The response budget was exhausted by reasoning before an answer."""


class AnswerCutOffError(ReasoningExhaustedError):
    """An answer cut off at the budget after reasoning took most of it. Unlike
    an empty answer, the partial one in .response is still usable."""


class OutputTruncatedError(Exception):
    """The output budget ran out with no reasoning to blame: the answer itself
    was cut off. Terminal, not retryable, since the same budget and prompt
    truncate again."""

    def __init__(self, *args, response=None):
        super().__init__(*args)
        self.response = response


def _completion_is_empty(response) -> bool:
    """True when the model returned no usable content (empty or whitespace)."""
    content = getattr(response, 'content', None)
    return not (content or "").strip()


def _reasoning_present(response) -> bool:
    """True when the provider reported reasoning on this response."""
    if (getattr(response, 'reasoning_exhausted', False)
            or getattr(response, 'reasoning_present', False)):
        return True
    usage = getattr(response, 'usage', None)
    return bool(isinstance(usage, dict) and usage.get('reasoning_tokens'))


def _output_budget_spent(response, max_tokens) -> bool:
    """True when the provider cut the output off at the configured budget."""
    if getattr(response, 'finish_reason', None) in ('max_tokens', 'length'):
        return True
    usage = getattr(response, 'usage', None)
    output_tokens = usage.get('output_tokens') if isinstance(usage, dict) else None
    return (isinstance(max_tokens, int) and isinstance(output_tokens, (int, float))
            and output_tokens >= max_tokens)


def _mostly_reasoning(response) -> bool:
    """True when reported usage shows reasoning took most of the output."""
    usage = getattr(response, 'usage', None)
    if not isinstance(usage, dict):
        return False
    reasoning, output = usage.get('reasoning_tokens'), usage.get('output_tokens')
    return (isinstance(reasoning, (int, float)) and isinstance(output, (int, float))
            and reasoning * 2 > output)


def _call_once(llm_client, llm_kwargs, model, *, blank_json_is_failure=False,
               cut_off_answer_is_failure=False):
    """One LLM call. Raise EmptyCompletionError (or a subclass) when it comes
    back without an answer, and for a budget-spent answer the caller opted
    to reject: blank JSON, or one cut off after mostly reasoning."""
    response = llm_client.messages_create(**llm_kwargs)
    budget_spent = _output_budget_spent(response, llm_kwargs.get('max_tokens'))
    if _completion_is_empty(response):
        if _reasoning_present(response) and (
                getattr(response, 'reasoning_exhausted', False) or budget_spent):
            raise ReasoningExhaustedError(
                f"empty completion from {model} after reasoning exhausted the output budget",
                response=response,
            )
        if budget_spent:
            raise OutputTruncatedError(
                f"empty completion from {model} cut off at its output budget",
                response=response,
            )
        raise EmptyCompletionError(
            f"empty completion from {model} (no content returned)", response=response)
    # A cut-off completion that names no answer ("{}") is a lost window: the
    # extractor would otherwise read the blank object as "no ads". Only window
    # calls opt in; a blank repair/chapters answer is not a coverage gap.
    if (blank_json_is_failure and budget_spent
            and json_object_is_blank(getattr(response, 'content', None))):
        if _reasoning_present(response):
            raise ReasoningExhaustedError(
                f"{model} spent its output budget on reasoning without producing an answer",
                response=response,
            )
        raise OutputTruncatedError(
            f"{model} spent its output budget without producing an answer",
            response=response,
        )
    # A line-per-item answer cut off after reasoning took most of the budget is
    # missing its tail. Callers that would read it as complete opt in; window
    # calls keep a partial JSON answer instead.
    if cut_off_answer_is_failure and budget_spent and _mostly_reasoning(response):
        raise AnswerCutOffError(
            f"{model} spent most of its output budget on reasoning and its answer was cut off",
            response=response,
        )
    return response


def _resolve_podcast_id(slug: str | None) -> int | None:
    """Podcast row id for a slug, or None (chapters calls may have no slug)."""
    if not slug:
        return None
    try:
        from database import Database
        podcast = Database().get_podcast_row(slug)
    except Exception:
        logger.warning(f"Could not resolve podcast_id for slug '{slug}'")
        return None
    return podcast['id'] if podcast else None


def _invoking_pass_from_name(pass_name: str | None) -> int | None:
    """1 or 2 from a '..._pass_1' / '..._pass_2' pass_name, else None."""
    if pass_name and pass_name.endswith('_1'):
        return 1
    if pass_name and pass_name.endswith('_2'):
        return 2
    return None


def _reserved_tokens(llm_kwargs) -> int:
    """Tokens to reserve for one dispatch: a prompt estimate plus the whole
    output budget, so a TPM cap sees a large call before it is billed."""
    chars = len(llm_kwargs.get('system') or '')
    audio_tokens = 0
    for message in llm_kwargs.get('messages') or []:
        message_chars, message_audio = content_chars_and_audio_tokens(message.get('content'))
        chars += message_chars
        audio_tokens += message_audio
    return chars // CHARS_PER_TOKEN + audio_tokens + int(llm_kwargs.get('max_tokens') or 0)


def _ledger_call_once(llm_client, llm_kwargs, model, *, phase_key, invoking_pass,
                      provider_key, credential_slot, slug, episode_id, call_label,
                      blank_json_is_failure=False, cut_off_answer_is_failure=False,
                      original_slot=None, route_phase=None, max_retries=None):
    """One ledger-tracked adapter dispatch.

    Creates the attempt row before the network call and finalizes it after, so every dispatch
    (including each retry) is its own billable ledger row; this is the single writer of token
    counters. A manual cap refuses the reservation and raises instead of dispatching.
    """
    from cancel import ProcessingCancelled
    from database import Database
    db = Database()
    if getattr(llm_client, 'uses_per_request_dispatch', False) is True:
        return _call_with_request_dispatch(
            llm_client, llm_kwargs, model, phase_key=phase_key,
            invoking_pass=invoking_pass, provider_key=provider_key,
            credential_slot=credential_slot, slug=slug,
            episode_id=episode_id, call_label=call_label,
            original_slot=original_slot, route_phase=route_phase, db=db,
            timeout=llm_kwargs.get('timeout'), max_retries=max_retries)
    ctx = run_context.current()
    attempt_id, hold_until = reserve_provider_request(
        db, provider_key, credential_slot, wait=_sleep_before_retry,
        attempt=dict(
            run_id=ctx.run_id if ctx else None,
            podcast_id=_resolve_podcast_id(slug),
            episode_id=episode_id,
            phase_key=phase_key,
            invoking_pass=invoking_pass,
            configured_model=model,
            window_label=call_label,
            reserved_tokens=_reserved_tokens(llm_kwargs),
            **run_context.current_cleanup_review(),
        ),
    )
    if attempt_id is None:
        raise _reservation_refused(provider_key, credential_slot, hold_until,
                                   slug, episode_id, call_label, phase_key)

    if ctx is not None and credential_slot == 'failover':
        ctx.note_llm_failover(phase_key, invoking_pass, original_slot)
    run_context.begin_dispatch(attempt_id)
    started = time.monotonic()
    try:
        response = _call_once(llm_client, llm_kwargs, model,
                              blank_json_is_failure=blank_json_is_failure,
                              cut_off_answer_is_failure=cut_off_answer_is_failure)
    except ProcessingCancelled:
        db.finalize_llm_attempt(
            attempt_id, state='cancelled',
            dispatch_latency_ms=round((time.monotonic() - started) * 1000),
            call_latency_ms=round((time.monotonic() - started) * 1000))
        raise
    except Exception as e:
        # Preserve usage on provider errors.
        _finalize_attempt(db, attempt_id, 'failure', getattr(e, 'response', None), ctx,
                          dispatch_latency_ms=round((time.monotonic() - started) * 1000),
                          call_latency_ms=round((time.monotonic() - started) * 1000),
                          error_class=type(e).__name__)
        raise
    finally:
        run_context.end_dispatch()

    latency_ms = round((time.monotonic() - started) * 1000)
    _finalize_attempt(db, attempt_id, 'success', response, ctx,
                      dispatch_latency_ms=latency_ms, call_latency_ms=latency_ms)
    return response


def _call_with_request_dispatch(llm_client, llm_kwargs, model, *, phase_key,
                                invoking_pass, provider_key, credential_slot,
                                slug, episode_id, call_label, original_slot,
                                route_phase, db, timeout, max_retries):
    """Run a provider adapter whose transport reserves each HTTP request."""
    ctx = run_context.current()
    metadata = {
        'logical_call_id': str(uuid.uuid4()),
        'logical_call_started_at': utc_now_iso(),
        'run_id': ctx.run_id if ctx else None,
        'podcast_id': _resolve_podcast_id(slug), 'episode_id': episode_id,
        'phase_key': phase_key, 'invoking_pass': invoking_pass,
        'provider_key': provider_key, 'credential_slot': credential_slot,
        'configured_model': model, 'slug': slug, 'call_label': call_label,
        'original_slot': original_slot,
        'timeout': timeout, 'route_phase': route_phase,
        'max_retries': max_retries,
        'database': db,
        'reserve_request': reserve_provider_request,
        'reservation_refused': _reservation_refused,
        'cancel_check': ctx.llm_cancel_check if ctx else lambda: None,
        'cancel_exceptions': ctx.llm_cancel_exceptions if ctx else (),
        'retryable': is_retryable_error,
        'retry_delay': lambda error, attempt: _fallback_delay(
            error, calculate_backoff(attempt), attempt == 0,
            retry_after_cap=run_context.current_llm_dispatch_context().get('retry_after_cap')),
        'sleep_retry': _sleep_before_retry,
        'terminal_error': _terminal_error,
    }
    metadata['deadline_at'] = None
    phase = route_phase or (phase_key if phase_key in PHASES else None)
    metadata['route_phase'] = phase
    metadata['frozen_route'] = run_context.route_for_phase(phase) if phase else None
    metadata['account_check'] = _assert_systemone_account if credential_slot != SLOT_FAILOVER else None
    run_context.begin_llm_dispatch_context(metadata)
    metadata = run_context.current_llm_dispatch_context()
    started = time.monotonic()
    error = None
    outcome = 'completed'
    try:
        return _call_once(llm_client, llm_kwargs, model)
    except Exception as exc:
        error = exc
        outcome = 'failed'
        raise
    finally:
        latency_ms = round((time.monotonic() - started) * 1000)
        attempt_id = run_context.first_llm_dispatch_attempt()
        if attempt_id:
            db.set_llm_call_latency(attempt_id, latency_ms)
        cause = getattr(error, '__cause__', None)
        reason = (getattr(error, 'reason', None) or getattr(error, 'rule', None)
                  or getattr(cause, 'reason', None) or getattr(cause, 'rule', None))
        stage = getattr(error, 'stage', None) or getattr(cause, 'stage', None)
        diagnostics = dict(metadata.get('diagnostics') or {})
        if error is not None:
            error_details = {}
            rule = getattr(error, 'rule', None) or getattr(cause, 'rule', None)
            if rule is not None:
                error_details['validation_rule'] = rule
            numeric_details = (getattr(error, 'numeric_details', None)
                               or getattr(cause, 'numeric_details', None))
            if numeric_details:
                error_details['numeric_details'] = numeric_details
            if error_details:
                diagnostics['error_details'] = error_details
        try:
            db.record_systemone_call_diagnostics(
                logical_call_id=metadata['logical_call_id'],
                run_id=metadata['run_id'], podcast_id=metadata['podcast_id'],
                episode_id=episode_id, provider_key=provider_key,
                credential_slot=credential_slot, configured_model=model,
                phase_key=phase_key, window_label=call_label,
                created_at=metadata['logical_call_started_at'],
                logical_latency_ms=latency_ms, outcome=outcome,
                reason=reason,
                stage=stage,
                diagnostics=diagnostics,
            )
        except Exception:
            logger.exception('Could not persist System One logical-call diagnostics')
        run_context.end_llm_dispatch_context()


def _assert_systemone_account(metadata):
    """Stop a subrequest if its frozen route now belongs to another account."""
    route = metadata.get('frozen_route')
    if not route:
        return
    mismatch = llm_route.route_account_mismatch(route)
    if mismatch is None:
        return
    frozen, current = mismatch
    raise ProviderAccountChangedError(
        'Provider account changed during the logical call; request was not sent',
        credential_slot=metadata.get('credential_slot', 'primary'),
        phase=metadata.get('route_phase'), expected_account_id=frozen,
        current_account_id=current)


def _reservation_refused(provider_key, credential_slot, hold_until, slug,
                         episode_id, call_label, phase_key):
    """The typed error for a request a manual cap refused to reserve."""
    reset_at = parse_iso_utc(hold_until) if hold_until else None
    retry_after = max(0.0, (reset_at - utc_now()).total_seconds()) if reset_at else 0.0
    logger.warning(
        f"[{slug}:{episode_id}] {call_label} refused by the {provider_key} "
        f"manual rate limit; holding queue {retry_after:.0f}s"
    )
    return ProviderRateLimitedError(
        f"manual rate limit for {provider_key} resets in {retry_after:.0f}s",
        retry_after_seconds=retry_after, provider_key=provider_key,
        credential_slot=credential_slot, manual=True, phase=phase_key)


def _finalize_attempt(db, attempt_id, state, response, ctx, *,
                      dispatch_latency_ms=None, call_latency_ms=None, error_class=None) -> None:
    """Finalize one ledger attempt with the response's usage (if any) and
    add the resulting cost to the run accumulator."""
    cost = db.finalize_llm_attempt_from_response(
        attempt_id, state, response,
        dispatch_latency_ms=dispatch_latency_ms,
        call_latency_ms=call_latency_ms, error_class=error_class)
    if ctx is None:
        return
    usage = getattr(response, 'usage', None)
    if not isinstance(usage, dict):
        usage = {}
    ctx.tokens.add(usage.get('input_tokens') or 0, usage.get('output_tokens') or 0, cost)


def _apply_reasoning_fallback(
    llm_kwargs, *, slug, episode_id, call_label, model=None, provider=None,
    fallback_level='auto',
) -> bool:
    """Lower reasoning one step before a retry (see reasoningFallbackLevel); False when nothing is left."""
    current = llm_kwargs.get('reasoning_effort')
    if requires_adaptive_thinking(provider, model):
        level = None if current in ('low', 'none') else 'low'
    elif current in ('', 'none'):
        level = None
    else:
        first = (auto_reasoning_fallback_level(provider)
                 if fallback_level == 'auto' else fallback_level)
        skip_low = (first == 'none' or current in ('low', 'minimal')
                    or not low_effort_differs_from_none(provider, model))
        level = 'none' if skip_low else 'low'
    if level is None:
        return False
    llm_kwargs['reasoning_effort'] = level
    logger.warning(
        f"[{slug}:{episode_id}] {call_label} reasoning exhausted the output budget; "
        f"retrying with reasoning effort {level}"
    )
    return True


def _is_manual_cap_error(error) -> bool:
    """True for a refusal by a MinusPod-configured cap (not a provider 429)."""
    return isinstance(error, ProviderRateLimitedError) and getattr(error, 'manual', False)


def _is_retryable(error) -> bool:
    # A truncated answer is terminal: the same budget truncates again.
    if isinstance(error, OutputTruncatedError):
        return False
    # So is a prompt over the context window: it overflows again.
    if isinstance(error, ContextOverflowError):
        return False
    if isinstance(error, CircuitBreakerOpen):
        # A rejected key cannot recover by waiting out the cooldown.
        return not is_auth_error(error)
    return isinstance(error, EmptyCompletionError) or is_retryable_error(error)


# Loss classes recorded when a window is given up on: a 5xx and a 429 both
# leave the window unexamined, and the run stats used to report them alike.
LOSS_RATE_LIMIT = 'rate_limit'
LOSS_SERVER_ERROR = 'server_error'
LOSS_CONNECTIVITY = 'connectivity'
LOSS_REASONING_EXHAUSTED = 'reasoning_exhausted'
LOSS_OUTPUT_TRUNCATED = 'output_truncated'
LOSS_EMPTY_COMPLETION = 'empty_completion'
LOSS_CONTEXT_OVERFLOW = 'context_overflow'
LOSS_OTHER = 'other'


def window_loss_class(error) -> str:
    """Name the status class a window was lost to."""
    if error is None:
        return LOSS_OTHER
    if isinstance(error, ReasoningExhaustedError):
        return LOSS_REASONING_EXHAUSTED
    if isinstance(error, OutputTruncatedError):
        return LOSS_OUTPUT_TRUNCATED
    if isinstance(error, EmptyCompletionError):
        return LOSS_EMPTY_COMPLETION
    if isinstance(error, ContextOverflowError):
        return LOSS_CONTEXT_OVERFLOW
    if isinstance(error, (StructuralRateLimitError, ProviderRateLimitedError)):
        return LOSS_RATE_LIMIT
    if is_rate_limit_error(error):
        return LOSS_RATE_LIMIT
    status = getattr(error, 'status_code', None)
    if isinstance(status, int) and 500 <= status < 600:
        return LOSS_SERVER_ERROR
    if is_connectivity_error(error):
        return LOSS_CONNECTIVITY
    return LOSS_OTHER


def _lost_window(error, is_window, slug, episode_id, call_label):
    """Log a lost detection/review window and hand the error back. Other call
    sites (chapters, repairs) degrade on their own and are not coverage gaps."""
    if is_window:
        _log_window_loss(error, slug=slug, episode_id=episode_id,
                         call_label=call_label)
    return error


def _log_window_loss(error, *, slug, episode_id, call_label):
    """Log one window lost after every retry, named by status class."""
    status = getattr(error, 'status_code', None)
    detail = f" status={status}" if status else ""
    # The error text is on the preceding per-attempt line; this names the class.
    logger.warning(
        f"[{slug}:{episode_id}] {call_label} lost after all retries "
        f"({window_loss_class(error)}{detail})"
    )


_stop_signal = threading.local()


@contextmanager
def window_stop_signal(event):
    """Let the pass that owns this thread's window end its retry waits by setting `event`."""
    previous = getattr(_stop_signal, 'event', None)
    _stop_signal.event = event
    try:
        yield
    finally:
        _stop_signal.event = previous


def _retry_should_stop() -> bool:
    event = getattr(_stop_signal, 'event', None)
    return _shutdown_requested() or (event is not None and event.is_set())


def _shutdown_requested() -> bool:
    """True once the process has been asked to shut down."""
    return shutdown_event.is_set()


def _sleep_before_retry(delay: float, *, before_wait=None,
                        deadline_at: float | None = None) -> bool:
    """Wait in slices, ending on cancellation, deadline, or shutdown."""
    before_wait = before_wait or run_context.raise_if_cancelled
    remaining = delay
    while remaining > 0:
        before_wait()
        if _retry_should_stop():
            return False
        if deadline_at is not None:
            remaining_deadline = deadline_at - time.monotonic()
            if remaining_deadline <= 0:
                return False
        else:
            remaining_deadline = remaining
        slice_seconds = min(RETRY_SLEEP_SLICE_SECONDS, remaining, remaining_deadline)
        time.sleep(slice_seconds)
        remaining -= slice_seconds
    before_wait()
    return not _retry_should_stop() and (
        deadline_at is None or time.monotonic() < deadline_at)


def _fallback_delay(error, base_delay: float, honor_retry_after: bool, *, retry_after_cap=None) -> float:
    """Per-window retry wait: a rate limit's own reset beats the fixed backoff.

    Only the first retry honors the reset, capped, so a long hint cannot park a worker twice.
    """
    if honor_retry_after and is_rate_limit_error(error):
        retry_after = extract_retry_after(
            error, max_seconds=(FALLBACK_RETRY_AFTER_CAP_SECONDS
                                if retry_after_cap is None else retry_after_cap))
        if retry_after is not None:
            delay = retry_after + random.uniform(0.0, 2.0)
            return delay if retry_after_cap is None else min(delay, retry_after_cap)
    return base_delay


def _wait_past_breaker_cooldown(remaining_seconds: float) -> bool:
    """Sleep past a breaker cooldown plus margin; False without sleeping when
    that wait exceeds BREAKER_WAIT_CAP_SECONDS."""
    wait = remaining_seconds + BREAKER_RETRY_MARGIN_SECONDS
    if wait > BREAKER_WAIT_CAP_SECONDS:
        logger.warning(
            f"Breaker cooldown wait {wait:.1f}s exceeds the "
            f"{BREAKER_WAIT_CAP_SECONDS:.0f}s cap; giving up"
        )
        return False
    return _sleep_before_retry(wait)


def _breaker_retry_delay(llm_client, error, base_delay: float) -> float:
    """Wait past the active breaker cooldown without shortening backoff."""
    remaining = (error.seconds_until_retry
                 if isinstance(error, CircuitBreakerOpen) else None)
    if remaining is None:
        retry_after = getattr(llm_client, 'circuit_retry_after', None)
        remaining = retry_after() if callable(retry_after) else None
    if remaining is None:
        return base_delay
    return (max(base_delay, float(remaining) + BREAKER_RETRY_MARGIN_SECONDS)
            + random.uniform(0.0, 0.25))


def _fire_limit_exceeded_webhook(error, model, provider=None):
    try:
        from webhook_service import fire_limit_exceeded_event
        fire_limit_exceeded_event(
            provider or get_effective_provider(), model, str(error),
            getattr(error, 'status_code', None),
        )
    except Exception:
        logger.exception("Failed to fire limit-exceeded webhook")


def _fire_auth_failure_webhook(error, model, provider=None):
    try:
        from webhook_service import fire_auth_failure_event
        fire_auth_failure_event(
            provider or get_effective_provider(), model, str(error),
            getattr(error, 'status_code', None),
        )
    except Exception:
        logger.exception("Failed to fire auth-failure webhook")


def _on_database(action, failure_note):
    """Run action(Database()); log failure_note and return None when it raises."""
    try:
        from database import Database
        return action(Database())
    except Exception:
        logger.exception(failure_note)
        return None


def _streak_hold_error(provider, credential_slot, phase, slug, episode_id, call_label):
    """Count a 429 with no usable reset; the hold error once the account's streak is long enough."""
    def count_and_claim(database):
        streak = count_unspecified_rate_limit(database, provider, credential_slot)
        if (streak < RATE_LIMIT_STREAK_THRESHOLD
                or streak_age_seconds(database, provider, credential_slot)
                < RATE_LIMIT_STREAK_MIN_SPAN_SECONDS):
            return None
        return (streak, *claim_streak_hold(database, provider, credential_slot))

    claimed = _on_database(count_and_claim, "Could not record the consecutive 429 count")
    if claimed is None:
        return None
    streak, cooldown, started = claimed
    if started:
        logger.warning(
            f"[{slug}:{episode_id}] {call_label} {streak} consecutive rate limits with no reset time: "
            f"holding queue {cooldown}s"
        )
    return ProviderRateLimitedError(
        f"{streak} consecutive rate limits with no reset time from {provider}",
        retry_after_seconds=float(cooldown), provider_key=provider,
        credential_slot=credential_slot, phase=phase, streak=True)


def _end_rate_limit_streak(provider, credential_slot):
    _on_database(lambda database: clear_rate_limit_streak(database, provider, credential_slot),
                 "Could not clear the consecutive 429 count")


def _terminal_error(error, *, model, slug, episode_id, call_label, provider=None,
                    credential_slot='primary', phase=None, isolated=False):
    """Return a terminal or normalized provider error, else None.

    ``provider`` is the call's resolved route provider (default: the global effective provider).
    ``credential_slot`` ('primary'/'secondary') limits a held 429 to the account that hit it.
    ``phase`` lets a hold fall back to the run's route for that phase.
    """
    provider = provider or get_effective_provider()
    daily_quota = classify_daily_quota_exhaustion(error)
    if daily_quota is not None:
        limit = daily_quota.get('limit')
        actionable = (
            f"{provider} free-tier daily quota"
            + (f" (limit {limit})" if limit else "")
            + " exhausted; retry tomorrow, raise the tier, or switch provider."
        )
        logger.warning(
            f"[{slug}:{episode_id}] {call_label} daily quota exhausted: {actionable}"
        )
        return StructuralRateLimitError(actionable)

    structural = classify_structural_rate_limit(error)
    if structural is not None:
        limit = structural.get('limit')
        used = structural.get('used')
        requested = structural.get('requested')
        actionable = (
            f"{provider} rate limit: one detection window's token request "
            f"(~{requested}) exceeds the per-minute cap ({limit}). "
            f"Reduce the detection window size in Settings > LLM Tunables, "
            f"or change provider/tier."
        )
        logger.warning(
            f"[{slug}:{episode_id}] {call_label} structural rate limit: {actionable}"
        )
        try:
            from webhook_service import fire_structural_rate_limit_event
            fire_structural_rate_limit_event(
                provider, model, limit, used, requested, str(error),
            )
        except Exception:
            logger.exception("Failed to fire structural rate-limit webhook")
        return StructuralRateLimitError(actionable)

    if is_limit_exceeded_error(error):
        logger.warning(
            f"[{slug}:{episode_id}] {call_label} provider limit exceeded: {error}"
        )
        _fire_limit_exceeded_webhook(error, model, provider)
        return error

    if is_rate_limit_error(error) and is_rate_limit_hold_enabled():
        hold_after = extract_retry_after(error, max_seconds=MAX_RESET_SECONDS)
        if hold_after is not None and hold_after > MIN_HOLD_RESET_SECONDS:
            held = ProviderRateLimitedError(
                f"provider rate limit resets in {hold_after:.0f}s: {error}",
                retry_after_seconds=hold_after, provider_key=provider,
                credential_slot=credential_slot, phase=phase)
            logger.warning(
                f"[{slug}:{episode_id}] {call_label} rate limit: "
                f"holding queue {hold_after:.0f}s until provider reset"
            )
            return held
        if hold_after is None and not isolated:
            held = _streak_hold_error(provider, credential_slot, phase, slug, episode_id, call_label)
            if held is not None:
                return held

    if _is_retryable(error):
        return None

    logger.warning(f"[{slug}:{episode_id}] {call_label} failed: {error}")
    if is_auth_error(error):
        _fire_auth_failure_webhook(error, model, provider)
    return error


def _manual_rate_limit_error(provider_key, credential_slot, slug, episode_id,
                             phase=None):
    """ProviderRateLimitedError when the manual RPM/RPD cap is hit, else None.

    Side effect: records the provider+slot hold (via enforce_provider_rate_limit) for admission and the probe tick.
    """
    try:
        from database import Database
        reset_iso = enforce_provider_rate_limit(
            Database(), provider_key, credential_slot,
            slug=slug, episode_id=episode_id)
    except Exception:
        logger.exception("Manual rate-limit check failed; allowing the call")
        return None
    if reset_iso is None:
        return None
    reset_at = parse_iso_utc(reset_iso)
    retry_after = max(0.0, (reset_at - utc_now()).total_seconds()) if reset_at else 0.0
    logger.warning(
        f"[{slug}:{episode_id}] {provider_key} manual rate limit reached; "
        f"holding queue {retry_after:.0f}s until {reset_iso}"
    )
    return ProviderRateLimitedError(
        f"manual rate limit for {provider_key} resets in {retry_after:.0f}s",
        retry_after_seconds=retry_after, provider_key=provider_key,
        credential_slot=credential_slot, manual=True, phase=phase)


def _failover_route(phase: str, provider_key: str, credential_slot: str, model: str,
                    base_url=None):
    """Failover Route for the phase whose slot just failed, or None."""
    original = Route(phase=phase, provider_key=provider_key, model_id=model, base_url=base_url,
                     slot=credential_slot, credential_slot=credential_slot,
                     account_id=account_identity(provider_key, base_url))
    route = apply_failover(original)
    return route if route.credential_slot == SLOT_FAILOVER else None


def _failover_result_error(fo_error, original_error):
    """Keep the original error unless the standby rejected the request shape (400/422)
    or returned a run-control outcome (hold, cancel, account change)."""
    from cancel import ProcessingCancelled, ProcessingHardTimeout
    if fo_error is None or fo_error is original_error:
        return original_error
    if isinstance(fo_error, (ProviderRateLimitedError, ProviderAccountChangedError,
                             ProcessingCancelled, ProcessingHardTimeout)):
        wins = True
    else:
        wins = (getattr(fo_error, 'status_code', None) in (400, 422)
                and not is_limit_exceeded_error(fo_error))
    if wins:
        fo_error.__context__ = original_error
        return fo_error
    return original_error


def _dispatch_on_failover(run_ladder, llm_kwargs, last_error, *, target, phase, provider_key,
                         credential_slot, model, slug, episode_id, call_label,
                         stage_tunable_prefix=None, reasoning_retried=False):
    """Retry on standby and return its effective response or error."""
    try:
        failover.trigger(target, f"{call_label}: {type(last_error).__name__}: {redact_error(last_error, 200)}",
                         raise_on_error=True)
    except Exception as error:
        logger.warning(f"[{slug}:{episode_id}] {call_label} standby skipped: state not saved: {error}")
        return None, last_error
    route = _failover_route(phase, provider_key, credential_slot, model)
    if route is None:
        return None, last_error
    fo_kwargs = {**llm_kwargs, 'model': route.model_id,
                 'timeout': get_llm_timeout(route.provider_key, SLOT_FAILOVER),
                 'messages': strip_audio(llm_kwargs['messages'])}
    if stage_tunable_prefix:
        stage_reasoning = resolve_stage_reasoning(
            stage_tunable_prefix, provider=route.provider_key, model=route.model_id)
        if reasoning_retried:
            reasoning = llm_kwargs.get('reasoning_effort')
            if (route.provider_key == PROVIDER_ANTHROPIC
                    and not anthropic_model_requires_adaptive_thinking(route.model_id)
                    and reasoning not in (None, 'none')):
                reasoning = 'none'
        else:
            reasoning = stage_reasoning
        fo_kwargs['reasoning_effort'] = reasoning
    rf = llm_kwargs.get('response_format') or {}
    if (rf.get('type') == 'json_schema'
            and not supports_json_schema(route.provider_key)
            and not supports_json_schema_for_calls(route.model_id, route.provider_key)):
        fo_kwargs['response_format'] = {'type': 'json_object'}
    logger.warning(f"[{slug}:{episode_id}] {call_label} switching to failover provider "
                   f"{route.provider_key} model {route.model_id}")
    response, fo_error = run_ladder(
        client_for_route(route), route.model_id, fo_kwargs,
        get_llm_max_retries(route.provider_key, SLOT_FAILOVER),
        SLOT_FAILOVER, route.provider_key)
    if response is None:
        logger.warning(f"[{slug}:{episode_id}] {call_label} failover attempt on "
                       f"{route.provider_key} {route.model_id} also failed: {fo_error}")
        return None, _failover_result_error(fo_error, last_error)
    return response, None


def call_llm(
    *,
    llm_client,
    model: str,
    system_prompt: str,
    prompt: str,
    llm_timeout: float,
    max_retries: int,
    max_tokens: int,
    slug: str | None,
    episode_id: str | None,
    call_label: str,
    phase_key: str,
    temperature: float = 0.0,
    reasoning_effort: Union[int, str] | None = None,
    pass_name: str | None = None,
    response_format: dict | None = None,
    provider: str | None = None,
    credential_slot: str = 'primary',
    blank_json_is_failure: bool = False,
    cut_off_answer_is_failure: bool = False,
    is_window: bool = False,
    route_phase: str | None = None,
    stage_tunable_prefix: str | None = None,
    audio: list[AudioClip] | None = None,
) -> tuple[object | None, Exception | None]:
    """Return (response, last_error) after account-scoped retries and eligible standby dispatch.
    Pattern cleanup calls never trigger failover or touch the 429 streak.
    route_phase selects standby model; phase_key labels usage; is_window logs coverage loss.
    audio clips ride in the user message when the provider encodes audio. That call is a single attempt:
    no retries, no per-window rungs, no failover, so an audio failure never costs the primary provider.
    blank_json_is_failure rejects truncated empty JSON; cut_off_answer_is_failure rejects an answer
    cut off after mostly reasoning; provider/credential_slot scope the account."""
    provider_key = provider or get_effective_provider()
    effective_phase = route_phase or (phase_key if phase_key in PHASES else None)
    isolated = effective_phase == 'pattern_cleanup'
    supported_phases = systemone_supported_phases(provider_key, model)
    if supported_phases is not None and effective_phase is not None \
            and effective_phase not in supported_phases:
        raise ValueError(
            f"System One model '{model}' does not support the {effective_phase} phase")

    invoking_pass = _invoking_pass_from_name(pass_name)
    audio_attempt = bool(audio) and provider_encodes_audio(provider_key)
    if audio_attempt:
        max_retries = 0
    llm_kwargs = dict(
        model=model,
        max_tokens=max_tokens,
        temperature=temperature,
        system=system_prompt,
        messages=[{"role": "user", "content": user_content(prompt, audio, provider_key)}],
        timeout=llm_timeout,
        response_format=response_format,
        reasoning_effort=reasoning_effort,
        episode_id=episode_id,
        pass_name=pass_name,
    )
    # Shared across ladder runs (it also tells failover the retry is spent); exhaustion never triggers failover.
    reasoning_retried = False
    fallback_level = resolve_reasoning_fallback_level()

    original_slot = credential_slot

    def _run_ladder(client, model, llm_kwargs, max_retries, credential_slot, provider_key):
        """In-loop retry then two fixed per-window rungs, all on one route/slot."""
        nonlocal reasoning_retried
        per_request_dispatch = bool(
            getattr(client, 'uses_per_request_dispatch', False) is True)
        response = None
        last_error = None

        def dispatch():
            """One dispatch plus the step-down retries; a ReasoningExhaustedError out of here is terminal."""
            nonlocal reasoning_retried
            partial = None
            call = dict(
                phase_key=phase_key, invoking_pass=invoking_pass,
                provider_key=provider_key, credential_slot=credential_slot,
                slug=slug, episode_id=episode_id, call_label=call_label,
                blank_json_is_failure=blank_json_is_failure,
                cut_off_answer_is_failure=cut_off_answer_is_failure, original_slot=original_slot,
                route_phase=route_phase, max_retries=max_retries)
            try:
                return _ledger_call_once(client, llm_kwargs, model, **call)
            except ReasoningExhaustedError as e:
                if per_request_dispatch:
                    raise
                error = e
            while True:
                if isinstance(error, AnswerCutOffError):
                    partial = error.response
                lowered = _apply_reasoning_fallback(
                    llm_kwargs, slug=slug, episode_id=episode_id,
                    call_label=call_label, model=model, provider=provider_key,
                    fallback_level=fallback_level)
                if reasoning_retried and not lowered:
                    if partial is not None:
                        # A cut-off answer beats none.
                        return partial
                    logger.warning(
                        f"[{slug}:{episode_id}] {call_label} exhausted its output "
                        f"budget again; giving up"
                    )
                    raise error
                reasoning_retried = True
                held = _manual_rate_limit_error(provider_key, credential_slot, slug,
                                                episode_id, phase=phase_key)
                if partial is None:
                    if held is not None:
                        raise held
                    retry_kwargs = llm_kwargs
                else:
                    # A retry's answer replaces the partial; a failed or useless retry keeps it.
                    if held is not None or not lowered:
                        return partial
                    # No pass_name: a rejected lowered effort raises instead of resetting the pass.
                    retry_kwargs = {**llm_kwargs, 'pass_name': None}
                try:
                    # A cut-off answer to the retry is returned, not raised.
                    return _ledger_call_once(
                        client, retry_kwargs, model,
                        **{**call, 'cut_off_answer_is_failure': False})
                except ReasoningExhaustedError as e:
                    error = e
                except Exception as retry_error:
                    from cancel import STOP_EXCEPTIONS
                    if partial is None or isinstance(
                            retry_error, (*STOP_EXCEPTIONS, ProviderAccountChangedError)):
                        raise
                    logger.warning(
                        f"[{slug}:{episode_id}] {call_label} retry failed ({retry_error}); "
                        "keeping the cut-off answer"
                    )
                    return partial

        for attempt in range(1 if per_request_dispatch else max_retries + 1):
            # Manual rate-limit backstop (#747): re-checked before every dispatch,
            # not once up front, so a cap crossed mid-retry defers instead of
            # burning more requests. Admission is still the primary gate.
            run_context.raise_if_cancelled()
            held = _manual_rate_limit_error(provider_key, credential_slot, slug,
                                            episode_id, phase=phase_key)
            if held is not None:
                return None, held
            try:
                response = dispatch()
                if not isolated:
                    _end_rate_limit_streak(provider_key, credential_slot)
                return response, None
            except Exception as e:
                if run_context.is_cancellation(e):
                    raise
                last_error = e
                if isinstance(e, ReasoningExhaustedError):
                    break
                # A cap that refused the reservation already recorded its hold;
                # re-classifying it would only retry into the same refusal.
                if _is_manual_cap_error(e):
                    return None, e
                terminal = _terminal_error(
                    e, model=model, slug=slug, episode_id=episode_id,
                    call_label=call_label, provider=provider_key,
                    credential_slot=credential_slot, phase=phase_key, isolated=isolated)
                if terminal is not None:
                    last_error = terminal
                    break
                if _is_retryable(e) and attempt < max_retries:
                    if is_rate_limit_error(e):
                        retry_after = extract_retry_after(e)
                        if retry_after is not None:
                            delay = retry_after + random.uniform(0.0, 2.0)
                            source = f"retry-after={retry_after:.1f}s"
                        else:
                            delay = calculate_backoff(attempt, base_delay=30.0, max_delay=120.0)
                            source = "backoff"
                        logger.warning(
                            f"[{slug}:{episode_id}] {call_label} rate limit ({source}), "
                            f"waiting {delay:.1f}s"
                        )
                    else:
                        delay = calculate_backoff(attempt)
                        delay = _breaker_retry_delay(client, e, delay)
                        logger.warning(
                            f"[{slug}:{episode_id}] {call_label} API error: {e}. "
                            f"Retrying in {delay:.1f}s"
                        )
                    if not _sleep_before_retry(delay):
                        break
                    continue
                logger.warning(f"[{slug}:{episode_id}] {call_label} failed: {e}")
                break

        if (not per_request_dispatch and response is None and last_error is not None
                and _is_retryable(last_error)
                and not audio_attempt
                and not isinstance(last_error, ReasoningExhaustedError)
                and not (max_retries == 0 and (isolated or llm_retries_disabled(credential_slot)))):
            # A CircuitBreakerOpen on the last fixed rung earns one more rung once
            # its cooldown clears, appended here rather than pre-planned: no other
            # error qualifies for it.
            rungs = [2, 5]
            retry_num = 0
            while retry_num < len(rungs):
                retry_num += 1
                held = _manual_rate_limit_error(provider_key, credential_slot, slug,
                                                episode_id, phase=phase_key)
                if held is not None:
                    return None, held
                rung = rungs[retry_num - 1]
                if rung == 'breaker':
                    if not _wait_past_breaker_cooldown(last_error.seconds_until_retry):
                        break
                    wait = last_error.seconds_until_retry + BREAKER_RETRY_MARGIN_SECONDS
                    logger.warning(
                        f"[{slug}:{episode_id}] {call_label} per-window retry "
                        f"{retry_num}/{len(rungs)} after breaker cooldown ({wait:.1f}s)"
                    )
                else:
                    delay = _fallback_delay(last_error, rung, retry_num == 1)
                    delay = _breaker_retry_delay(client, last_error, delay)
                    logger.warning(
                        f"[{slug}:{episode_id}] {call_label} per-window retry "
                        f"{retry_num}/{len(rungs)} after {delay:.1f}s backoff"
                    )
                    if not _sleep_before_retry(delay):
                        break
                try:
                    response = dispatch()
                    if not isolated:
                        _end_rate_limit_streak(provider_key, credential_slot)
                    logger.info(
                        f"[{slug}:{episode_id}] {call_label} succeeded on retry {retry_num}"
                    )
                    return response, None
                except Exception as e:
                    if run_context.is_cancellation(e):
                        raise
                    last_error = e
                    if isinstance(e, ReasoningExhaustedError):
                        break
                    if _is_manual_cap_error(e):
                        return None, e
                    terminal = _terminal_error(
                        e, model=model, slug=slug, episode_id=episode_id,
                        call_label=call_label, provider=provider_key,
                        credential_slot=credential_slot, phase=phase_key, isolated=isolated)
                    if terminal is not None:
                        last_error = terminal
                        break
                    if not _is_retryable(e):
                        break
                    logger.warning(
                        f"[{slug}:{episode_id}] {call_label} retry {retry_num} failed: {e}"
                    )
                    if (retry_num == len(rungs) and rungs[-1] != 'breaker'
                            and isinstance(last_error, CircuitBreakerOpen)):
                        rungs = rungs + ['breaker']

        return response, last_error

    response, last_error = _run_ladder(
        llm_client, model, llm_kwargs, max_retries, credential_slot, provider_key)
    if response is not None:
        return response, None

    phase = route_phase or (phase_key if phase_key in PHASES else None)
    target = failover.llm_target_for_slot(credential_slot)
    if (not isolated and not audio_attempt and last_error is not None and phase and target
            and is_failover_trigger_error(last_error) and failover.is_configured(target)):
        try:
            response, last_error = _dispatch_on_failover(
                _run_ladder, llm_kwargs, last_error, target=target, phase=phase,
                provider_key=provider_key, credential_slot=credential_slot, model=model,
                slug=slug, episode_id=episode_id, call_label=call_label,
                stage_tunable_prefix=stage_tunable_prefix,
                reasoning_retried=reasoning_retried)
        except Exception as e:
            if run_context.is_cancellation(e):
                raise
            logger.warning(f"[{slug}:{episode_id}] {call_label} failover dispatch errored: {e}")
            last_error = _failover_result_error(e, last_error)
            response = None
        if response is not None:
            return response, None

    return None, _lost_window(last_error, is_window, slug, episode_id, call_label)


def call_llm_for_window(
    *, window_label: str, response_format: dict | None = None, **kwargs
) -> tuple[object | None, Exception | None]:
    """Detection-window flavor of ``call_llm``: JSON response format.

    ``response_format`` defaults to json_object; sites with a response schema (#694) pass a
    json_schema dict when the capability gate allows. A blank JSON answer at the output budget is a lost window.
    """
    return call_llm(
        call_label=window_label,
        response_format=response_format or {"type": "json_object"},
        blank_json_is_failure=True,
        is_window=True,
        **kwargs,
    )
