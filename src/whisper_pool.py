"""Bounded admission for remote Whisper requests.

One pool per process. Active only when the operator turns
whisper_pool_enabled on and the backend is the remote API; inactive, every
method is a pass-through so callers need no branch of their own.
"""
import contextlib
import logging
import threading

from config import (
    WHISPER_BACKEND_API, WHISPER_POOL_MAX_EPISODES_RANGE,
    WHISPER_POOL_MAX_REQUESTS_RANGE, coerce_bool_setting,
)
from database.settings import registry_get_default
from utils.ttl_cache import TTLCache

logger = logging.getLogger('podcast.whisper_pool')

_SETTINGS_TTL_SECONDS = 5.0
_SETTINGS_CACHE_KEY = 'settings'

# What the reader falls back to when the settings read itself fails.
_FALLBACK_SETTINGS = {
    'enabled': False, 'backend': 'local', 'max_requests': 4, 'max_episodes': 1,
}

# True/False after the startup leader election (main_app/__init__.py), None where
# none ran (tests, scripts). Followers never start episodes, so one process holds
# every per-run state and every GPU model.
_is_leader: bool | None = None


def set_background_role(is_leader: bool) -> None:
    global _is_leader
    _is_leader = is_leader


def is_background_leader() -> bool:
    return _is_leader is True


def is_background_follower() -> bool:
    return _is_leader is False


def _pool_int(db, key: str, bounds: tuple[int, int]) -> int:
    """One clamped pool numeric: the stored value, else the registry default."""
    lo, hi = bounds
    return max(lo, min(hi, db.get_setting_int(key, registry_get_default(key))))


def _db_settings_reader():
    """Default reader: DB with a short TTL so worker threads do not hit
    SQLite on every chunk."""
    cache = TTLCache(ttl_seconds=_SETTINGS_TTL_SECONDS)
    lock = threading.Lock()

    def read():
        with lock:
            cached = cache.get(_SETTINGS_CACHE_KEY)
        if cached is not None:
            return dict(cached)
        value = dict(_FALLBACK_SETTINGS)
        try:
            from database import Database
            from database.settings import registry_default
            db = Database()
            value.update(
                enabled=coerce_bool_setting(db.get_setting('whisper_pool_enabled')),
                # whisper_backend is not a seeded row, so an install driven by
                # WHISPER_BACKEND alone has nothing stored to read.
                backend=db.get_setting('whisper_backend') or registry_default('whisper_backend'),
                max_requests=_pool_int(db, 'whisper_pool_max_requests',
                                       WHISPER_POOL_MAX_REQUESTS_RANGE),
                max_episodes=_pool_int(db, 'whisper_pool_max_episodes',
                                       WHISPER_POOL_MAX_EPISODES_RANGE),
            )
        except Exception as e:
            logger.warning(f"Could not read whisper pool settings: {e}")
        with lock:
            cache.set(_SETTINGS_CACHE_KEY, value)
        return dict(value)

    def invalidate():
        with lock:
            cache.delete(_SETTINGS_CACHE_KEY)

    read.invalidate = invalidate
    return read


class WhisperPool:
    def __init__(self, read_settings=None):
        self._read = read_settings or _db_settings_reader()
        self._lock = threading.Condition()
        self._settings = {}
        self._capacity = 0
        self._in_flight = 0
        self._transcribing = 0
        self.refresh()

    def refresh(self, force: bool = False) -> None:
        """Re-read settings; a shrink never revokes a held permit.

        force=True bypasses the reader's TTL cache so a just-written setting is visible at once.
        """
        if force:
            invalidate = getattr(self._read, 'invalidate', None)
            if invalidate is not None:
                invalidate()
        settings = self._read()
        with self._lock:
            self._settings = settings
            self._capacity = settings['max_requests'] if self._is_active(settings) else 0
            self._lock.notify_all()

    @staticmethod
    def _is_active(settings) -> bool:
        return bool(settings.get('enabled')) and settings.get('backend') == WHISPER_BACKEND_API

    @property
    def active(self) -> bool:
        return self._is_active(self._settings)

    @property
    def inactive_reason(self) -> str | None:
        if self.active:
            return None
        return 'local_backend' if self._settings.get('enabled') else 'disabled'

    @property
    def capacity(self) -> int:
        return self._capacity

    @property
    def max_episodes(self) -> int:
        # Deliberately not gated on the pool being active: the dispatcher uses
        # this bound for its queue admission either way, so a streaming JIT or
        # local run claims a slot exactly like a remote-pool run does.
        return max(1, int(self._settings.get('max_episodes', 1)))

    @contextlib.contextmanager
    def slot(self):
        """One in-flight request; pass-through while inactive. A permit
        taken while active is still released the same way after a toggle-off."""
        with self._lock:
            active = self._capacity > 0
            if active:
                while self._in_flight >= self._capacity and self._capacity > 0:
                    self._lock.wait()
                self._in_flight += 1
        try:
            yield
        finally:
            if active:
                with self._lock:
                    self._in_flight -= 1
                    self._lock.notify_all()

    @contextlib.contextmanager
    def transcribing(self):
        """Count an episode inside its transcription stage."""
        with self._lock:
            self._transcribing += 1
        try:
            yield
        finally:
            with self._lock:
                self._transcribing -= 1

    def chunk_workers(self, configured: int) -> int:
        """Per-episode chunk executor size. Every transcribing episode keeps
        one worker and the sum never exceeds capacity."""
        with self._lock:
            if self._capacity == 0:
                return configured
            share = self._capacity // max(1, self._transcribing)
            return max(1, min(configured, share))

    def snapshot(self) -> dict:
        with self._lock:
            settings = self._settings
            return {
                'enabled': bool(settings.get('enabled')),
                'backend': settings.get('backend'),
                'active': self._is_active(settings),
                'inactiveReason': self.inactive_reason,
                'capacity': self._capacity,
                'inFlight': self._in_flight,
                'transcribingEpisodes': self._transcribing,
                'maxEpisodes': {
                    'configured': settings.get('max_episodes', 1),
                    'effective': self.max_episodes,
                },
                'leader': is_background_leader(),
            }


_pool = None
_pool_lock = threading.Lock()


def get_pool() -> WhisperPool:
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = WhisperPool()
    return _pool
