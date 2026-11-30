"""Shared text-similarity helpers for ad-pattern dedupe and merge.

One implementation shared by the community-pattern validator (CI + import
endpoint, which re-exports these names) and the runtime merge/clustering
paths (`pattern_service`, `api/patterns`).

Bands: `>= DUPLICATE_THRESHOLD` is a duplicate, `>= VARIANT_THRESHOLD` (and
below duplicate) is a variant, below that is distinct.
"""
import re
import unicodedata
from difflib import SequenceMatcher

from utils.community_tags import (
    CANONICAL_DAYS,
    CANONICAL_MONTHS,
    CANONICAL_RELATIVE_TIME,
    CANONICAL_STOPWORDS,
    DATE_REGEX,
    YEAR_REGEX,
)

DUPLICATE_THRESHOLD = 0.95
VARIANT_THRESHOLD = 0.75


def _is_english(language: str | None) -> bool:
    return not language or language.strip().lower().replace('_', '-').split('-')[0] == 'en'


def _keep_char(ch: str) -> bool:
    return ch.isalnum() or ch.isspace() or unicodedata.category(ch)[0] == 'M'


def canonicalize_for_dedupe(text: str, language: str | None = None) -> str:
    """Return the canonical form of `text` used for dedupe comparison only.

    NFKC + casefold, strip date/year tokens (before punctuation removal, or
    '12/31' becomes '12 31' and slips past), non-letter/digit/mark characters
    to space, collapse whitespace, trim. The English stopword, day, month and
    relative-time lists apply only when `language` is English or unknown.
    """
    if not text:
        return ''
    s = unicodedata.normalize('NFKC', text).casefold()
    s = DATE_REGEX.sub(' ', s)
    s = YEAR_REGEX.sub(' ', s)
    s = ''.join(ch if _keep_char(ch) else ' ' for ch in s)
    s = re.sub(r'\s+', ' ', s).strip()
    if not s or not _is_english(language):
        return s
    tokens = s.split(' ')
    drop = CANONICAL_STOPWORDS | CANONICAL_DAYS | CANONICAL_MONTHS | CANONICAL_RELATIVE_TIME
    kept = [t for t in tokens if t and t not in drop]
    return ' '.join(kept)


def similarity(a: str, b: str) -> float:
    """Compute the similarity ratio between two canonicalized strings."""
    if not a or not b:
        return 0.0
    return SequenceMatcher(None, a, b).ratio()
