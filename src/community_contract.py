"""AdSieve contract version check: pauses votes and submissions when the server's API major differs or its minor is older."""
import logging
import re
from datetime import timedelta

import community_client
import community_consent
import community_reachability
from utils.community_tags import PINNED_CONTRACT_VERSION
from utils.time import parse_iso_utc, utc_now, utc_now_iso

logger = logging.getLogger(__name__)

CONTRACT_KEY = community_consent.CONTRACT_KEY
CONTRACT_CHECKED_KEY = community_consent.CONTRACT_CHECKED_KEY
REFRESH_AFTER = timedelta(hours=1)
REASON_MISMATCH = 'contract_mismatch'
_VERSION_RE = re.compile(r'(\d{1,6})\.(\d{1,6})\.(\d{1,6})')


def contract_compatible(server, pinned: str = PINNED_CONTRACT_VERSION) -> bool | None:
    """True or False for a known server version; None when it is missing or malformed. A newer minor is additive."""
    theirs = _VERSION_RE.fullmatch(server) if isinstance(server, str) else None
    ours = _VERSION_RE.fullmatch(pinned)
    if theirs is None or ours is None:
        return None
    return int(theirs[1]) == int(ours[1]) and int(theirs[2]) >= int(ours[2])


def _read(db, key: str) -> str | None:
    """A stored value counts only when it was read from the current server (stored as `value server`)."""
    value, _, origin = (db.get_setting(key) or '').partition(' ')
    return value if value and origin == community_consent.server_url(db) else None


def _write(db, key: str, value: str, server: str | None) -> None:
    db.set_setting(key, f'{value} {server or community_consent.server_url(db)}', is_default=False)


def store_contract(db, version: str, server: str | None = None) -> None:
    _write(db, CONTRACT_KEY, version, server)


def store_checked(db, stamp: str, server: str | None = None) -> None:
    _write(db, CONTRACT_CHECKED_KEY, stamp, server)


def stored_contract(db) -> str | None:
    return _read(db, CONTRACT_KEY)


def server_supports(db, required: str) -> bool:
    """True when the server's reported contract version is known, same major, and at least `required`."""
    return contract_compatible(stored_contract(db), required) is True


def writes_paused(db) -> bool:
    """True only while contributing and the server's version is definitely incompatible; unknown never pauses."""
    return community_consent.is_contributing(db) and contract_compatible(stored_contract(db)) is False


def paused_view(db) -> dict | None:
    """The Settings notice: reason, the server's version and the one this build expects."""
    if not writes_paused(db):
        return None
    return {'reason': REASON_MISMATCH, 'server': stored_contract(db), 'pinned': PINNED_CONTRACT_VERSION}


def check_due(db) -> bool:
    checked = parse_iso_utc(_read(db, CONTRACT_CHECKED_KEY) or '')
    return checked is None or utc_now() - checked >= REFRESH_AFTER


def _store_facts(db, result, server: str) -> None:
    version = (result.body or {}).get('contract_version')
    with db.settings_transaction():
        if community_consent.server_url(db) != server:
            return
        store_checked(db, utc_now_iso(), server)
        if contract_compatible(version) is None:
            db.clear_setting(CONTRACT_KEY)
        else:
            store_contract(db, version, server)


def record_health(db, result, server: str) -> None:
    """Record a /health result: the contract facts on a 200, otherwise only a reachability failure."""
    if result.status == 'ok':
        _store_facts(db, result, server)
    else:
        community_reachability.note_liveness_failure(db, result, server)


def record_ready(db, result, server: str) -> None:
    """Record a /health/ready result: reachability always, the contract facts only when the server is ready."""
    if community_reachability.note_ready(db, result, server):
        _store_facts(db, result, server)


def refresh(db, client=community_client, *, force: bool = False) -> None:
    """Read /health at most once an hour; a failed read keeps the last known version. Never raises."""
    try:
        if not force and not check_due(db):
            return
        server = community_consent.server_url(db)
        store_checked(db, utc_now_iso(), server)
        record_health(db, client.get_health(server), server)
    except Exception as exc:  # noqa: BLE001 - a version check must never block a sync or a send
        logger.warning('contract check failed: %s', type(exc).__name__)
