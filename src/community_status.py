"""Pattern server state for the status APIs; cached for 15 s and never raises."""
import logging
import threading
from datetime import timedelta

import community_client
import community_consent
import community_contract
import community_hold
import community_reachability
from utils.time import parse_iso_utc, utc_now
from utils.ttl_cache import TTLCache

logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS = 15
_cache = TTLCache(ttl_seconds=_CACHE_TTL_SECONDS)
_KEY = 'block'
# Short enough to show an outage within a page load, long enough to keep a viewed page at a few requests an hour.
FRESH_FOR = timedelta(minutes=5)
PROBE_TIMEOUT_S = 4
PROBE_WAIT_S = 5
_probe_lock = threading.Lock()


def int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _is_fresh(db) -> bool:
    checked = parse_iso_utc(db.get_setting(community_reachability.CHECKED_AT_KEY) or '')
    return checked is not None and timedelta(0) <= utc_now() - checked < FRESH_FOR


def _probe_due(db) -> bool:
    return (community_consent.is_receiving(db) and community_hold.active_hold(db)[0] is None
            and not _is_fresh(db))


def _run_probe(db, client, done: threading.Event) -> None:
    """Probe on the `adsieve-probe` thread, record the result, then free the lock; never raises."""
    try:
        server = community_consent.server_url(db)
        result = client.get_health_ready(server, timeout=PROBE_TIMEOUT_S)
        community_contract.record_health(db, result, server, 'ready')
        _cache.clear()
    except Exception as exc:  # noqa: BLE001 - a background probe must never take its thread down loudly
        logger.warning('pattern server probe failed: %s', type(exc).__name__)
    finally:
        _probe_lock.release()
        done.set()


def refresh_reachable(db, client=community_client) -> None:
    """Start a /health/ready probe when due and wait up to PROBE_WAIT_S; a slower one records when it ends. Never raises."""
    try:
        if not _probe_due(db) or not _probe_lock.acquire(blocking=False):
            return
        done = threading.Event()
        try:
            if not _probe_due(db):
                _probe_lock.release()
                return
            threading.Thread(target=_run_probe, args=(db, client, done), name='adsieve-probe', daemon=True).start()
        except Exception:
            _probe_lock.release()
            raise
        done.wait(PROBE_WAIT_S)
    except Exception as exc:  # noqa: BLE001 - a status read must never fail
        logger.warning('pattern server probe failed: %s', type(exc).__name__)


def _build(db) -> dict | None:
    consent = community_consent.get_consent(db)
    if not community_consent.is_receiving(db):
        return None
    until, since = community_hold.active_hold(db)
    return {
        'mode': consent,
        'reachable': {'1': True, '0': False}.get(db.get_setting(community_reachability.REACHABLE_KEY)),
        'reachableDetail': db.get_setting(community_reachability.DETAIL_KEY) or None,
        'checkedAt': db.get_setting(community_reachability.CHECKED_AT_KEY) or None,
        'lastSuccessAt': db.get_setting('community_sync_last_success_at') or None,
        'lastChanged': int_or_none(db.get_setting('community_sync_last_changed')),
        'holdUntil': until,
        'holdSince': since,
        'outboxCount': db.count_pending_outbox(),
        'contractCompatible': community_contract.contract_compatible(community_contract.stored_contract(db)),
        'writesPaused': community_contract.writes_paused(db),
    }


def status_block(db) -> dict | None:
    """The pattern server block, or None when consent is unset or neither."""
    cached = _cache.get(_KEY)
    if cached is not None:
        return cached[0]
    try:
        block = _build(db)
    except Exception as exc:  # noqa: BLE001 - a status read must never fail
        logger.warning('could not read pattern server state: %s', type(exc).__name__)
        return None
    _cache.set(_KEY, (block,))
    return block


def hold_summary(db) -> dict | None:
    """{holdUntil, holdSince} while the pattern server hold is active, else None."""
    block = status_block(db)
    if block is None or block['holdUntil'] is None:
        return None
    return {'holdUntil': block['holdUntil'], 'holdSince': block['holdSince']}


def reset_cache() -> None:
    _cache.clear()
