"""Shared settings helpers: setting views, clamping and phase rejection."""

import logging
from contextlib import contextmanager
import threading
from dataclasses import dataclass
from typing import Any
from collections.abc import Mapping
from config import (
    PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER, PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OLLAMA,
    PROVIDER_NONE, SYSTEMONE_PROVIDERS,
    SEGMENT_CATEGORIES,
)

logger = logging.getLogger('podcast.api')

# Every LLM provider the settings API accepts.
VALID_LLM_PROVIDERS = (
    PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER,
    PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OLLAMA, *SYSTEMONE_PROVIDERS,
    PROVIDER_NONE,
)

# Provider B payload keys accepted as aliases of the stored secondary_* keys
# (#806 rename: Primary/Secondary becomes Provider A/Provider B).
PROVIDER_B_ALIASES = {
    'providerBEnabled': 'secondaryProviderEnabled',
    'providerB': 'secondaryProvider',
    'providerBBaseUrl': 'secondaryProviderBaseUrl',
    'providerBApiKey': 'secondaryProviderApiKey',
    'providerBRequestsPerMin': 'secondaryProviderRequestsPerMin',
    'providerBRequestsPerDay': 'secondaryProviderRequestsPerDay',
    'providerBRequestsPerDayResetTimezone': 'secondaryProviderRequestsPerDayResetTimezone',
    'providerBTokensPerMin': 'secondaryProviderTokensPerMin',
}
SLOT_ALIASES = {'a': 'primary', 'b': 'secondary'}


@dataclass(frozen=True)
class SettingEntry:
    """Typed view of one row from db.get_all_settings().

    The producer returns ``{key: {'value': X, 'is_default': Y}}`` dicts for consumers outside
    this module (secrets_crypto, main_app, tests); the helpers here wrap them in
    ``SettingEntry`` for attribute access.
    """
    value: Any
    is_default: bool


def _settings_view(raw: Mapping[str, Any]) -> dict[str, SettingEntry]:
    """Wrap the raw get_all_settings() dict into a SettingEntry mapping, skipping
    malformed entries so a bad row cannot crash GET /settings."""
    view: dict[str, SettingEntry] = {}
    for key, info in raw.items():
        if not isinstance(info, Mapping):
            continue
        view[key] = SettingEntry(
            value=info.get('value'),
            is_default=bool(info.get('is_default', True)),
        )
    return view


def _setting_value(settings, key, default=None):
    """Extract value from the ``SettingEntry`` view built by _settings_view()."""
    entry = settings.get(key)
    if entry is None:
        return default
    return entry.value if entry.value is not None else default


def _setting_is_default(settings, key):
    """Check if a setting is still at its default value."""
    entry = settings.get(key)
    if entry is None:
        return True
    return entry.is_default


def _clamped_int(raw, default, lo, hi):
    """Parse ``raw`` as an int (falling back to ``default``) and clamp to [lo, hi]."""
    try:
        value = int(raw) if raw is not None else default
    except (TypeError, ValueError):
        value = default
    return max(lo, min(hi, value))


class _PhaseRejected(Exception):
    """A phase returned an error response; unwinds the settings transaction."""

    def __init__(self, response):
        super().__init__('settings phase rejected')
        self.response = response


def int_range_writes(data, fields, *, strict=False):
    """Validated (db key, int) writes for integer range fields, or an issue.

    Non-strict truncates floats and numeric strings; strict accepts only real ints (not bool)."""
    writes = []
    for payload_key, db_key, floor, ceiling in fields:
        if payload_key not in data:
            continue
        raw = data[payload_key]
        if strict and (isinstance(raw, bool) or not isinstance(raw, int)):
            return None, (f'{payload_key} must be an integer', 400)
        try:
            n = int(raw)
        except (TypeError, ValueError):
            return None, (f'{payload_key} must be an integer', 400)
        if n < floor or (ceiling is not None and n > ceiling):
            bound = f'between {floor} and {ceiling}' if ceiling is not None else f'at least {floor}'
            return None, (f'{payload_key} must be {bound}', 400)
        writes.append((db_key, n))
    return writes, None


def validate_community_sync_categories(value) -> tuple:
    """Validate a communitySyncCategories/categories payload list.

    Returns (categories, error_message); categories is None when error_message is set.
    Shared by the ad-detection PUT phase and /settings/community-sync PUT so both reject
    malformed input the same way.
    """
    if not isinstance(value, list):
        return None, 'communitySyncCategories must be a list'
    for cat in value:
        if cat not in SEGMENT_CATEGORIES:
            return None, f"communitySyncCategories: unknown category '{cat}'"
    # Dedupe while keeping SEGMENT_CATEGORIES order, so the stored JSON list
    # is deterministic regardless of client submission order.
    return [c for c in SEGMENT_CATEGORIES if c in value], None


# Post-commit ordering contract: caches are invalidated before holds lift, so
# a resumed queue reads the configuration the save just committed.
_POST_COMMIT_BUCKETS = ('side_effects', 'holds')
_deferred = threading.local()


def after_commit(fn, bucket: str = 'side_effects'):
    """Hold a phase side effect until the settings transaction commits.
    Runs inline when no transaction is open, so a directly called phase helper keeps its standalone behavior."""
    buckets = getattr(_deferred, 'buckets', None)
    if buckets is None:
        fn()
        return
    # Two phases queuing the same named hook in one save run it once; lambdas never match.
    if fn not in buckets[bucket]:
        buckets[bucket].append(fn)


@contextmanager
def post_commit_scope():
    """Collect deferred side effects for one settings save; always clears the scope."""
    buckets = {name: [] for name in _POST_COMMIT_BUCKETS}
    _deferred.buckets = buckets
    try:
        yield buckets
    finally:
        _deferred.buckets = None


def run_post_commit(buckets):
    """Writes are already durable here, so a failing side effect must not 500."""
    for name in _POST_COMMIT_BUCKETS:
        for fn in buckets[name]:
            try:
                fn()
            except Exception:
                logger.exception("Post-commit settings side effect failed")


def apply_feed_auth_enabled(db, enabled: bool) -> bool:
    """Turn Authenticated feeds on or off, minting the key when enabling without one; True when anything changed."""
    needs_key = enabled and not db.get_setting('feed_auth_key')
    if db.get_setting_bool('feed_auth_enabled', False) == enabled and not needs_key:
        return False  # clearing every feed's etag is costly, so a repeat write is a no-op
    if needs_key:
        from main_app.feed_auth import generate_feed_key  # lazy: avoids an import cycle at load
        db.set_setting('feed_auth_key', generate_feed_key(), is_default=False)
        logger.info("Generated feed auth key")
    value = 'true' if enabled else 'false'
    db.set_setting('feed_auth_enabled', value, is_default=False)
    db.bump_gpodder_change()
    # Clear conditional-GET validators so the refresher re-renders served feeds with the new state.
    after_commit(db.clear_all_podcast_etags)
    logger.info(f"Updated feed auth to: {value}")
    return True
