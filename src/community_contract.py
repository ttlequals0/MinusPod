"""AdSieve contract version check: pauses votes and submissions when the server's API version differs."""
import logging
import re
from datetime import timedelta

import community_client
import community_consent
from utils.community_tags import PINNED_CONTRACT_VERSION
from utils.time import parse_iso_utc, utc_now, utc_now_iso

logger = logging.getLogger(__name__)

CONTRACT_KEY = 'community_server_contract'
CHECKED_KEY = 'community_server_contract_checked_at'
REFRESH_AFTER = timedelta(hours=1)
REASON_MISMATCH = 'contract_mismatch'
_VERSION_RE = re.compile(r'(\d{1,6})\.(\d{1,6})\.(\d{1,6})')


def contract_compatible(server, pinned: str = PINNED_CONTRACT_VERSION) -> bool | None:
    """True or False for a known server version; None when it is missing or malformed. Minors break on 0.x."""
    theirs = _VERSION_RE.fullmatch(server) if isinstance(server, str) else None
    ours = _VERSION_RE.fullmatch(pinned)
    if theirs is None or ours is None:
        return None
    if theirs[1] != ours[1]:
        return False
    return theirs[1] != '0' or theirs[2] == ours[2]


def stored_contract(db) -> str | None:
    return db.get_setting(CONTRACT_KEY) or None


def writes_paused(db) -> bool:
    """True only for a definite mismatch; an unknown version never pauses."""
    return contract_compatible(stored_contract(db)) is False


def paused_view(db) -> dict | None:
    """The Settings notice: reason, the server's version and the one this build expects."""
    if not writes_paused(db):
        return None
    return {'reason': REASON_MISMATCH, 'server': stored_contract(db), 'pinned': PINNED_CONTRACT_VERSION}


def check_due(db) -> bool:
    checked = parse_iso_utc(db.get_setting(CHECKED_KEY) or '')
    return checked is None or utc_now() - checked >= REFRESH_AFTER


def refresh(db, client=community_client, *, force: bool = False) -> None:
    """Read /health at most once an hour; a failed read keeps the last known version. Never raises."""
    try:
        if not force and not check_due(db):
            return
        db.set_setting(CHECKED_KEY, utc_now_iso(), is_default=False)
        result = client.get_health(community_consent.server_url(db))
        if result.status != 'ok':
            return
        version = (result.body or {}).get('contract_version')
        if contract_compatible(version) is None:
            db.clear_setting(CONTRACT_KEY)
        else:
            db.set_setting(CONTRACT_KEY, version, is_default=False)
    except Exception as exc:  # noqa: BLE001 - a version check must never block a sync or a send
        logger.warning('contract check failed: %s', type(exc).__name__)
