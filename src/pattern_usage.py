"""Shared rule for a pattern that has gone unused, read by Pattern Cleanup and the share readiness check."""
from __future__ import annotations

from datetime import timedelta

from utils.time import parse_iso_utc, utc_now

UNUSED_DAYS_RANGE = (7, 3650)


def is_unused(pattern: dict, unused_days: int, now=None) -> bool:
    """True when the pattern is older than the window and has no match inside it.

    A pattern that never matched counts from its creation date.
    """
    cutoff = (now or utc_now()) - timedelta(days=unused_days)
    created = parse_iso_utc(pattern.get('created_at'))
    last = parse_iso_utc(pattern.get('last_matched_at'))
    return created is not None and created < cutoff and (last is None or last < cutoff)
