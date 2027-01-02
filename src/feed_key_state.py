"""Local changes to a cached served feed's key state, and markers for feeds cached before the marker existed."""
import logging
import re

from base_url import get_base_url
from culvert_urls import IMAGE_URL_LINK, map_feed_links
from database.podcasts import RECENTS_SLUG
from rss_parser import (
    _LEGACY_PROLOGUE_RE, _PROLOGUE_RE, extract_cached_base_url, with_render_marker,
)

logger = logging.getLogger('podcast.refresh')

STAMP_GATE = 'served_feed_render_marker_once'
_COVER = re.compile(r'(?P<head>.*/cover-minuspod)(?:-(?P<ver>[0-9a-f]{8}))?(?:-(?P<key>[0-9a-f]{64}))?\.jpg')
_QUERY_KEY = re.compile(r'(?:^|&|&amp;)key=([0-9a-f]{64})(?=&|$)')
_KEYED = re.compile(r'[?&;](?:amp;)?key=|-[0-9a-f]{64}\.jpg')


def _is_own_link(rest: str, slug: str | None = None) -> bool:
    """True for a path the renderer writes: an episode file or the feed's cover."""
    if slug is None:
        return rest.startswith('episodes/') or re.match(r'[^/]+/cover-minuspod', rest) is not None
    if slug == RECENTS_SLUG:
        return rest.startswith('episodes/') or rest.startswith(f'{RECENTS_SLUG}/cover-minuspod')
    return rest.startswith(f'episodes/{slug}/') or rest.startswith(f'{slug}/cover-minuspod')


def _link_key(url: str) -> str | None:
    """The global key in a link's query or cover path token."""
    path, _, query = url.partition('?')
    cover = _COVER.fullmatch(path)
    if cover and cover.group('key'):
        return cover.group('key')
    found = _QUERY_KEY.search(query)
    return found.group(1) if found else None


def _with_key(url: str, key: str | None) -> str:
    """The link set to a key state: the cover token as the renderer writes it, a ?key= query elsewhere."""
    path, _, query = url.partition('?')
    cover = _COVER.fullmatch(path)
    if cover:
        version = f'-{cover.group("ver")}' if cover.group('ver') else ''
        token = f'-{key}' if key else ''
        return f'{cover.group("head")}{version}{token}.jpg'
    return f'{path}?key={key}' if key else path


def has_keyed_links(rss: str) -> bool:
    """True when any link the renderer writes carries a key."""
    found = []
    map_feed_links(rss, lambda url: found.append(_KEYED.search(url) is not None) or url, IMAGE_URL_LINK)
    return any(found)


def rekey_cached_feed(cached_rss: str, key: str | None) -> str | None:
    """The cached feed with every server-written link set to this key state and its marker updated.

    None unless the cached feed has a prologue marker. Publisher text, CDATA and comments are never touched.
    """
    base = extract_cached_base_url(cached_rss)
    if base is None:
        return None
    prefix = base.rstrip('/') + '/'

    def change(url):
        return _with_key(url, key) if url.startswith(prefix) and _is_own_link(url[len(prefix):]) else url

    return with_render_marker(map_feed_links(cached_rss, change, IMAGE_URL_LINK), base, key)


def stamp_legacy_feed(slug: str, cached_rss: str, base: str) -> str | None:
    """A feed cached before the marker existed, with its marker added; None when its state cannot be read from its own links.

    Base and key state come only from links the renderer writes for this feed. A feed with no such link, or
    with links in more than one key state, stays unmarked and re-renders at its next allowed refresh.
    """
    if _PROLOGUE_RE.match(cached_rss) or not _LEGACY_PROLOGUE_RE.match(cached_rss):
        return None
    prefix = base.rstrip('/') + '/'
    keys, found = set(), []
    map_feed_links(cached_rss, lambda url: found.append(url) or url, IMAGE_URL_LINK)
    for url in found:
        if url.startswith(prefix) and _is_own_link(url[len(prefix):], slug):
            keys.add(_link_key(url))
    if len(keys) != 1:
        return None
    return with_render_marker(cached_rss, base, keys.pop())


def stamp_cached_feeds(db, storage) -> int:
    """One-shot: give each cached served feed from before the marker a marker. Returns how many were stamped."""
    conn = db.get_connection()
    if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (STAMP_GATE,)).fetchone():
        return 0
    base = get_base_url(db)
    stamped = 0
    for row in db.get_all_podcast_rows():
        slug = row['slug']
        try:
            if not (storage._podcast_path(slug) / 'modified-rss.xml').exists():
                continue
            with storage.rss_build_lock(slug, timeout=5):
                cached = storage.get_rss(slug)
                fixed = stamp_legacy_feed(slug, cached, base) if cached else None
                if fixed is not None:
                    storage.save_rss(slug, fixed)
                    stamped += 1
        except Exception as exc:
            logger.warning("[%s] cached feed marker not added: %s", slug, type(exc).__name__)
    conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (STAMP_GATE,))
    conn.commit()
    return stamped
