"""Shared text-similarity helpers for ad-pattern dedupe and merge.

Bands: `>= DUPLICATE_THRESHOLD` is a duplicate, `>= VARIANT_THRESHOLD` (and
below duplicate) is a variant, below that is distinct.
"""
from difflib import SequenceMatcher

from utils.shared_rules import canonicalize_for_dedupe  # noqa: F401

DUPLICATE_THRESHOLD = 0.95
VARIANT_THRESHOLD = 0.75


def similarity(a: str, b: str) -> float:
    """Compute the similarity ratio between two canonicalized strings."""
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()
