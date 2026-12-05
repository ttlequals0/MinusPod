"""Limits, errors and small helpers shared by the pattern and sponsor halves of Pattern Cleanup."""
from database.settings import registry_get_default
from pattern_cleanup_hash import INVALID_MARKER
from utils.text import collapse_whitespace

PHASE = 'pattern_cleanup'
MIN_CONFIDENCE = 0.5
# A pattern or sponsor whose review is unusable this many times is parked until a forced run.
INVALID_LIMIT = 3
INVALID_PREFIX = 'invalid:'
MAX_TOKENS = 4096
MAX_REASONS = 5
MAX_REASON_CHARS = 200
ENABLED_SETTING = 'pattern_cleanup_enabled'
AUTO_APPLY_SETTING = 'pattern_cleanup_auto_apply_new'


def auto_apply_in_effect(db) -> bool:
    """Whether fixing new patterns automatically is on: the scheduled-cleanup switch and its own switch."""
    return (db.get_setting_bool(ENABLED_SETTING, default=False)
            and db.get_setting_bool(AUTO_APPLY_SETTING, default=False))


# Answers a newly learned pattern may waste on unusable reviews before it is left to normal cleanup.
AUTO_CLEANUP_ATTEMPTS = 3


class PatternCleanupCallError(Exception):
    """The review call returned no response."""


class SuggestionNotFoundError(LookupError):
    pass


class SuggestionStateError(Exception):
    """The suggestion's status or its pattern or sponsor does not allow the action."""


class SuggestionStaleError(SuggestionStateError):
    """The pattern or sponsor changed or is gone, so the suggestion was cleared instead of applied."""


def clamped_int(db, key: str, bounds: tuple[int, int]) -> int:
    lo, hi = bounds
    return max(lo, min(hi, db.get_setting_int(key, registry_get_default(key))))


def short(value) -> str | None:
    return value.strip()[:MAX_REASON_CHARS] if isinstance(value, str) and value.strip() else None


def next_invalid_marker(prior: str | None) -> str:
    """The stamp after one more unusable review; INVALID_MARKER once INVALID_LIMIT is reached."""
    prior = prior or ''
    tail = prior[len(INVALID_PREFIX):] if prior.startswith(INVALID_PREFIX) else ''
    count = int(tail) + 1 if tail.isdigit() else 1
    return INVALID_MARKER if count >= INVALID_LIMIT else f'{INVALID_PREFIX}{count}'


def norm_name(text: str | None) -> str:
    """Lowercase, whitespace-collapsed form for comparing names and aliases."""
    return collapse_whitespace(text).lower()
