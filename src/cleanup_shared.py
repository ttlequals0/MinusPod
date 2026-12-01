"""Limits, errors and small helpers shared by the pattern and sponsor halves of Pattern Cleanup."""
from database.settings import registry_get_default

PHASE = 'pattern_cleanup'
MIN_CONFIDENCE = 0.5
# A pattern or sponsor whose review is unusable this many times is parked until a forced run.
INVALID_LIMIT = 3
INVALID_PREFIX = 'invalid:'
MAX_TOKENS = 4096
MAX_REASONS = 5
MAX_REASON_CHARS = 200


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
