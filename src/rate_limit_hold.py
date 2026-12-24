"""Rate-limit queue hold (#696): pause the queue until a 429 reset passes.

A held 429 sends its episode back to pending and stamps a hold-until
marker; no processing starts on that provider until then, and the queue
processor clears the marker on its next pass.

Markers are scoped per provider and credential slot
(``rate_limit_hold_until:<provider>:<slot>``) so a 429 on one account does
not pause a healthy one. The unscoped ``rate_limit_hold_until`` key is a
blanket pause for both slots; the pre-slot ``:<provider>`` key is
primary-only.

While a hold is active, probe_rate_limit() re-checks it (usage URL, then a
minimal LLM completion) and can clear or re-stamp it, since the 429's own
reset can be wrong either way.
"""
import logging
import math
import time
from datetime import datetime, timedelta
from typing import NamedTuple

from config import coerce_bool_setting
from database.settings import registry_current_value, registry_default
from llm_client import (
    extract_retry_after, get_client_for_provider, get_effective_provider,
    is_rate_limit_error, llm_disabled, LLMDisabledError, require_llm,
)
from llm_route import ALL_CREDENTIAL_SLOTS, resolve_route
from provider_budget import manual_rate_limit_caps, request_token_estimate
from provider_probe import finalize_probe_success
import run_context
from utils.app_version import app_user_agent
from utils.safe_http import safe_get, URLTrust
from utils.http import redact_exc
from utils.time import ISO_FORMAT, epoch_to_iso, parse_iso_utc, utc_now, utc_now_iso
from webhook_service import fire_queue_held_event, fire_queue_resumed_event

logger = logging.getLogger('podcast.refresh')

HOLD_UNTIL_KEY = 'rate_limit_hold_until'
HOLD_SINCE_KEY = 'rate_limit_hold_since'
# Marks a hold as a manual MinusPod cap (#747), not a real provider 429.
# Manual caps clear only by time; completion-probing them would burn the
# very quota they protect (see _probe_rate_limit).
HOLD_MANUAL_KEY = 'rate_limit_hold_manual'
# Which manual cap (rpm, tpm, rpd) set the hold's reset; lets the tick re-check only that cap.
HOLD_CAP_KEY = 'rate_limit_hold_cap'
MANUAL_CAPS = ('rpm', 'tpm', 'rpd')
RATE_LIMIT_PROBE_AT_KEY = 'rate_limit_probe_at'

# Why a job is not admitted, as reported by the queue admission explanation.
HOLD_REASON_MANUAL = 'manual_rate_limit'
HOLD_REASON_PROVIDER = 'provider_rate_limit'
HOLD_REASON_ACCOUNT_CHANGED = 'provider_account_changed'
HOLD_REASON_PAUSED = 'processing_paused'
HOLD_REASON_SCHEDULE = 'outside_schedule'

# A provider reset farther out than this is treated as unusable reset info;
# 24h covers the common per-minute and per-day windows.
MAX_RESET_SECONDS = 24 * 3600
# Ceiling on a usage-derived hold: rejects absurd payloads (milliseconds sent
# as seconds) while allowing real weekly and monthly provider windows.
MAX_HOLD_SECONDS = 30 * 24 * 3600
# A per-minute cap refusal waits in place when its reset is this close, for at most the total below, then holds.
MANUAL_WAIT_MAX_SECONDS = 60
MANUAL_WAIT_TOTAL_SECONDS = 300
# Below this, the in-process sleep-retry still handles it, so a lone
# throttled window recovers without pausing the queue.
MIN_HOLD_RESET_SECONDS = 300
# Consecutive 429s with no usable reset before the provider is held (#1122).
RATE_LIMIT_STREAK_THRESHOLD = 5
# First streak hold; short because the 429 carries no reset time.
RATE_LIMIT_STREAK_COOLDOWN_SECONDS = 600
# Each further streak hold on the same account doubles the cooldown up to this cap.
RATE_LIMIT_STREAK_COOLDOWN_MAX_SECONDS = 3600
# The streak must span this long, so one burst of parallel windows hitting a per-minute limit never holds.
RATE_LIMIT_STREAK_MIN_SPAN_SECONDS = 30
# A streak with no 429 for this long starts over, so stray 429s days apart never add up.
RATE_LIMIT_STREAK_STALE_SECONDS = 900
RATE_LIMIT_STREAK_KEY = 'rate_limit_429_streak'
RATE_LIMIT_STREAK_SINCE_KEY = 'rate_limit_429_since'
RATE_LIMIT_STREAK_LEVEL_KEY = 'rate_limit_429_level'
RATE_LIMIT_STREAK_UNTIL_KEY = 'rate_limit_429_until'
# Short: a hold probe running unusually long should not itself stall the
# dispatcher, which calls it inline before its own 30s wait.
PROBE_TIMEOUT_SECONDS = 8
RATE_LIMIT_PROBE_MINUTES_MIN = 0
RATE_LIMIT_PROBE_MINUTES_MAX = 60

# hold_until values already warned about for a failed tier-1 probe, so a
# repeatedly-failing usage URL logs once per hold instead of once per probe.
_warned_probe_holds: set[str] = set()


def is_rate_limit_hold_enabled(db=None) -> bool:
    """Rate-limit hold toggle; off by default.

    With a db handle (failure-handler path) reads directly; without one (LLM
    call hot path) reads through llm_client's short-TTL settings cache.
    """
    try:
        if db is not None:
            return db.get_setting_bool('rate_limit_hold_enabled', default=False)
        from llm_client import _get_cached_setting
        return coerce_bool_setting(_get_cached_setting('rate_limit_hold_enabled'))
    except Exception:
        return False


def _hold_until_key(provider_key: str | None) -> str:
    return HOLD_UNTIL_KEY if provider_key is None else f'{HOLD_UNTIL_KEY}:{provider_key}'


def _hold_since_key(provider_key: str | None) -> str:
    return HOLD_SINCE_KEY if provider_key is None else f'{HOLD_SINCE_KEY}:{provider_key}'


def _hold_since(db, provider_key: str | None) -> str | None:
    """When this marker's pause began; None when the settings read fails."""
    try:
        return db.get_setting(_hold_since_key(provider_key)) or None
    except Exception:
        return None


def _hold_manual_key(provider_key: str | None) -> str:
    return HOLD_MANUAL_KEY if provider_key is None else f'{HOLD_MANUAL_KEY}:{provider_key}'


def _hold_cap_key(provider_key: str | None) -> str:
    return HOLD_CAP_KEY if provider_key is None else f'{HOLD_CAP_KEY}:{provider_key}'


def _probe_at_key(provider_key: str | None) -> str:
    """Probe cadence stamp for one marker: one provider's probe must not
    silence another's."""
    return (RATE_LIMIT_PROBE_AT_KEY if provider_key is None
            else f'{RATE_LIMIT_PROBE_AT_KEY}:{provider_key}')


def _slot_key(provider_key: str, credential_slot: str) -> str:
    """Marker suffix for one (provider, credential_slot) pair."""
    return f'{provider_key}:{credential_slot}'


def _split_suffix(suffix: str) -> tuple[str, str]:
    """(provider_key, credential_slot) of a stored provider-scoped suffix; a bare provider is its primary."""
    provider, _, slot = suffix.rpartition(':')
    return (provider, slot) if slot in ALL_CREDENTIAL_SLOTS else (suffix, 'primary')


def _hold_chain(provider_key: str | None, credential_slot: str) -> list[str | None]:
    """Marker suffixes to check for (provider_key, credential_slot), most specific first.

    provider_key=None means only the unscoped legacy marker, a blanket pause
    every slot falls back to. The pre-slot per-provider marker is primary-only.
    """
    if provider_key is None:
        return [None]
    chain: list[str | None] = [_slot_key(provider_key, credential_slot)]
    if credential_slot == 'primary':
        chain.append(provider_key)
    chain.append(None)
    return chain


def _clear_chain(provider_key: str | None, credential_slot: str) -> list[str | None]:
    """Marker suffixes a change to (provider_key, credential_slot) may lift.

    Never the unscoped marker for 'secondary': it can belong to primary, and
    lifting it would resume into a live limit. Primary does lift it, since
    a blanket marker is a legacy primary artifact.
    """
    chain = _hold_chain(provider_key, credential_slot)
    if credential_slot == 'secondary':
        return [suffix for suffix in chain if suffix is not None]
    return chain


def get_hold_until(db, provider_key: str | None = None) -> str | None:
    """Raw pause marker for provider_key, stale or not; readers want
    get_active_hold. provider_key=None reads the legacy unscoped marker."""
    try:
        return db.get_setting(_hold_until_key(provider_key)) or None
    except Exception:
        return None


def record_hold_until(db, provider_key: str | None, retry_at_iso: str,
                      *, credential_slot: str = 'primary',
                      force: bool = False, manual: bool = False,
                      cap: str | None = None) -> tuple[str, bool]:
    """Stamp (provider_key, credential_slot)'s pause marker, keeping the later reset.

    A second 429 can extend an active pause but never cut it short. Returns
    the effective hold_until and whether this call started a new pause.
    provider_key=None writes the legacy unscoped marker.

    force=True (probe re-stamps) skips the "later wins" guard: the probe's
    fresher read may pull the release closer.
    cap names the manual cap (rpm, tpm, rpd) behind a manual hold.
    """
    key_suffix = _slot_key(provider_key, credential_slot) if provider_key is not None else None
    until_key = _hold_until_key(key_suffix)
    current = db.get_setting(until_key) or None
    if not force and current and parse_iso_utc(current) and parse_iso_utc(current) > parse_iso_utc(retry_at_iso):
        return current, False
    # Extending an active pause keeps its start; only a fresh pause stamps it.
    started = not hold_is_active(current)
    if started:
        db.set_setting(_hold_since_key(key_suffix), utc_now_iso())
    db.set_setting(until_key, retry_at_iso)
    # A real 429 (manual=False) landing on a manual hold's marker clears the
    # flag so the probe can resume: it is now genuine provider throttling.
    if manual:
        db.set_setting(_hold_manual_key(key_suffix), 'true')
        if cap:
            db.set_setting(_hold_cap_key(key_suffix), cap)
        else:
            db.clear_setting(_hold_cap_key(key_suffix))
    else:
        db.clear_setting(_hold_manual_key(key_suffix))
        db.clear_setting(_hold_cap_key(key_suffix))
    return retry_at_iso, started


def clear_hold(db, provider_key: str | None = None) -> str | None:
    """Drop provider_key's pause marker, start stamp, and probe cadence
    stamp; returns when that hold began."""
    held_since = db.get_setting(_hold_since_key(provider_key))
    db.clear_setting(_hold_until_key(provider_key))
    _clear_hold_companions(db, provider_key)
    return held_since


def _clear_hold_companions(db, provider_key: str | None) -> None:
    """Drop the start stamp, manual flag, tripped cap and probe cadence stamp that go with a pause marker."""
    db.clear_setting(_hold_since_key(provider_key))
    db.clear_setting(_hold_manual_key(provider_key))
    db.clear_setting(_hold_cap_key(provider_key))
    db.clear_setting(_probe_at_key(provider_key))


def _provider_hold_suffixes(db) -> list[str]:
    """provider_key for every stored provider-scoped hold marker, whether
    or not it is still active."""
    try:
        rows = db.get_connection().execute(
            "SELECT key FROM settings WHERE key LIKE ?",
            (f"{HOLD_UNTIL_KEY}:%",),
        ).fetchall()
        return [row['key'][len(HOLD_UNTIL_KEY) + 1:] for row in rows]
    except Exception:
        return []


def get_any_active_hold(db) -> tuple[str | None, str | None]:
    """(hold_until, hold_since) of the latest-resetting active hold, or (None, None).

    For callers that treat "anything held" as one unit (dispatcher pause/probe,
    /status). Not for admission, which must use is_queue_paused(db, provider_key)
    so an unrelated provider's hold does not block.
    """
    candidates = []
    legacy_until, legacy_since = get_active_hold(db)
    if legacy_until:
        candidates.append((legacy_until, legacy_since))
    for provider in _provider_hold_suffixes(db):
        provider_until = get_hold_until(db, provider)
        if hold_is_active(provider_until):
            candidates.append((provider_until, db.get_setting(_hold_since_key(provider)) or None))
    if not candidates:
        return None, None
    return max(candidates, key=lambda pair: parse_iso_utc(pair[0]))


def active_held_pairs(db) -> set[tuple[str, str]]:
    """Active provider-scoped holds as (provider_key, credential_slot) pairs.

    Excludes the legacy unscoped marker (a blanket pause handled separately),
    so the dispatcher can skip only entries whose accounts are held.
    """
    pairs: set[tuple[str, str]] = set()
    for suffix in _provider_hold_suffixes(db):
        if not hold_is_active(get_hold_until(db, suffix)):
            continue
        pairs.add(_split_suffix(suffix))
    return pairs


def any_hold_active(db) -> bool:
    """True while the legacy hold or any provider-scoped hold is active.

    For bookkeeping that does not know which provider a run used. Too broad
    to gate a start: admission must use is_queue_paused(db, provider_key).
    """
    return get_any_active_hold(db)[0] is not None


def clear_all_holds(db) -> str | None:
    """Clear the legacy hold and every provider/slot-scoped hold; returns the
    earliest held_since seen. Used when the hold feature is turned off.

    Reads each stored suffix directly, not via get_active_hold's fallback
    chain: they are literal stored keys, and a composite provider:slot suffix
    is not a resolvable provider_key.
    """
    clear_all_rate_limit_streaks(db)
    held_since = clear_hold(db) if hold_is_active(get_hold_until(db)) else None
    for suffix in _provider_hold_suffixes(db):
        if hold_is_active(get_hold_until(db, suffix)):
            since = clear_hold(db, suffix)
            held_since = held_since or since
    return held_since


def _lift_hold(db, provider_key: str | None, credential_slot: str) -> tuple[bool, str | None]:
    """Clear the markers a change to (provider_key, credential_slot) may
    lift; returns whether one was active and when that pause began."""
    if provider_key is not None:
        clear_rate_limit_streak(db, provider_key, credential_slot)
    suffixes = _clear_chain(provider_key, credential_slot)
    active = [s for s in suffixes if hold_is_active(get_hold_until(db, s))]
    if not active:
        return False, None
    held_since = _hold_since(db, active[0])
    for suffix in suffixes:
        clear_hold(db, suffix)
    return True, held_since


def clear_holds_for_provider_change(db, reason: str, provider_keys, *,
                                    credential_slot: str = 'primary') -> bool:
    """Lift active holds after a provider, endpoint or credential change, firing one queue-resumed event per save.

    A hold belongs to the account that returned the 429. A None provider_key lifts only the legacy
    unscoped hold. Returns whether any hold was lifted.
    """
    lifted = False
    held_since = None
    for provider_key in provider_keys:
        was_active, since = _lift_hold(db, provider_key, credential_slot)
        lifted = lifted or was_active
        held_since = held_since or since
    if not lifted:
        return False
    logger.info(f"Rate-limit hold: queue pause lifted ({reason})")
    fire_queue_resumed_event(held_since=held_since)
    return True


def clear_hold_if_unchanged(db, hold_until: str,
                            provider_key: str | None = None) -> tuple[bool, str | None]:
    """Drop provider_key's pause only while its marker still reads `hold_until`.

    A 429 landing between a caller's read and this call owns a newer marker,
    and resuming on it would put the queue straight back into the limit.
    """
    held_since = db.get_setting(_hold_since_key(provider_key))
    if not db.clear_setting_if_equal(_hold_until_key(provider_key), hold_until):
        return False, None
    _clear_hold_companions(db, provider_key)
    return True, held_since


def hold_is_active(hold_until: str | None) -> bool:
    """True when `hold_until` is a reset time still in the future."""
    reset_at = parse_iso_utc(hold_until) if hold_until else None
    return bool(reset_at and reset_at > utc_now())


def get_active_hold(db, provider_key: str | None = None,
                    credential_slot: str = 'primary') -> tuple[str | None, str | None]:
    """(hold_until, hold_since) while (provider_key, credential_slot)'s pause
    is active, else (None, None). provider_key=None checks only the legacy
    unscoped marker; other keys fall back along _hold_chain.

    A marker past its reset waits on the processor's next pass to be
    cleared; readers see no hold in that gap.
    """
    for suffix in _hold_chain(provider_key, credential_slot):
        hold_until = get_hold_until(db, suffix)
        if hold_is_active(hold_until):
            return hold_until, _hold_since(db, suffix)
    return None, None


def is_queue_paused(db, provider_key: str | None = None,
                    credential_slot: str = 'primary') -> bool:
    """True while (provider_key, credential_slot)'s recorded hold, or one of
    its fallback markers (see _hold_chain), has a reset time still in the
    future. provider_key=None checks only the legacy unscoped marker."""
    return get_active_hold(db, provider_key, credential_slot)[0] is not None


def active_hold_reason(db, provider_key: str | None = None,
                       credential_slot: str = 'primary'
                       ) -> tuple[str | None, str | None]:
    """(reason, resumes_at) for (provider, slot)'s active hold, else (None, None).

    Reports which marker in the fallback chain is actually holding the pair,
    so a manual cap and a provider 429 are distinguishable in the UI.
    """
    for suffix in _hold_chain(provider_key, credential_slot):
        hold_until = get_hold_until(db, suffix)
        if not hold_is_active(hold_until):
            continue
        return (HOLD_REASON_MANUAL if _hold_is_manual(db, suffix) else HOLD_REASON_PROVIDER), hold_until
    return None, None


def hold_message(hold_until: str | None, error) -> str:
    """error_message written on an episode a 429 sent back to the queue.

    hold_until is None when the hold feature is off: nothing was paused.
    """
    error = redact_exc(error)
    if not hold_until:
        return f"LLM rate limit: {error}"
    return f"Paused (LLM rate limit until {hold_until}): {error}"


def rate_limit_hold_tick(db) -> None:
    """Lift expired holds and daily holds whose in-flight requests freed quota."""
    _tick_one(db, None)
    for provider in _provider_hold_suffixes(db):
        _tick_one(db, provider)


def _tick_one(db, provider_key: str | None) -> None:
    hold_until = get_hold_until(db, provider_key)
    if not hold_until:
        return
    if hold_is_active(hold_until):
        if not provider_key or not _hold_is_manual(db, provider_key):
            return
        # An in-flight reservation can finalize as a rejection. Check the ledger without probing.
        provider, slot = _split_suffix(provider_key)
        cap = _hold_cap(db, provider_key)
        # Cheap path while the stored cap still trips; else one full check, since another cap may now hold it.
        if cap and _tripped_cap_reset(db, provider, slot, only=cap).reset is not None:
            return
        if evaluate_provider_rate_limit(db, provider, slot) is not None:
            return
    cleared, held_since = clear_hold_if_unchanged(db, hold_until, provider_key)
    if not cleared:
        return
    # A probe that moved the reset earlier can leave a streak claim past the hold's end.
    if provider_key and ':' in provider_key:
        db.clear_setting(_streak_setting_key(RATE_LIMIT_STREAK_UNTIL_KEY, *_split_suffix(provider_key)))
    logger.info("Rate-limit hold: queue pause lifted")
    fire_queue_resumed_event(held_since=held_since)


def get_llm_usage_url(db) -> str:
    """Operator-configured provider usage/limit endpoint; '' when unset."""
    return registry_current_value(db, 'llm_usage_url') or ''


def get_rate_limit_probe_minutes(db) -> int:
    """Probe cadence in minutes; 0 disables probing. Default 5."""
    try:
        return int(registry_current_value(db, 'rate_limit_probe_minutes'))
    except (TypeError, ValueError):
        return int(registry_default('rate_limit_probe_minutes'))


def read_usage_status(usage_url: str) -> dict | None:
    """GET `usage_url` and return its parsed JSON object; None on any
    transport, HTTP-status, or non-object-JSON failure."""
    try:
        response = safe_get(usage_url, trust=URLTrust.OPERATOR_CONFIGURED,
                            timeout=PROBE_TIMEOUT_SECONDS,
                            headers={'User-Agent': app_user_agent()})
        response.raise_for_status()
        payload = response.json()
    except Exception as e:
        logger.debug(f"Rate-limit probe: usage URL read failed: {e}")
        return None
    return payload if isinstance(payload, dict) else None


def _capped_reset(reset_at: datetime) -> datetime:
    """Reset time capped at MAX_HOLD_SECONDS out, so a bad payload cannot
    pause the queue for years."""
    return min(reset_at, utc_now() + timedelta(seconds=MAX_HOLD_SECONDS))


def _capped_reset_iso(reset_at: datetime) -> str:
    return _capped_reset(reset_at).strftime(ISO_FORMAT)


def usage_reset_iso(payload: dict) -> str | None:
    """Absolute ISO reset time from a `blocked: true` usage payload.

    Prefers seconds_until_reset, then the blocked_until epoch, then
    blocked_until_iso. None when nothing usable is present.
    """
    seconds = payload.get('seconds_until_reset')
    if isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
        return _capped_reset_iso(utc_now() + timedelta(seconds=max(0.0, float(seconds))))
    blocked_until = payload.get('blocked_until')
    if isinstance(blocked_until, (int, float)) and not isinstance(blocked_until, bool):
        parsed = parse_iso_utc(epoch_to_iso(blocked_until))
        if parsed:
            return _capped_reset_iso(parsed)
    blocked_until_iso = payload.get('blocked_until_iso')
    if isinstance(blocked_until_iso, str):
        parsed = parse_iso_utc(blocked_until_iso)
        if parsed:
            return _capped_reset_iso(parsed)
    return None


def resolve_hold_scope(error, phase: str | None = None) -> tuple[str | None, str]:
    """Provider and slot a 429's hold is scoped to.

    The error's own provider wins, then the run's route for its phase, then a
    run whose phases all share one account, then the legacy unscoped marker.
    """
    provider_key = getattr(error, 'provider_key', None)
    slot = getattr(error, 'credential_slot', None) or 'primary'
    if provider_key:
        return provider_key, slot
    phase = phase or getattr(error, 'phase', None)
    if phase:
        route = run_context.route_for_phase(phase) or {}
        return route.get('provider_key'), route.get('credential_slot', 'primary')
    ctx = run_context.current()
    routes = (ctx.route_snapshot if ctx else None) or {}
    pairs = {(route['provider_key'], route.get('credential_slot', 'primary'))
             for route in routes.values()
             if isinstance(route, dict) and route.get('provider_key')}
    return pairs.pop() if len(pairs) == 1 else (None, slot)


def hold_queue_for_provider_limit(db, error, *, slug: str, episode_id: str,
                                  podcast_name: str,
                                  provider_key: str | None = None,
                                  credential_slot: str | None = None,
                                  phase: str | None = None) -> str | None:
    """Pause the 429'd account's queue and alert once per pause; returns the
    effective hold_until, or None when the hold feature is off.

    Scope comes from resolve_hold_scope unless provider_key is given; `phase`
    is the fallback when the error carries none. A configured usage endpoint
    beats the 429's own reset, which can be wrong either way.
    """
    if not is_rate_limit_hold_enabled(db):
        return None
    if provider_key is None:
        provider_key, credential_slot = resolve_hold_scope(error, phase)
    credential_slot = credential_slot or 'primary'
    hold_until_iso = None
    usage_url = get_llm_usage_url(db)
    if usage_url:
        payload = read_usage_status(usage_url)
        if payload is not None and payload.get('blocked') is True:
            hold_until_iso = usage_reset_iso(payload)
    if hold_until_iso is None:
        hold_until_iso = (utc_now() + timedelta(
            seconds=max(0.0, float(error.retry_after_seconds)))).strftime(ISO_FORMAT)
    hold_until, started = record_hold_until(
        db, provider_key, hold_until_iso, credential_slot=credential_slot)
    if started:
        cause = 'consecutive rate limits' if getattr(error, 'streak', False) else 'provider reset'
        logger.warning(f"[{slug}:{episode_id}] Rate-limit hold: paused until {hold_until} ({cause})")
        # One alert per pause: a later 429 under it only moves the reset out.
        fire_queue_held_event(hold_until=hold_until, error_message=error, slug=slug,
                              episode_id=episode_id, podcast_name=podcast_name)
    else:
        logger.info(f"[{slug}:{episode_id}] Rate-limit hold: joined the hold until {hold_until}")
    return hold_until


def _cap_reset(blocked: str, oldest: str | None, caps: dict) -> datetime:
    """Reset time for the cap that refused a request reservation."""
    if blocked == 'rpd':
        return _capped_reset(caps['day_reset_at'])
    oldest_dt = (parse_iso_utc(oldest) if oldest else None) or utc_now()
    return _capped_reset(oldest_dt + timedelta(seconds=60))


def _short_wait(reset_at: datetime) -> float | None:
    """Seconds to wait in place for a per-minute cap reset, or None when it needs a hold."""
    wait = max(0.0, (reset_at - utc_now()).total_seconds())
    return wait if wait <= MANUAL_WAIT_MAX_SECONDS else None


def try_reserve_provider_request(db, provider_key: str,
                                 credential_slot: str = 'primary', *,
                                 attempt: dict) -> dict:
    """One reservation try that records no hold: attempt_id is None when the cap named by `blocked` refused it."""
    caps = manual_rate_limit_caps(credential_slot)
    result = db.reserve_llm_attempt(provider_key=provider_key,
                                    credential_slot=credential_slot,
                                    caps=caps, **attempt)
    reset_at = None
    if result['attempt_id'] is None:
        reset_at = _cap_reset(result['blocked'], result['oldest'], caps)
        if result['blocked'] == 'rpd' and _short_wait(reset_at) is not None:
            # A minute window can extend past midnight; the daily cap just tripped and is already in reset_at.
            latest = _tripped_cap_reset(db, provider_key, credential_slot, check_daily=False).reset
            if latest is not None:
                reset_at = max(reset_at, _capped_reset(latest))
    return {'attempt_id': result['attempt_id'], 'blocked': result['blocked'],
            'reset_at': reset_at}


def hold_for_manual_cap(db, provider_key: str, credential_slot: str,
                        blocked: str, reset_iso: str) -> str:
    """Pause (provider_key, credential_slot) until a refused cap resets; returns hold_until."""
    hold_until, started = record_hold_until(
        db, provider_key, reset_iso, credential_slot=credential_slot, manual=True,
        cap=blocked if blocked in MANUAL_CAPS else None)
    if started:
        logger.warning(f"Manual rate limit ({blocked}): paused "
                       f"{provider_key}:{credential_slot} until {hold_until}")
    return hold_until


def reserve_provider_request(db, provider_key: str,
                             credential_slot: str = 'primary', *,
                             attempt: dict, wait=None) -> tuple[str | None, str | None]:
    """Take one request slot, waiting out short per-minute refusals via `wait`; attempt_id is None once a hold is recorded."""
    waited = 0.0
    while True:
        result = try_reserve_provider_request(
            db, provider_key, credential_slot, attempt=attempt)
        if result['attempt_id'] is not None:
            return result['attempt_id'], None
        seconds = (_short_wait(result['reset_at'])
                   if wait is not None and result['blocked'] in ('rpm', 'tpm') else None)
        if seconds is None or waited >= MANUAL_WAIT_TOTAL_SECONDS:
            break
        # The ledger includes the boundary second. Recheck if the wait hits either ceiling.
        pause = min(seconds + 1.0, MANUAL_WAIT_MAX_SECONDS, MANUAL_WAIT_TOTAL_SECONDS - waited)
        logger.info(f"Manual rate limit ({result['blocked']}): waiting {pause:.0f}s "
                    f"on {provider_key}:{credential_slot}")
        if not wait(pause):
            break
        waited += pause
    return None, hold_for_manual_cap(db, provider_key, credential_slot,
                                     result['blocked'],
                                     result['reset_at'].strftime(ISO_FORMAT))


class _TrippedCaps(NamedTuple):
    reset: datetime | None
    daily: bool
    cap: str | None = None


def _tripped_cap_reset(db, provider_key: str, credential_slot: str, *,
                       check_daily: bool = True, only: str | None = None) -> _TrippedCaps:
    """Latest reset among tripped manual caps (None if none), whether the daily cap tripped, and the cap behind the reset.

    only restricts the check to one cap (rpm, tpm or rpd) so a hold tick skips the other queries.
    """
    caps = manual_rate_limit_caps(credential_slot)
    rpm, rpd, tpm = caps['rpm'], caps['rpd'], caps['tpm']
    if not check_daily:
        rpd = 0
    if only:
        rpm, rpd, tpm = (rpm if only == 'rpm' else 0, rpd if only == 'rpd' else 0,
                         tpm if only == 'tpm' else 0)
    if rpm <= 0 and rpd <= 0 and tpm <= 0:
        return _TrippedCaps(None, False)
    now = utc_now()
    minute_since = caps['minute_since']
    reset = None
    daily = False
    cap = None
    if rpm > 0:
        if db.count_recent_llm_attempts(provider_key, credential_slot, minute_since) >= rpm:
            oldest = db.oldest_recent_llm_attempt(provider_key, credential_slot, minute_since)
            oldest_dt = parse_iso_utc(oldest) if oldest else now
            reset = oldest_dt + timedelta(seconds=60)
            cap = 'rpm'
    if tpm > 0:
        if db.sum_recent_llm_tokens(provider_key, credential_slot, minute_since) >= tpm:
            oldest = db.oldest_recent_llm_token_attempt(provider_key, credential_slot, minute_since)
            oldest_dt = parse_iso_utc(oldest) if oldest else now
            tpm_reset = oldest_dt + timedelta(seconds=60)
            if reset is None or tpm_reset > reset:
                cap = 'tpm'
            reset = max(reset, tpm_reset) if reset is not None else tpm_reset
    if rpd > 0:
        if db.count_daily_llm_requests(provider_key, credential_slot, caps['day_since']) >= rpd:
            daily = True
            day_reset = caps['day_reset_at']
            if reset is None or day_reset > reset:
                cap = 'rpd'
            reset = max(reset, day_reset) if reset is not None else day_reset
    return _TrippedCaps(reset, daily, cap)


def evaluate_provider_rate_limit(db, provider_key: str,
                                 credential_slot: str = 'primary') -> str | None:
    """Latest reset among the manual caps this slot is at or over, else None; the side-effect-free pre-start check."""
    reset = _tripped_cap_reset(db, provider_key, credential_slot).reset
    return None if reset is None else _capped_reset_iso(reset)


def enforce_provider_rate_limit(db, provider_key: str,
                                credential_slot: str = 'primary', *,
                                slug: str | None = None,
                                episode_id: str | None = None,
                                podcast_name: str | None = None) -> str | None:
    """Record a provider+slot hold when the manual RPM/RPD cap is reached;
    returns the effective hold_until, or None when under the cap.

    A short per-minute refusal records nothing and returns None: the dispatch waits it out in place.
    Uses the same marker as a 429 hold; independent of the 429-hold toggle.
    """
    reset, daily, cap = _tripped_cap_reset(db, provider_key, credential_slot)
    if reset is None:
        return None
    reset = _capped_reset(reset)
    if not daily and _short_wait(reset) is not None:
        return None
    hold_until, started = record_hold_until(
        db, provider_key, reset.strftime(ISO_FORMAT), credential_slot=credential_slot, manual=True,
        cap=cap)
    if started:
        logger.warning(f"Manual rate limit: paused {provider_key}:{credential_slot} "
                       f"until {hold_until}")
        if slug and episode_id:
            fire_queue_held_event(hold_until=hold_until,
                                  error_message=f"manual rate limit ({provider_key})",
                                  slug=slug, episode_id=episode_id,
                                  podcast_name=podcast_name)
    return hold_until


def _warn_probe_failure(hold_until: str, message: str) -> None:
    """Warn once per hold_until (repeat failures log at DEBUG)."""
    if hold_until in _warned_probe_holds:
        logger.debug(message)
        return
    _warned_probe_holds.add(hold_until)
    logger.warning(message)


def _probe_usage_url(db, usage_url: str, hold_until: str,
                     provider_key: str | None, credential_slot: str) -> bool | None:
    """Tier 1: check the operator's usage endpoint.

    Returns True when the hold was cleared or re-stamped from this
    response, None when the response was unusable so tier 2 should run.
    """
    payload = read_usage_status(usage_url)
    if payload is None:
        _warn_probe_failure(
            hold_until, f"Rate-limit probe: usage URL unreachable or invalid ({usage_url})")
        return None
    blocked = payload.get('blocked')
    if blocked is False:
        _, held_since = _lift_hold(db, provider_key, credential_slot)
        fire_queue_resumed_event(held_since=held_since)
        logger.info("Rate-limit probe: usage endpoint reports clear; resuming queue")
        return True
    if blocked is True:
        reset_iso = usage_reset_iso(payload)
        if reset_iso is not None:
            record_hold_until(db, provider_key, reset_iso,
                              credential_slot=credential_slot, force=True)
            logger.info(f"Rate-limit probe: usage endpoint re-stamped hold to {reset_iso}")
            return True
        _warn_probe_failure(
            hold_until, f"Rate-limit probe: usage URL blocked with no usable reset ({usage_url})")
        return None
    _warn_probe_failure(
        hold_until, f"Rate-limit probe: usage URL payload missing boolean 'blocked' ({usage_url})")
    return None


def _probe_candidate_routes() -> list:
    """Every route the pipeline would use right now, review included.

    Review inherits the invoking pass when review_provider is same_as_pass,
    so it is resolved once per pass rather than once overall.
    """
    routes = []
    for phase in ('detection', 'verification', 'chapters'):
        try:
            routes.append(resolve_route(phase))
        except Exception as e:
            logger.debug(f"Rate-limit probe: {phase} route unresolved: {e}")
    for pass_route in [r for r in routes if r.phase in ('detection', 'verification')]:
        try:
            routes.append(resolve_route(
                'review', pass_model=pass_route.model_id,
                pass_provider=pass_route.provider_key,
                pass_base_url=pass_route.base_url,
                pass_credential_slot=pass_route.credential_slot))
        except Exception as e:
            logger.debug(f"Rate-limit probe: review route unresolved: {e}")
    return routes


def _probe_route_target(provider_key: str, credential_slot: str) -> tuple[str | None, str | None]:
    """(model_id, base_url) of a stage routed to (provider_key,
    credential_slot), or (None, None) when no stage targets that pair."""
    for route in _probe_candidate_routes():
        if route.provider_key == provider_key and route.credential_slot == credential_slot:
            return route.model_id, route.base_url
    return None, None


def _restamp_hold_after_429(db, error, provider_key: str | None, credential_slot: str) -> bool:
    """On a rate-limit error, move the hold to the reset it names; returns whether `error` was one."""
    if not is_rate_limit_error(error):
        return False
    hold_after = extract_retry_after(error, max_seconds=MAX_RESET_SECONDS)
    if hold_after is not None:
        hold_until_iso = (utc_now() + timedelta(seconds=max(0.0, hold_after))).strftime(ISO_FORMAT)
        record_hold_until(db, provider_key, hold_until_iso,
                          credential_slot=credential_slot, force=True)
        logger.info(f"Rate-limit probe: completion probe re-stamped hold to {hold_until_iso}")
    return True


def _probe_via_completion(db, provider_key: str | None, credential_slot: str) -> bool:
    """Tier 2: one minimal completion against the held (provider, slot).

    The probe is a billable request, recorded in the ledger under phase_key
    'probe'. A pair no stage routes to is left to expire by wall clock rather
    than probed with another account's client. Manual caps are never
    completion-probed (see _probe_rate_limit).
    """
    require_llm()
    target_provider = provider_key or get_effective_provider()
    model, base_url = _probe_route_target(target_provider, credential_slot)
    if not model:
        logger.debug(f"Rate-limit probe: no stage routes to "
                     f"{target_provider}:{credential_slot}; leaving hold")
        return False
    client = get_client_for_provider(target_provider, base_url=base_url,
                                     credential_slot=credential_slot)
    if getattr(client, 'uses_per_request_dispatch', False) is True:
        started = time.monotonic()
        attempts = []
        cap_refused = False

        def reserve(payload):
            nonlocal cap_refused
            attempt_id, hold_until = reserve_provider_request(
                db, target_provider, credential_slot,
                attempt={
                    'run_id': None, 'podcast_id': None, 'episode_id': None,
                    'phase_key': 'probe', 'invoking_pass': None,
                    'configured_model': model,
                    'window_label': 'rate_limit_probe',
                    'dispatch_count': 0,
                    'reserved_tokens': request_token_estimate(payload),
                })
            if attempt_id is None:
                cap_refused = True
                raise RuntimeError(f'probe refused until {hold_until}')
            return attempt_id

        try:
            probe_result = client.probe_once(model, reserve_request=reserve,
                                             note_dispatch=db.bump_llm_attempt_dispatches)
            attempts = probe_result['attempts']
            if not attempts:
                raise RuntimeError('probe did not dispatch a request')
        except Exception as error:
            attempts = getattr(error, 'systemone_probe_attempts', [])
            for attempt_id, response, dispatch_latency_ms in attempts:
                db.finalize_llm_attempt_from_response(
                    attempt_id, 'failure', response,
                    dispatch_latency_ms=dispatch_latency_ms,
                )
            if cap_refused:
                return False
            _restamp_hold_after_429(db, error, provider_key, credential_slot)
            logger.debug(f"Rate-limit probe: completion probe failed, leaving hold: {error}")
            return False
        finalize_probe_success(db, attempts, started)
        _, held_since = _lift_hold(db, provider_key, credential_slot)
        fire_queue_resumed_event(held_since=held_since)
        logger.info("Rate-limit probe: completion probe succeeded; resuming queue")
        return True

    attempt_id = db.begin_llm_attempt(
        run_id=None, podcast_id=None, episode_id=None, phase_key='probe',
        invoking_pass=None, provider_key=target_provider,
        credential_slot=credential_slot, configured_model=model,
        window_label='rate_limit_probe')
    try:
        response = client.messages_create(
            model=model, max_tokens=1, system='',
            messages=[{"role": "user", "content": "hi"}],
            timeout=PROBE_TIMEOUT_SECONDS,
        )
    except Exception as e:
        db.finalize_llm_attempt(attempt_id, state='failure')
        if _restamp_hold_after_429(db, e, provider_key, credential_slot):
            return False
        logger.debug(f"Rate-limit probe: completion probe failed, leaving hold: {e}")
        return False
    db.finalize_llm_attempt_from_response(attempt_id, 'success', response)
    _, held_since = _lift_hold(db, provider_key, credential_slot)
    fire_queue_resumed_event(held_since=held_since)
    logger.info("Rate-limit probe: completion probe succeeded; resuming queue")
    return True


def probe_rate_limit(db) -> bool:
    """Probe an active rate-limit hold and clear or re-stamp it; never raises.

    Runs at most once per rate_limit_probe_minutes. See module docstring
    for the tier order (usage URL, then a minimal completion).
    """
    if llm_disabled():
        return False
    try:
        return _probe_rate_limit(db)
    except LLMDisabledError:
        logger.debug("Rate-limit probe skipped: the LLM provider is none")
        return False
    except Exception:
        logger.exception("Rate-limit probe crashed; leaving hold untouched")
        return False


def _active_hold_sources(db) -> list[tuple[str, str | None, str, str | None]]:
    """Every active hold the probe could act on, as (hold_until,
    provider_key, credential_slot, suffix); suffix is the literal stored key
    suffix (for the manual-flag and cadence lookups).

    The effective provider's primary chain comes first. Each held pair has
    its own cadence stamp, so a manual cap or a hold inside its window
    cannot starve the rest.
    """
    provider = get_effective_provider()
    primary_chain = _hold_chain(provider, 'primary')
    sources: list[tuple[str, str | None, str, str | None]] = []
    for suffix in primary_chain:
        hold_until = get_hold_until(db, suffix)
        if hold_is_active(hold_until):
            sources.append((hold_until, (provider if suffix is not None else None),
                            'primary', suffix))
            break
    for suffix in _provider_hold_suffixes(db):
        if suffix in primary_chain:
            continue
        hold_until = get_hold_until(db, suffix)
        if not hold_is_active(hold_until):
            continue
        held_provider, slot = _split_suffix(suffix)
        sources.append((hold_until, held_provider, slot, suffix))
    return sources


def _is_effective_primary(provider_key: str | None, credential_slot: str) -> bool:
    """True for the global provider's primary account, the only one the
    single llm_usage_url setting can describe."""
    return credential_slot == 'primary' and (
        provider_key is None or provider_key == get_effective_provider())


def _probe_due(db, suffix: str | None, minutes: int) -> bool:
    """True when this marker's own cadence window has elapsed."""
    last_probe_at = parse_iso_utc(db.get_setting(_probe_at_key(suffix)))
    return not (last_probe_at
                and (utc_now() - last_probe_at).total_seconds() < minutes * 60)


def _hold_cap(db, suffix: str | None) -> str | None:
    """The manual cap stored with suffix's hold, or None for an older hold or a failed read."""
    try:
        cap = db.get_setting(_hold_cap_key(suffix))
    except Exception:
        return None
    return cap if cap in MANUAL_CAPS else None


def _hold_is_manual(db, suffix: str | None) -> bool:
    """True when suffix's hold is a manual MinusPod cap (#747)."""
    try:
        return coerce_bool_setting(db.get_setting(_hold_manual_key(suffix)))
    except Exception:
        return False


def _probe_rate_limit(db) -> bool:
    minutes = get_rate_limit_probe_minutes(db)
    if minutes <= 0:
        return False
    for hold_until, provider_key, credential_slot, suffix in _active_hold_sources(db):
        # Never completion-probe a manual cap; it clears by time (see
        # HOLD_MANUAL_KEY). Skip to the next pair rather than ending the pass.
        if _hold_is_manual(db, suffix) or not _probe_due(db, suffix, minutes):
            continue
        db.set_setting(_probe_at_key(suffix), utc_now_iso())

        usage_url = get_llm_usage_url(db)
        if usage_url and _is_effective_primary(provider_key, credential_slot):
            result = _probe_usage_url(db, usage_url, hold_until, provider_key,
                                      credential_slot)
            if result is not None:
                return result

        return _probe_via_completion(db, provider_key, credential_slot)
    return False


def _streak_setting_key(prefix: str, provider_key: str, credential_slot: str) -> str:
    return f'{prefix}:{_slot_key(provider_key, credential_slot)}'


def count_unspecified_rate_limit(db, provider_key: str, credential_slot: str) -> int:
    """Record one 429 with no usable reset (one shared UPSERT, so workers cannot lose an increment); returns the count."""
    conn = db.get_connection()
    row = conn.execute(
        """INSERT INTO settings (key, value, is_default, updated_at)
           VALUES (?, '1', 0, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
           ON CONFLICT(key) DO UPDATE SET
             value = CASE WHEN strftime('%s', 'now') - strftime('%s', settings.updated_at) > ?
                          THEN '1' ELSE CAST(CAST(settings.value AS INTEGER) + 1 AS TEXT) END,
             updated_at = excluded.updated_at
           RETURNING value""",
        (_streak_setting_key(RATE_LIMIT_STREAK_KEY, provider_key, credential_slot), RATE_LIMIT_STREAK_STALE_SECONDS)).fetchone()
    if not db.in_settings_transaction():
        conn.commit()
    count = int(row['value'])
    if count == 1:
        db.set_setting(_streak_setting_key(RATE_LIMIT_STREAK_SINCE_KEY, provider_key, credential_slot), utc_now_iso())
    return count


def streak_age_seconds(db, provider_key: str, credential_slot: str) -> float:
    """Seconds since the current streak's first 429; 0 when unknown."""
    since = parse_iso_utc(db.get_setting(_streak_setting_key(RATE_LIMIT_STREAK_SINCE_KEY, provider_key, credential_slot)) or '')
    return max(0.0, (utc_now() - since).total_seconds()) if since else 0.0


def claim_streak_hold(db, provider_key: str, credential_slot: str) -> tuple[int, bool]:
    """Seconds to hold for a streak and whether this call began the hold.

    A 429 that lands inside a hold already claimed joins it; only a later hold doubles the cooldown.
    """
    until_key = _streak_setting_key(RATE_LIMIT_STREAK_UNTIL_KEY, provider_key, credential_slot)
    level_key = _streak_setting_key(RATE_LIMIT_STREAK_LEVEL_KEY, provider_key, credential_slot)
    cooldown = min(RATE_LIMIT_STREAK_COOLDOWN_SECONDS * 2 ** db.get_setting_int(level_key, 0),
                   RATE_LIMIT_STREAK_COOLDOWN_MAX_SECONDS)
    until = (utc_now() + timedelta(seconds=cooldown)).strftime(ISO_FORMAT)
    conn = db.get_connection()
    now_iso = utc_now_iso()
    # One statement per step so racing workers cannot both claim, or lose a level increment.
    claimed = conn.execute(
        """INSERT INTO settings (key, value, is_default, updated_at) VALUES (?, ?, 0, ?)
           ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
             WHERE settings.value <= ?
           RETURNING 1""", (until_key, until, now_iso, now_iso)).fetchone()
    if claimed:
        conn.execute(
            """INSERT INTO settings (key, value, is_default, updated_at) VALUES (?, '1', 0, ?)
               ON CONFLICT(key) DO UPDATE SET
                 value = CAST(CAST(settings.value AS INTEGER) + 1 AS TEXT), updated_at = excluded.updated_at""",
            (level_key, now_iso))
    held = conn.execute("SELECT value FROM settings WHERE key = ?", (until_key,)).fetchone()
    if not db.in_settings_transaction():
        conn.commit()
    if claimed:
        return cooldown, True
    remaining = (parse_iso_utc(held['value']) - utc_now()).total_seconds()
    return max(1, math.ceil(remaining)), False


def clear_rate_limit_streak(db, provider_key: str, credential_slot: str) -> None:
    """Drop the streak, its start, cooldown level and claimed hold; the read keeps the common case write-free."""
    keys = tuple(_streak_setting_key(prefix, provider_key, credential_slot) for prefix in (
        RATE_LIMIT_STREAK_KEY, RATE_LIMIT_STREAK_SINCE_KEY, RATE_LIMIT_STREAK_LEVEL_KEY,
        RATE_LIMIT_STREAK_UNTIL_KEY))
    present = db.get_connection().execute(
        "SELECT 1 FROM settings WHERE key IN (?, ?, ?, ?) LIMIT 1", keys).fetchone()
    if present:
        for key in keys:
            db.clear_setting(key)


def clear_all_rate_limit_streaks(db) -> None:
    conn = db.get_connection()
    conn.execute("DELETE FROM settings WHERE key LIKE 'rate_limit_429_%'")
    if not db.in_settings_transaction():
        conn.commit()
