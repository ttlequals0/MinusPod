"""Local changes to a cached served feed's key state, and markers for feeds cached before the marker existed."""
import functools
import logging
import re
import time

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
# Any run the server can serve as a slug or id (legacy slugs hold dots, capitals, unicode); never a URL delimiter.
_ID = r'[^/?#"\'<>&\s]+'
_KEY_QUERY = r'(?:\?key=[0-9a-f]{64})?'


@functools.cache
def _server_link_re(slug: str) -> re.Pattern:
    """The exact paths the renderer writes for a feed, after the base address: episode, transcript, chapters, artwork, cover.

    The recents feed lists episodes of every feed, so its episode paths take any slug.
    """
    own = _ID if slug == RECENTS_SLUG else re.escape(slug)
    return re.compile(
        rf'episodes/{own}/{_ID}(?:-v\d+)?\.mp3{_KEY_QUERY}'
        rf'|episodes/{own}/{_ID}\.vtt{_KEY_QUERY}'
        rf'|episodes/{own}/{_ID}/chapters\.json{_KEY_QUERY}'
        rf'|episodes/{own}/{_ID}/artwork{_KEY_QUERY}'
        rf'|{re.escape(slug)}/cover-minuspod(?:-[0-9a-f]{{8}})?(?:-[0-9a-f]{{64}})?\.jpg')


def _is_server_link(url: str, prefix: str, slug: str) -> bool:
    """True for a link that is exactly one of the shapes the renderer writes for this feed under this base."""
    return url.startswith(prefix) and _server_link_re(slug).fullmatch(url[len(prefix):]) is not None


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


def _keys_match(rss: str, base: str, key: str | None) -> bool:
    """True when no link under this base, in any slot, carries a key other than the requested key state."""
    prefix = base.rstrip('/') + '/'
    found = []
    map_feed_links(rss, lambda url: found.append(url) or url, IMAGE_URL_LINK)
    return not any(_carries_other_key(url, key) for url in found if url.startswith(prefix))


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


def rekey_cached_feed(cached_rss: str, key: str | None, slug: str) -> str | None:
    """The cached feed with every link the renderer writes for this feed set to this key state, and its marker updated.

    None unless the cached feed has a prologue marker. Publisher text, CDATA, comments and any link that is not
    exactly a shape the renderer writes are never touched.
    """
    base = extract_cached_base_url(cached_rss)
    if base is None:
        return None
    prefix = base.rstrip('/') + '/'
    changed = map_feed_links(
        cached_rss, lambda url: _with_key(url, key) if _is_server_link(url, prefix, slug) else url, IMAGE_URL_LINK)
    # A link the shapes did not recognize still holds another key: never mark the feed with a state it does not have.
    return with_render_marker(changed, base, key) if _keys_match(changed, base, key) else None


def stamp_legacy_feed(slug: str, cached_rss: str, base: str) -> str | None:
    """A feed cached before the marker existed, with its marker added; None when its state cannot be read safely.

    Base and key state come only from links that are exactly what the renderer writes for this feed under this
    base. They must all be in one key state. With no such link and nothing shaped like a server link under
    another base, there is nothing to mis-key and the feed is marked with no key. Anything else stays unmarked.
    """
    if _PROLOGUE_RE.match(cached_rss) or not _LEGACY_PROLOGUE_RE.match(cached_rss):
        return None
    prefix = base.rstrip('/') + '/'
    found = []
    map_feed_links(cached_rss, lambda url: found.append(url) or url, IMAGE_URL_LINK)
    keys = {_link_key(url) for url in found if _is_server_link(url, prefix, slug)}
    if len(keys) > 1:
        return None
    if not keys and any('/episodes/' in url or '/cover-minuspod' in url for url in found):
        return None
    key = keys.pop() if keys else None
    return with_render_marker(cached_rss, base, key) if _keys_match(cached_rss, base, key) else None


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
                fixed = stamp_legacy_feed(slug, cached, base) if cached else None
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
