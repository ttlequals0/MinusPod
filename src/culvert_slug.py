"""Culvert slug hashes: the relay path carries HMAC(slug_key, slug), never the slug."""
import hashlib
import hmac
import logging
import re
from functools import lru_cache

logger = logging.getLogger(__name__)

SLUG_HASH_LENGTH = 16
RECENTS_PATH = 'recents'  # the Recents feed path is fixed and is not hashed


@lru_cache(maxsize=4096)
def slug_hash(slug_key: str, slug: str) -> str:
    """First 16 hex characters of HMAC-SHA256 over the slug, keyed by the slug key."""
    digest = hmac.new(slug_key.encode('ascii'), slug.encode('utf-8'), hashlib.sha256).hexdigest()
    return digest[:SLUG_HASH_LENGTH]


def _only(matches: list[str]) -> str | None:
    if len(matches) > 1:
        logger.warning('Culvert slug hash collision: %d feeds share a hash, refusing them', len(matches))
        return None
    return matches[0] if matches else None


_HASH_RE = re.compile(r'[0-9a-f]{16}')


# (slug key, slugs, {hash: slugs}) for the one key in use; rebuilt when the key or the slug set differs.
_by_hash: tuple[str, frozenset, dict[str, list[str]]] | None = None


def resolve_feed_slug(db, slug_key: str, candidate: str) -> str | None:
    """The one current feed slug whose hash equals candidate; the slug list is read per call, the hashes only when it changes."""
    global _by_hash
    if not isinstance(candidate, str) or not _HASH_RE.fullmatch(candidate):
        return None
    slugs = frozenset(db.get_podcast_slugs()) - {RECENTS_PATH}
    cached = _by_hash
    if cached is None or cached[0] != slug_key or cached[1] != slugs:
        table: dict[str, list[str]] = {}
        for slug in slugs:
            table.setdefault(slug_hash(slug_key, slug), []).append(slug)
        cached = _by_hash = (slug_key, slugs, table)
    # Plain lookup is fine: full-length candidate, and the values are keyed HMACs of our own slugs.
    return _only(list(cached[2].get(candidate, ())))
