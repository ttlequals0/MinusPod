"""The one rule every pattern merge follows: rows of different sources are never combined."""


class CrossSourceMergeError(ValueError):
    """Raised when a merge would combine rows of different sources."""


def source_of(pattern: dict) -> str:
    return pattern.get('source') or 'local'


def merge_refusal(*patterns: dict) -> str | None:
    """Why these rows cannot be merged, or None. A protected community row is still community."""
    if len({source_of(p) for p in patterns}) > 1:
        return 'Local and community patterns are never merged with each other.'
    return None


def require_same_source(*patterns: dict) -> None:
    reason = merge_refusal(*patterns)
    if reason:
        raise CrossSourceMergeError(reason)
