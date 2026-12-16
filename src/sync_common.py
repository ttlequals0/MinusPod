"""Pieces the gPodder and Audiobookshelf sync engines share."""
import fcntl
import os
from datetime import datetime, timezone

from database.settings import registry_bool
from utils.paths import resolve_data_dir
from utils.time import parse_iso_utc

FEED_KINDS = ('subscribed', 'youtube', 'local', 'recents')


class UrlReasonError(ValueError):
    """A server URL rejected with the client's reason text."""


def field_error(label: str, exc: ValueError) -> str:
    """Caller-side message: the field or key name followed by the validator's reason."""
    return f'{label}: {exc}' if isinstance(exc, UrlReasonError) else f'{label} {exc}'


def feed_kind(row: dict) -> str:
    return row.get('feed_type') or 'subscribed'


def enabled_feed_kinds(db, switches: dict[str, str]) -> set[str]:
    """Feed kinds whose switch setting (kind to setting key) is on."""
    return {kind for kind, setting in switches.items() if registry_bool(db, setting)}


def set_text(db, key: str, value) -> None:
    db.set_setting(key, str(value), is_default=False)


def clear_if_set(db, *keys: str) -> None:
    for key in keys:
        if db.get_setting(key):
            db.clear_setting(key)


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
