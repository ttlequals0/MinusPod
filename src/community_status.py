"""Pattern server state for the status APIs; cached for 15 s and never raises."""
import logging

import community_consent
import community_contract
import community_hold
from utils.time import utc_now_iso
from utils.ttl_cache import TTLCache

logger = logging.getLogger(__name__)

_CACHE_TTL_SECONDS = 15
_cache = TTLCache(ttl_seconds=_CACHE_TTL_SECONDS)
_KEY = 'block'


def int_or_none(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def note_reachable(db, reachable: bool, checked_at: str | None = None) -> None:
    db.set_setting('community_server_reachable', '1' if reachable else '0', is_default=False)
    db.set_setting('community_server_checked_at', checked_at or utc_now_iso(), is_default=False)


def _build(db) -> dict | None:
    consent = community_consent.get_consent(db)
    if not community_consent.is_receiving(db):
        return None
    until, since = community_hold.active_hold(db)
    return {
        'mode': consent,
        'reachable': {'1': True, '0': False}.get(db.get_setting('community_server_reachable')),
        'checkedAt': db.get_setting('community_server_checked_at') or None,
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
