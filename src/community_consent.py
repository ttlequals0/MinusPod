"""Consent, instance identity and sync schedule for the AdSieve pattern server."""
import hashlib
import json
import secrets
from datetime import datetime, timedelta
from urllib.parse import urlsplit

from config import SETTING_CONSTRAINTS, resolve_community_sync_categories
from database.settings import registry_default
from secrets_crypto import is_available as crypto_available
from utils.community_tags import (
    CONSENT_CONTRIBUTE, CONSENT_NEITHER, CONSENT_RECEIVE, CONSENTS, PATTERN_SOURCE_COMMUNITY, SYNC_FREQUENCIES,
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
SERVER_URL_KEY = 'community_server_url'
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


def normalize_instance_id(value) -> str | None:
    """Lowercased 64-hex ID, or None when the value is not one."""
    return SETTING_CONSTRAINTS[INSTANCE_ID_KEY].payload_issue(INSTANCE_ID_KEY, value)[0]


def public_submitter_id(instance_id: str) -> str:
    return hashlib.sha256(instance_id.encode('ascii')).hexdigest()


def has_pattern_server_history(db) -> bool:
    """True when this instance already holds AdSieve patterns or has synced before."""
    if db.get_setting('community_sync_last_run'):
        return True
    return db.get_connection().execute(
        'SELECT 1 FROM ad_patterns WHERE source = ? LIMIT 1', (PATTERN_SOURCE_COMMUNITY,)).fetchone() is not None


def same_server(a: str, b: str) -> bool:
    """True when both URLs share scheme, host and port."""
    left, right = urlsplit(a), urlsplit(b)
    return (left.scheme, left.hostname, left.port) == (right.scheme, right.hostname, right.port)


def request_full_sync(db) -> None:
    db.set_setting(CURSOR_KEY, '0', is_default=False)
    db.set_setting(FULL_PENDING_KEY, '1', is_default=False)


def save_categories(db, categories: list[str]) -> None:
    """Store the accepted categories; adding one asks for a full sync so existing patterns are placed."""
    old = set(resolve_community_sync_categories(db.get_setting('community_sync_categories')))
    db.set_setting('community_sync_categories', json.dumps(categories), is_default=False)
    if set(categories) - old:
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
    db.set_setting(CONSENT_KEY, new, is_default=False)


def can_store_instance_id(db, consent: str | None, pasted: str | None) -> bool:
    """False when the change needs a stored ID and secret encryption is unavailable."""
    needs_write = pasted is not None or (consent == CONSENT_CONTRIBUTE and not db.get_secret(INSTANCE_ID_KEY))
    return crypto_available() or not needs_write


def store_instance_id(db, instance_id: str) -> None:
    set_or_clear_secret(db, INSTANCE_ID_KEY, instance_id)


def next_sync_at(frequency: str, slot: int, last_success: str | None, now: datetime | None = None) -> datetime:
    """First scheduled minute after the last success (or now): daily at slot % 1440, weekly at slot of the week (Monday UTC)."""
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


def sync_due_at(db, now: datetime) -> datetime:
    """When the next sync is due, never before now: a retry time, a first or full sync, else the schedule."""
    retry_at = parse_iso_utc(db.get_setting(RETRY_AT_KEY))
    if retry_at is not None:
        return max(retry_at, now)
    last_success = db.get_setting(LAST_SUCCESS_KEY) or None
    if last_success is None or db.get_setting(FULL_PENDING_KEY) == '1':
        return now
    return max(next_sync_at(sync_frequency(db), ensure_slot(db), last_success, now), now)


def next_sync_iso(db, now: datetime | None = None) -> str | None:
    """nextSyncAt for the API; None when the instance is not receiving."""
    if not is_receiving(db):
        return None
    return sync_due_at(db, now or utc_now()).strftime(ISO_FORMAT)
