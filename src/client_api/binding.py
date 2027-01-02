"""Which existing feed a device's follow binds to: the feed at the address it asked for, else one that serves the same audio."""
import re

from client_api.feed_add import FetchedFeed
from utils.source_guid import derived_guid

# A fetched feed joins a feed with this many of its latest episodes on the same audio link; a shorter feed needs all of them.
JOIN_MATCHES = 3
_SCHEME_HOST = re.compile(r'^([A-Za-z][A-Za-z0-9+.-]*)://([^/?#]*)')


def lookup_before_fetch(url: str, by_address: dict) -> dict | None:
    """The feed at the address, when the server already has it; no fetch is needed."""
    return by_address.get(derived_guid(url))


def bind_after_fetch(db, fetched: FetchedFeed) -> dict | None:
    """The feed at the fetched address or its permanent redirect, else None; a guid or moved-feed notice never binds a follow to another feed."""
    by_address = db.get_podcast_rows_by_addresses([fetched.url, fetched.canonical])
    return by_address.get(derived_guid(fetched.url)) or by_address.get(derived_guid(fetched.canonical))


def _same_link(url: str) -> str:
    """The link with scheme and host in lower case and no fragment; the path and the query string are kept as published."""
    url = url.split('#', 1)[0]
    found = _SCHEME_HOST.match(url)
    if found is None:
        return url
    userinfo, at, host = found.group(2).rpartition('@')
    return f'{found.group(1).lower()}://{userinfo}{at}{host.lower()}{url[found.end():]}'


def join_same_audio(db, fetched: FetchedFeed) -> dict | None:
    """The existing feed that serves the fetched feed's audio, else None.

    A feed qualifies when JOIN_MATCHES distinct audio links of the fetched feed's latest episodes are held by it, or every
    distinct link when the fetched feed has fewer. An administrator's feed is preferred, then the oldest. One indexed read, and a second for the
    qualifying feeds' rows.
    """
    raw = [url for url in fetched.enclosures if url and url.strip()]
    links = list(dict.fromkeys(_same_link(url) for url in raw))
    if not links:
        return None
    stored = db.get_podcast_ids_by_enclosures(list(dict.fromkeys([*raw, *links])))
    matched: dict[int, set[str]] = {}
    for url, podcast_ids in stored.items():
        for podcast_id in podcast_ids:
            matched.setdefault(podcast_id, set()).add(_same_link(url))
    needed = min(JOIN_MATCHES, len(links))
    qualifying = [pid for pid, seen in matched.items() if sum(link in seen for link in links) >= needed]
    if not qualifying:
        return None
    rows = db.get_podcast_rows_by_ids(qualifying).values()
    return min(rows, key=lambda r: (bool(r.get('device_added')), r.get('created_at') or '', r['id']), default=None)
