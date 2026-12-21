"""Consent, instance identity and sync schedule for the AdSieve pattern server."""
import hashlib
import json
import secrets
from datetime import datetime, timedelta
from typing import NamedTuple

from config import SETTING_CONSTRAINTS, resolve_community_sync_categories
from database.settings import registry_default
from secrets_crypto import is_available as crypto_available
from utils.community_tags import (
    CONSENT_CONTRIBUTE, CONSENT_NEITHER, CONSENT_RECEIVE, CONSENTS, PATTERN_SOURCE_COMMUNITY, SERVER_CHANGED_KEY,
    SERVER_URL_KEY, SYNC_FREQUENCIES, server_origin,
)
from utils.secret_writes import set_or_clear_secret
from utils.time import ISO_FORMAT, parse_iso_utc, utc_now

CONSENT_KEY = 'community_consent'
INSTANCE_ID_KEY = 'community_instance_id'
CURSOR_KEY = 'community_sync_cursor'
FULL_PENDING_KEY = 'community_sync_full_pending'
SLOT_KEY = 'community_sync_slot'
RETRY_AT_KEY = 'community_sync_retry_at'
LAST_SUCCESS_KEY = 'community_sync_last_success_at'
FREQUENCY_KEY = 'community_sync_frequency'
CONTRACT_KEY = 'community_server_contract'
CONTRACT_CHECKED_KEY = 'community_server_contract_checked_at'
REACHABLE_KEY = 'community_server_reachable'
REACHABLE_CHECKED_KEY = 'community_server_checked_at'
REACHABLE_DETAIL_KEY = 'community_server_reachable_detail'
SLOTS_PER_WEEK = 10080
MINUTES_PER_DAY = 1440


def get_consent(db) -> str | None:
    """neither, receive, contribute, or None when the operator has not answered."""
    value = db.get_setting(CONSENT_KEY)
    return value if value in CONSENTS else None


def is_receiving(db) -> bool:
    return get_consent(db) in (CONSENT_RECEIVE, CONSENT_CONTRIBUTE)


def is_contributing(db) -> bool:
    return get_consent(db) == CONSENT_CONTRIBUTE


def server_url(db) -> str:
    return db.get_setting(SERVER_URL_KEY) or registry_default(SERVER_URL_KEY)


def sync_frequency(db) -> str:
    value = db.get_setting(FREQUENCY_KEY)
    return value if value in SYNC_FREQUENCIES else registry_default(FREQUENCY_KEY)


def ensure_slot(db) -> int:
    """The instance's minute-of-week slot; a missing or out-of-range one is replaced."""
    raw = db.get_setting(SLOT_KEY)
    if SETTING_CONSTRAINTS[SLOT_KEY].stored_valid(raw):
        return int(raw)
    slot = secrets.randbelow(SLOTS_PER_WEEK)
    db.set_setting(SLOT_KEY, str(slot), is_default=False)
    return slot


def public_submitter_id(instance_id: str) -> str:
    return hashlib.sha256(instance_id.encode('ascii')).hexdigest()


def has_pattern_server_history(db) -> bool:
    """True when this instance already holds AdSieve patterns or has synced before."""
    if db.get_setting('community_sync_last_run'):
        return True
    return db.get_connection().execute(
        'SELECT 1 FROM ad_patterns WHERE source = ? LIMIT 1', (PATTERN_SOURCE_COMMUNITY,)).fetchone() is not None


def same_server(a: str, b: str) -> bool:
    """True when both URLs share scheme, host and effective port."""
    return server_origin(a) == server_origin(b)


def request_full_sync(db) -> None:
    db.set_setting(CURSOR_KEY, '0', is_default=False)
    db.set_setting(FULL_PENDING_KEY, '1', is_default=False)


def save_server_url(db, url: str | None) -> None:
    """Save the server URL (None restores the default) and reset the state that belongs to its catalog."""
    with db.settings_transaction():
        old = server_url(db)
        new = url or registry_default(SERVER_URL_KEY)
        if new != old:
            if not same_server(new, old):
                db.discard_pending_outbox()
                db.set_setting(SERVER_CHANGED_KEY, '1', is_default=False)
                for key in (RETRY_AT_KEY, 'community_server_hold_until', 'community_server_hold_since',
                            'community_sync_failures', 'community_sync_rejected', 'community_sync_rejected_rules'):
                    db.clear_setting(key)
                # The old identity must not follow a new host; the next opt-in mints a fresh ID.
                db.clear_secret(INSTANCE_ID_KEY)
                if get_consent(db) == CONSENT_CONTRIBUTE:
                    apply_consent(db, CONSENT_RECEIVE)
            request_full_sync(db)
            for key in ('community_ad_scopes_version', CONTRACT_KEY, CONTRACT_CHECKED_KEY,
                        REACHABLE_KEY, REACHABLE_CHECKED_KEY, REACHABLE_DETAIL_KEY):
                db.clear_setting(key)
        if url:
            db.set_setting(SERVER_URL_KEY, url, is_default=False)
        else:
            db.clear_setting(SERVER_URL_KEY)


def save_categories(db, categories: list[str]) -> None:
    """Recheck unchanged patterns at the next sync whenever the accepted categories change."""
    old = set(resolve_community_sync_categories(db.get_setting('community_sync_categories')))
    db.set_setting('community_sync_categories', json.dumps(categories), is_default=False)
    if set(categories) != old:
        db.set_setting(FULL_PENDING_KEY, '1', is_default=False)


def apply_consent(db, new: str) -> None:
    """Switch consent and run the transition effects; raises SecretWriteRejected when an ID cannot be stored."""
    if new not in CONSENTS:
        raise ValueError(f'unknown consent {new!r}')
    old = get_consent(db)
    if new == CONSENT_CONTRIBUTE and not db.get_secret(INSTANCE_ID_KEY):
        set_or_clear_secret(db, INSTANCE_ID_KEY, secrets.token_hex(32))
    if old == CONSENT_CONTRIBUTE and new != CONSENT_CONTRIBUTE:
        db.discard_pending_outbox()
    if new in (CONSENT_RECEIVE, CONSENT_CONTRIBUTE) and old in (None, CONSENT_NEITHER):
        request_full_sync(db)
        ensure_slot(db)
    if (old == CONSENT_CONTRIBUTE) != (new == CONSENT_CONTRIBUTE):
        db.clear_setting(CONTRACT_KEY)
        db.clear_setting(CONTRACT_CHECKED_KEY)
    db.set_setting(CONSENT_KEY, new, is_default=False)


def can_store_instance_id(db, consent: str | None, pasted: str | None) -> bool:
    """False when the change needs a stored ID and secret encryption is unavailable."""
    needs_write = pasted is not None or (consent == CONSENT_CONTRIBUTE and not db.get_secret(INSTANCE_ID_KEY))
    return crypto_available() or not needs_write


def store_instance_id(db, instance_id: str) -> None:
    set_or_clear_secret(db, INSTANCE_ID_KEY, instance_id)


def next_sync_at(frequency: str, slot: int, last_success: str | None, now: datetime | None = None) -> datetime:
    """First slot minute after the last success (or now): daily at slot % 1440, weekly from Monday UTC."""
    now = now or utc_now()
    base = parse_iso_utc(last_success) or now
    midnight = base.replace(hour=0, minute=0, second=0, microsecond=0)
    if frequency == 'weekly':
        start = midnight - timedelta(days=midnight.weekday())
        candidate, step = start + timedelta(minutes=slot % SLOTS_PER_WEEK), timedelta(days=7)
    else:
        candidate, step = midnight + timedelta(minutes=slot % MINUTES_PER_DAY), timedelta(days=1)
    while candidate <= base:
        candidate += step
    return candidate


class SyncDue(NamedTuple):
    at: datetime  # when the next sync is due, never before now
    held: bool  # waiting for a retry time that has not come


def sync_due(db, now: datetime) -> SyncDue:
    """When the next sync is due: a retry time, now for a first or full sync, else the schedule."""
    retry_at = parse_iso_utc(db.get_setting(RETRY_AT_KEY))
    if retry_at is not None:
        return SyncDue(max(retry_at, now), retry_at > now)
    last_success = db.get_setting(LAST_SUCCESS_KEY) or None
    if last_success is None or db.get_setting(FULL_PENDING_KEY) == '1':
        return SyncDue(now, False)
    return SyncDue(max(next_sync_at(sync_frequency(db), ensure_slot(db), last_success, now), now), False)


def next_sync_iso(db, now: datetime | None = None) -> str | None:
    """nextSyncAt for the API; None when the instance is not receiving."""
    if not is_receiving(db):
        return None
    return sync_due(db, now or utc_now()).at.strftime(ISO_FORMAT)
