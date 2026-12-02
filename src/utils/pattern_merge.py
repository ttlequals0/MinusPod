"""The one rule every pattern merge follows: rows of different sources are never combined."""
from utils.community_tags import PATTERN_SOURCE_COMMUNITY, PATTERN_SOURCE_LOCAL


def source_of(pattern: dict) -> str:
    return pattern.get('source') or PATTERN_SOURCE_LOCAL


def is_own(pattern: dict) -> bool:
    """The operator's own pattern: local or imported, anything but community."""
    return source_of(pattern) != PATTERN_SOURCE_COMMUNITY


def is_shareable(pattern: dict) -> bool:
    """Only patterns learned or created on this instance may be shared; imported and community rows may not."""
    return source_of(pattern) == PATTERN_SOURCE_LOCAL


def merge_refusal(*patterns: dict) -> str | None:
    """Why these rows cannot be merged, or None. A protected community row is still community."""
    if len({is_own(p) for p in patterns}) > 1:
        return 'Your own patterns and AdSieve patterns are never merged with each other.'
    return None


def split_origin(parent: dict) -> tuple[dict, dict]:
    """(fields for each split piece, fields to set on the split original).

    A community original keeps its pieces community and protects them and itself from sync;
    an own (local or imported) one gives pieces of its own source that inherit its protection.
    """
    if source_of(parent) == PATTERN_SOURCE_COMMUNITY:
        protect = {'protected_from_sync': 1}
        return {'source': PATTERN_SOURCE_COMMUNITY, **protect}, protect
    return {'source': source_of(parent),
            'protected_from_sync': parent.get('protected_from_sync') or 0}, {}
