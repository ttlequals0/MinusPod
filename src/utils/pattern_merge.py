"""The one rule every pattern merge follows: rows of different sources are never combined."""
from utils.community_tags import PATTERN_SOURCE_LOCAL


def source_of(pattern: dict) -> str:
    return pattern.get('source') or PATTERN_SOURCE_LOCAL


def is_local(pattern: dict) -> bool:
    return source_of(pattern) == PATTERN_SOURCE_LOCAL


def merge_refusal(*patterns: dict) -> str | None:
    """Why these rows cannot be merged, or None. A protected community row is still community."""
    if len({source_of(p) for p in patterns}) > 1:
        return 'Local and community patterns are never merged with each other.'
    return None
