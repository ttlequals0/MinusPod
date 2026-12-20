"""Pieces the gPodder and Audiobookshelf sync engines share."""
import fcntl
import os
from datetime import datetime, timezone

from community_hold import backoff_delay
from culvert_urls import remote_address
from database.settings import registry_bool, registry_current_value
from utils.constants import DEFAULT_FEED_KIND
from utils.paths import resolve_data_dir
from utils.time import iso_after, parse_iso_utc

FEED_KINDS = ('subscribed', 'youtube', 'local', 'recents')


class UrlReasonError(ValueError):
    """A server URL rejected with the client's reason text."""


def field_error(label: str, exc: ValueError) -> str:
    """Caller-side message: the field or key name followed by the validator's reason."""
    return f'{label}: {exc}' if isinstance(exc, UrlReasonError) else f'{label} {exc}'


def feed_kind(row: dict) -> str:
    return row.get('feed_type') or DEFAULT_FEED_KIND


def enabled_feed_kinds(db, switches: dict[str, str]) -> set[str]:
    """Feed kinds whose switch setting (kind to setting key) is on."""
    return {kind for kind, setting in switches.items() if registry_bool(db, setting)}


def set_text(db, key: str, value) -> None:
    db.set_setting(key, str(value), is_default=False)


def clear_if_set(db, *keys: str) -> None:
    for key in keys:
        if db.get_setting(key):
            db.clear_setting(key)


def text_setting(db, key: str) -> str | None:
    return db.get_setting(key) or None


def sync_state(enabled: bool, blocked: str | None, last_error: str | None, pending) -> str:
    """off, blocked, error, pending or idle; pending is a zero-argument callable, asked only when it matters."""
    if not enabled:
        return 'off'
    if blocked:
        return 'blocked'
    if last_error:
        return 'error'
    return 'pending' if pending() else 'idle'


def schedule_retry(db, prefix: str, error: str) -> None:
    """Count a failed pass, back the next attempt off and record the error."""
    attempts = db.get_setting_int(f'{prefix}_attempts') + 1
    set_text(db, f'{prefix}_attempts', attempts)
    set_text(db, f'{prefix}_next_attempt_at', iso_after(backoff_delay(attempts)))
    set_text(db, f'{prefix}_last_error', error)


def reset_retry(db, prefix: str) -> None:
    if db.get_setting_int(f'{prefix}_attempts'):
        set_text(db, f'{prefix}_attempts', 0)
    clear_if_set(db, f'{prefix}_next_attempt_at')


def retry_gate(snap, prefix: str, stopping, settings_unchanged: bool = True) -> bool | None:
    """False when a pass must not run yet, True when a retry is due, None when the caller decides.

    A stopping error holds the pass only while settings_unchanged."""
    next_attempt = parse_iso_utc(snap.rows.get(f'{prefix}_next_attempt_at') or None)
    if next_attempt:
        return datetime.now(timezone.utc) >= next_attempt
    if snap.rows.get(f'{prefix}_last_error') in stopping and settings_unchanged:
        return False
    return None


def run_exclusive(lock_name: str, run, busy):
    """Run `run()` under a non-blocking file lock in the data dir; `busy()` when another process holds it."""
    path = resolve_data_dir() / lock_name
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return busy()
        return run()
    finally:
        os.close(fd)


class SettingsSnapshot:
    """Settings rows read once, answering the get_setting calls the registry helpers make."""

    def __init__(self, rows: dict[str, str]):
        self.rows = rows

    def get_setting(self, key: str) -> str | None:
        return self.rows.get(key)

    def as_int(self, key: str) -> int:
        try:
            return int(float(self.rows.get(key) or 0))
        except ValueError:
            return 0

    def elapsed(self, key: str, seconds: float) -> bool:
        stamp = parse_iso_utc(self.rows.get(key) or None)
        return stamp is None or (datetime.now(timezone.utc) - stamp).total_seconds() >= seconds


ADDRESS_LOCAL = 'local'
ADDRESS_REMOTE = 'remote'
CULVERT_INACTIVE = 'culvert_inactive'


def pushes_remote(db, key: str) -> bool:
    """True when the integration's address setting asks for Culvert addresses."""
    return registry_current_value(db, key) == ADDRESS_REMOTE


def culvert_warning(db, key: str) -> str | None:
    """CULVERT_INACTIVE when the integration wants remote addresses and Culvert cannot supply them."""
    return CULVERT_INACTIVE if pushes_remote(db, key) and remote_address(db) is None else None


def wanted_remote(db, reader, key: str):
    """(missing, address): the Culvert address when the setting asks for one; missing when it does and none is usable.

    reader is db or a SettingsSnapshot read for this pass.
    """
    if not pushes_remote(reader, key):
        return False, None
    address = remote_address(db)
    return address is None, address


def slug_key_of(address) -> str | None:
    """The Culvert slug key of an address, None for a local one."""
    return address.slug_key if address else None
