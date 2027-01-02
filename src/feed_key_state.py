"""Local changes to a cached served feed's key state, and markers for feeds cached before the marker existed."""
import logging
import re
import time

from base_url import get_base_url
from culvert_urls import IMAGE_URL_LINK, LINK_ELEMENT, map_feed_links
from server_links import MAX_LINK, is_server_link, server_link_re
from rss_parser import (
    _LEGACY_PROLOGUE_RE, _PROLOGUE_RE, extract_cached_base_url, with_render_marker,
)

logger = logging.getLogger('podcast.refresh')

STAMP_GATE = 'served_feed_render_marker_once'
_COVER = re.compile(r'(?P<head>.*/cover-minuspod)(?:-(?P<ver>[0-9a-f]{8}))?(?:-(?P<key>[0-9a-f]{64}))?\.jpg')
_QUERY_KEY = re.compile(r'(?:^|&|&amp;)key=([0-9a-f]{64})(?=&|$)')
# Any run the server can serve as a slug or id (legacy slugs hold dots, capitals, unicode); never a URL delimiter.
# How many path segments of a prefix the server might be mounted under are tried when the base is unknown.
_MAX_PREFIX_SEGMENTS = 6
_SUBSCRIBER_TOKEN = re.compile(r'[0-9a-f]{16}\.[0-9a-f]{64}')


def _link_key(url: str) -> str | None:
    """The global key in a link's query or cover path token."""
    path, _, query = url.partition('?')
    cover = _COVER.fullmatch(path)
    if cover and cover.group('key'):
        return cover.group('key')
    found = _QUERY_KEY.search(query)
    return found.group(1) if found else None


def _carries_other_key(url: str, key: str | None) -> bool:
    """True when a link has a key (query or cover token) other than the requested key state."""
    path, _, query = url.partition('?')
    found = re.findall(r'(?:^|&|&amp;)key=([^&#]*)', query)
    token = re.search(r'-([0-9a-f]{64})\.jpg$', path)
    if token:
        found.append(token.group(1))
    return any(value != key for value in found)


def _slot_links(rss: str, direct: bool) -> list[str]:
    """Every link the renderer writes in a link slot; a direct feed's enclosures are publisher data and are left out."""
    found = []
    map_feed_links(rss, lambda url: found.append(url) or url, IMAGE_URL_LINK, direct=direct)
    return found


def keys_match(rss: str, base: str, key: str | None, direct: bool = False) -> bool:
    """True when no link under this base, in any slot, carries a key other than the requested key state."""
    prefix = base.rstrip('/') + '/'
    return not any(_carries_other_key(url, key) for url in _slot_links(rss, direct) if url.startswith(prefix))


def _with_key(url: str, key: str | None) -> str:
    """The link set to a key state: the cover token as the renderer writes it, a ?key= query elsewhere; all else is kept."""
    path, sep, query = url.partition('?')
    cover = _COVER.fullmatch(path)
    if cover:
        version = f'-{cover.group("ver")}' if cover.group('ver') else ''
        token = f'-{key}' if key else ''
        path = f'{cover.group("head")}{version}{token}.jpg'
    others = [part for part in re.split(r'&amp;|&', query) if part and not part.startswith('key=')]
    if key and not cover:
        others.append(f'key={key}')
    return path + ('?' + '&amp;'.join(others) if others else '')


def _shaped_like_a_server_link(url: str, slug: str) -> bool:
    """True when the path of a link, under any host and a short path prefix, is one of the shapes the renderer writes."""
    if len(url) > MAX_LINK:
        return False
    path = url.split('://', 1)[1] if '://' in url else url
    segments = path.split('/', _MAX_PREFIX_SEGMENTS + 1)[1:]  # drop the host; the last piece keeps the remainder
    pattern = server_link_re(slug)
    return any(pattern.fullmatch('/'.join(segments[start:])) for start in range(min(len(segments), _MAX_PREFIX_SEGMENTS + 1)))


def holds_key_shaped_link(rss: str, slug: str, direct: bool = False) -> bool:
    """True when a link slot holds a key on a server-shaped path under any host; a path that is not server-shaped never counts."""
    return any(_carries_other_key(url, None) and _shaped_like_a_server_link(url, slug) for url in _slot_links(rss, direct))


def subscriber_keys_in_links(rss: str, slug: str, bases, direct: bool = False) -> set[str]:
    """The subscriber-form keys (id.secret) on links that are exactly what the renderer writes for this feed under these bases."""
    found = _slot_links(rss, direct)
    prefixes = [base.rstrip('/') + '/' for base in bases if base]
    return {token for url in found if any(is_server_link(url, prefix, slug) for prefix in prefixes)
            for token in _SUBSCRIBER_TOKEN.findall(url)}


def _move_links(rss: str, slug: str, old_prefix: str, new_prefix: str, key, direct: bool = False) -> str:
    """Move every link the renderer writes for this feed from one base to another, setting its key state when key is not False.

    The keyed shapes are moved in their attribute and image slots; the feed's own unkeyed address only as a <link>.
    """
    def change(url):
        if not is_server_link(url, old_prefix, slug):
            return url
        moved = new_prefix + url[len(old_prefix):]
        return moved if key is False else _with_key(moved, key)

    changed = map_feed_links(rss, change, IMAGE_URL_LINK, direct=direct)
    if new_prefix != old_prefix:
        own = old_prefix + slug
        changed = map_feed_links(
            changed, lambda url: new_prefix + slug if url == own else url, LINK_ELEMENT, attribute_link=None)
    return changed


def rekey_cached_feed(cached_rss: str, key: str | None, slug: str, new_base: str | None = None,
                      direct: bool = False) -> str | None:
    """The cached feed moved to new_base (when given) and set to this key state in one pass, with its marker updated.

    Every link the renderer writes for this feed is changed; publisher text, CDATA, comments and any link that is
    not exactly one of those shapes never are. None unless the cached feed has a prologue marker, or when a link
    under the old or the new base still holds another key, so a feed is never marked with a state it does not have.
    """
    base = extract_cached_base_url(cached_rss)
    if base is None:
        return None
    target = (new_base or base).rstrip('/')
    changed = _move_links(cached_rss, slug, base.rstrip('/') + '/', target + '/', key, direct)
    if not (keys_match(changed, base, key, direct) and keys_match(changed, target, key, direct)):
        return None
    return with_render_marker(changed, target, key)


def repoint_feed_links(rss: str, slug: str, old_base: str, new_base: str, direct: bool = False) -> str:
    """The feed with its own links moved to the address a request arrived on; keys and every other link stay."""
    return _move_links(rss, slug, old_base.rstrip('/') + '/', new_base.rstrip('/') + '/', False, direct)


def stamp_legacy_feed(slug: str, cached_rss: str, base: str, direct: bool = False) -> str | None:
    """A feed cached before the marker existed, with its marker added; None when its state cannot be read safely.

    Base and key state come only from links that are exactly what the renderer writes for this feed under this
    base. They must all be in one key state. With no such link and nothing shaped like a server link under
    another base, there is nothing to mis-key and the feed is marked with no key. Anything else stays unmarked.
    """
    if _PROLOGUE_RE.match(cached_rss) or not _LEGACY_PROLOGUE_RE.match(cached_rss):
        return None
    prefix = base.rstrip('/') + '/'
    found = _slot_links(cached_rss, direct)
    keys = {_link_key(url) for url in found if is_server_link(url, prefix, slug)}
    if len(keys) > 1:
        return None
    if not keys and any('/episodes/' in url or '/cover-minuspod' in url for url in found):
        return None
    key = keys.pop() if keys else None
    return with_render_marker(cached_rss, base, key) if keys_match(cached_rss, base, key, direct) else None


def _server_link_prefix(url: str, slug: str) -> str | None:
    """The base address in front of a link shaped like a server link for this feed, under any host and a short prefix."""
    if len(url) > MAX_LINK:
        return None
    body = url.split('://', 1)[1] if '://' in url else url
    segments = body.split('/', _MAX_PREFIX_SEGMENTS + 1)
    pattern = server_link_re(slug)
    for start in range(1, min(len(segments), _MAX_PREFIX_SEGMENTS + 1) + 1):
        if pattern.fullmatch('/'.join(segments[start:])):
            return url[:len(url) - len('/'.join(segments[start:]))]
    return None


def stamp_former_base_feed(slug: str, cached_rss: str, stored_key: str | None, direct: bool = False) -> str | None:
    """A cache from before the marker, rendered under another base address, stamped with that base; None when unsure.

    Its server-shaped links must share one base and one key state, and that state must be no key (with the stored
    key nowhere in the document) or exactly the stored key, which a publisher cannot produce.
    """
    if _PROLOGUE_RE.match(cached_rss) or not _LEGACY_PROLOGUE_RE.match(cached_rss):
        return None
    found = _slot_links(cached_rss, direct)
    parts = [(_server_link_prefix(url, slug), url) for url in found]
    prefixes = {prefix for prefix, _ in parts if prefix}
    keys = {_link_key(url) for prefix, url in parts if prefix}
    if len(prefixes) != 1 or len(keys) != 1:
        return None
    prefix, key = prefixes.pop(), keys.pop()
    if key is None and stored_key and stored_key in cached_rss:
        return None
    if key is not None and key != stored_key:
        return None
    base = prefix.rstrip('/')
    return with_render_marker(cached_rss, base, key) if keys_match(cached_rss, base, key, direct) else None


def stamp_cached_feeds(db, storage, should_stop=lambda: False, budget_seconds: float = 120.0) -> tuple[int, bool]:
    """Give each cached served feed from before the marker a marker: (feeds stamped, whether every feed was settled).

    A feed is settled when it was stamped, was already marked, has no cache, or cannot be stamped safely. One that
    was skipped for a busy lock, an I/O error, the time budget or a stop request is retried on the next start, so
    the gate is set only when all are settled.
    """
    conn = db.get_connection()
    if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (STAMP_GATE,)).fetchone():
        return 0, True
    base = get_base_url(db)
    deadline = time.monotonic() + budget_seconds
    stamped, settled = 0, True
    for row in db.get_all_podcast_rows():
        slug = row['slug']
        if should_stop() or time.monotonic() > deadline:
            settled = False
            break
        try:
            if not (storage._podcast_path(slug) / 'modified-rss.xml').exists():
                continue
            with storage.rss_build_lock(slug, timeout=2):
                cached = storage.get_rss(slug)
                fixed = stamp_legacy_feed(slug, cached, base)  # a cache without a marker is standard if cached else None
                if fixed is not None:
                    storage.save_rss(slug, fixed)
                    stamped += 1
        except Exception as exc:
            settled = False
            logger.warning("[%s] cached feed marker not added: %s", slug, type(exc).__name__)
    if settled:
        conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (STAMP_GATE,))
        conn.commit()
    return stamped, settled
