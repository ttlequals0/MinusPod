"""Culvert slug hashes: the relay path carries HMAC(slug_key, slug), never the slug."""
import hashlib
import hmac
import logging
from collections.abc import Iterable

logger = logging.getLogger(__name__)

SLUG_HASH_LENGTH = 16
RECENTS_PATH = 'recents'  # the Recents feed path is fixed and is not hashed


def slug_hash(slug_key: str, slug: str) -> str:
    """First 16 hex characters of HMAC-SHA256 over the slug, keyed by the slug key."""
    digest = hmac.new(slug_key.encode('ascii'), slug.encode('utf-8'), hashlib.sha256).hexdigest()
    return digest[:SLUG_HASH_LENGTH]


def resolve_slug(slug_key: str, candidate: str, slugs: Iterable[str]) -> str | None:
    """The one slug whose hash equals candidate, or None for no match or a collision."""
    if not (isinstance(candidate, str) and candidate.isascii()):
        return None
    matches = [slug for slug in slugs if hmac.compare_digest(slug_hash(slug_key, slug), candidate)]
    if len(matches) > 1:
        logger.warning('Culvert slug hash collision: %d feeds share a hash, refusing them', len(matches))
        return None
    return matches[0] if matches else None


def resolve_feed_slug(db, slug_key: str, candidate: str) -> str | None:
    """resolve_slug over the instance's current feeds, read fresh so a hash is never stored."""
    slugs = [row['slug'] for row in db.get_all_podcast_rows() if row['slug'] != RECENTS_PATH]
    return resolve_slug(slug_key, candidate, slugs)
