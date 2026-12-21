"""Strict contract version rule shared by the AdSieve and Culvert clients."""
import re

_VERSION_RE = re.compile(r'(\d{1,6})\.(\d{1,6})\.(\d{1,6})')


def version_compatible(server, pinned: str) -> bool | None:
    """True or False for a known server version; None when it is missing or malformed. A newer minor is additive."""
    theirs = _VERSION_RE.fullmatch(server) if isinstance(server, str) else None
    ours = _VERSION_RE.fullmatch(pinned)
    if theirs is None or ours is None:
        return None
    return int(theirs[1]) == int(ours[1]) and int(theirs[2]) >= int(ours[2])
