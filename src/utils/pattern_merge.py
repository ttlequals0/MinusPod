"""The one rule every pattern merge follows: rows of different sources are never combined."""
from utils.community_tags import PATTERN_SOURCE_COMMUNITY, PATTERN_SOURCE_LOCAL, PATTERN_SOURCE_SPONSORBLOCK


def source_of(pattern: dict) -> str:
    return pattern.get('source') or PATTERN_SOURCE_LOCAL


def is_own(pattern: dict) -> bool:
    """The operator's own pattern: local, imported or sponsorblock, anything but community."""
    return source_of(pattern) != PATTERN_SOURCE_COMMUNITY


def is_local_only(pattern: dict) -> bool:
    """A pattern that may never leave the instance: learned from SponsorBlock marks."""
    return source_of(pattern) == PATTERN_SOURCE_SPONSORBLOCK


def merge_refusal(*patterns: dict) -> str | None:
    """Why these rows cannot be merged, or None. A protected community row is still community."""
    if len({is_own(p) for p in patterns}) > 1:
        return 'Your own patterns and AdSieve patterns are never merged with each other.'
    return None


def merged_source(*patterns: dict, default: str = PATTERN_SOURCE_LOCAL) -> str:
    """The source a merge result carries: sponsorblock when any member has it (it is sticky), else default."""
    return PATTERN_SOURCE_SPONSORBLOCK if any(source_of(p) == PATTERN_SOURCE_SPONSORBLOCK for p in patterns) else default


def split_origin(parent: dict) -> tuple[dict, dict]:
    """(fields for each split piece, fields to set on the split original).

    A community original keeps its pieces community and protects them and itself from sync;
    an own (local, imported or sponsorblock) one gives pieces of its own source that inherit its protection.
    """
    if source_of(parent) == PATTERN_SOURCE_COMMUNITY:
        protect = {'protected_from_sync': 1}
        return {'source': PATTERN_SOURCE_COMMUNITY, **protect}, protect
    return {'source': source_of(parent),
            'protected_from_sync': parent.get('protected_from_sync') or 0}, {}
