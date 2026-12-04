"""Pattern server state for the status APIs; cached for 15 s and never raises."""
import logging
import threading
from datetime import timedelta

import community_client
import community_consent
import community_contract
import community_hold
from utils.time import parse_iso_utc, utc_now, utc_now_iso
from utils.ttl_cache import TTLCache

logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS = 15
_cache = TTLCache(ttl_seconds=_CACHE_TTL_SECONDS)
_KEY = 'block'
REACHABLE_KEY = 'community_server_reachable'
CHECKED_KEY = 'community_server_checked_at'
DETAIL_KEY = 'community_server_reachable_detail'
# Short enough to show an outage within a page load, long enough to keep a viewed page at a few requests an hour.
FRESH_FOR = timedelta(minutes=5)
PROBE_TIMEOUT_S = 4
_probe_lock = threading.Lock()


def int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def note_reachable(db, reachable: bool, checked_at: str | None = None, detail: str | None = None) -> None:
    db.set_setting(REACHABLE_KEY, '1' if reachable else '0', is_default=False)
    db.set_setting(CHECKED_KEY, checked_at or utc_now_iso(), is_default=False)
    if detail and not reachable:
        db.set_setting(DETAIL_KEY, detail, is_default=False)
    else:
        db.clear_setting(DETAIL_KEY)


def _judge(result) -> tuple[bool, str | None]:
    """Reachable and healthy, or not with a short reason; a 429 means the server is up."""
    if result.status == 'rate_limited':
        return True, None
    if result.http_status is None:
        return False, result.detail or 'could not connect'
    if result.status != 'ok':
        return False, f'the server answered {result.http_status}'
    health = (result.body or {}).get('status')
    if health != 'healthy':
        return False, 'the server reports it is not healthy' if isinstance(health, str) else 'unexpected health response'
    return True, None


def _is_fresh(db) -> bool:
    checked = parse_iso_utc(db.get_setting(CHECKED_KEY) or '')
    return checked is not None and utc_now() - checked < FRESH_FOR


def refresh_reachable(db, client=community_client) -> None:
    """Probe the server's /health when the stored check is stale and consent allows; never raises."""
    try:
        if not community_consent.is_receiving(db) or _is_fresh(db):
            return
        if not _probe_lock.acquire(blocking=False):
            return
        try:
            if _is_fresh(db):
                return
            reachable, detail = _judge(client.get_health(community_consent.server_url(db), timeout=PROBE_TIMEOUT_S))
            note_reachable(db, reachable, detail=detail)
            _cache.clear()
        finally:
            _probe_lock.release()
    except Exception as exc:  # noqa: BLE001 - a status read must never fail
        logger.warning('pattern server probe failed: %s', type(exc).__name__)


def _build(db) -> dict | None:
    consent = community_consent.get_consent(db)
    if not community_consent.is_receiving(db):
        return None
    until, since = community_hold.active_hold(db)
    return {
        'mode': consent,
        'reachable': {'1': True, '0': False}.get(db.get_setting(REACHABLE_KEY)),
        'reachableDetail': db.get_setting(DETAIL_KEY) or None,
        'checkedAt': db.get_setting(CHECKED_KEY) or None,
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
