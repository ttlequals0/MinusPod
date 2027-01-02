"""Charts for the client path: the top shows of the configured search provider, kept in process for an hour."""
import json
import logging
import threading
import time
from urllib.parse import quote, urlsplit

import requests

from api.podcast_search import DirectorySearchError, _get_podcast_index_credentials, _podcast_index_headers, resolve_search_provider
from client_api.publisher_data import clean_text, clean_url
from config import HTTP_MAX_REDIRECTS_API, HTTP_TIMEOUT_API, SEARCH_PROVIDER_ITUNES
from utils.safe_http import ResponseDeadlineError, ResponseTooLargeError, URLTrust, read_response_capped, safe_get
from utils.url import SSRFError

logger = logging.getLogger('podcast.client')

# The only hosts a chart is fetched from; the address is built here and never from a request value.
CHART_HOSTS = frozenset({'itunes.apple.com', 'api.podcastindex.org'})
_ITUNES_CHART_URL = 'https://itunes.apple.com/{country}/rss/toppodcasts/limit={limit}{genre}/json'
_ITUNES_LOOKUP_URL = 'https://itunes.apple.com/lookup?entity=podcast&id={ids}'
_PODCASTINDEX_TRENDING_URL = 'https://api.podcastindex.org/api/1.0/podcasts/trending?max={limit}{category}'

CHART_SIZE = 100
CACHE_SECONDS = 3600
CACHE_ENTRIES = 64
MAX_BODY_BYTES = 2 * 1024 * 1024
FETCH_DEADLINE_SECONDS = 20
DEFAULT_COUNTRY = 'us'
FAILED_MESSAGE = 'The chart provider did not answer'

class InvalidCategory(ValueError):
    """A category the configured provider has no chart for."""


_cache: dict[tuple, tuple[float, list[dict]]] = {}
_cache_lock = threading.Lock()


def _get_json(url: str, headers: dict):
    """The JSON body of a chart request; raises DirectorySearchError with a fixed message on any failure."""
    if urlsplit(url).hostname not in CHART_HOSTS:
        raise DirectorySearchError(FAILED_MESSAGE, 502)
    try:
        deadline = time.monotonic() + FETCH_DEADLINE_SECONDS
        response = safe_get(url, trust=URLTrust.FEED_CONTENT, timeout=HTTP_TIMEOUT_API, max_redirects=HTTP_MAX_REDIRECTS_API,
                            stream=True, headers=headers, deadline=deadline)
        try:
            response.raise_for_status()
            return json.loads(read_response_capped(response, MAX_BODY_BYTES, deadline=deadline))
        finally:
            response.close()
    except (SSRFError, requests.RequestException, ResponseDeadlineError, ResponseTooLargeError, ValueError) as exc:
        logger.warning("A chart request failed: %s", type(exc).__name__)
        raise DirectorySearchError(FAILED_MESSAGE, 502) from None


def _label(node) -> str:
    return node.get('label', '') if isinstance(node, dict) else ''


def _itunes_chart(category: str | None, country: str) -> list[dict]:
    if category and not category.isdecimal():
        raise InvalidCategory(category)
    headers = {'User-Agent': 'MinusPod/1.0'}
    genre = f'/genre={quote(category, safe="")}' if category else ''
    chart = _get_json(_ITUNES_CHART_URL.format(country=country, limit=CHART_SIZE, genre=genre), headers)
    entries = (chart.get('feed') or {}).get('entry') if isinstance(chart, dict) else None
    entries = [entries] if isinstance(entries, dict) else entries if isinstance(entries, list) else []
    ids = []
    for entry in entries:
        ident = (((entry.get('id') or {}).get('attributes') or {}).get('im:id')) if isinstance(entry, dict) else None
        if isinstance(ident, str) and ident.isdigit():
            ids.append(ident)
    if not ids:
        return []
    found = _get_json(_ITUNES_LOOKUP_URL.format(ids=','.join(ids)), headers)
    by_id = {str(r.get('collectionId')): r for r in (found.get('results') if isinstance(found, dict) else None) or []
             if isinstance(r, dict)}
    return [{'title': r.get('collectionName'), 'feedUrl': r.get('feedUrl'), 'author': r.get('artistName'),
             'description': r.get('primaryGenreName'), 'artworkUrl': r.get('artworkUrl600') or r.get('artworkUrl100')}
            for r in (by_id.get(i) for i in ids) if r]


def _podcastindex_chart(category: str | None) -> list[dict]:
    api_key, api_secret = _get_podcast_index_credentials()
    if not api_key or not api_secret:
        raise DirectorySearchError('PodcastIndex API credentials not configured', 503)
    cat = f'&cat={quote(category, safe="")}' if category else ''
    data = _get_json(_PODCASTINDEX_TRENDING_URL.format(limit=CHART_SIZE, category=cat),
                     _podcast_index_headers(api_key, api_secret))
    feeds = data.get('feeds') if isinstance(data, dict) else None
    return [{'title': f.get('title'), 'feedUrl': f.get('url'), 'author': f.get('author'),
             'description': f.get('description'), 'artworkUrl': f.get('artwork') or f.get('image')}
            for f in feeds or [] if isinstance(f, dict)]


def _clean(rows: list[dict]) -> list[dict]:
    """Rows a client can follow: a title and an http(s) feed address; every value is publisher data, capped."""
    out = []
    for row in rows:
        feed_url, title = clean_url(row.get('feedUrl')), clean_text(row.get('title'), 300)
        if feed_url and title:
            out.append({'title': title, 'feedUrl': feed_url, 'author': clean_text(row.get('author'), 300),
                        'description': clean_text(row.get('description')), 'artworkUrl': clean_url(row.get('artworkUrl'))})
    return out


def top_shows(category: str | None, country: str) -> list[dict]:
    """The chart of the configured provider for a category and country, from the hour cache when it is fresh.

    Raises DirectorySearchError with a fixed message when the provider fails or has no credentials.
    """
    provider = resolve_search_provider()
    key = (provider, category, country if provider == SEARCH_PROVIDER_ITUNES else None)
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(key)
        if cached and cached[0] > now:
            return cached[1]
    rows = _clean(_itunes_chart(category, country) if provider == SEARCH_PROVIDER_ITUNES else _podcastindex_chart(category))
    with _cache_lock:
        for stale in [k for k, (expires, _) in _cache.items() if expires <= now]:
            del _cache[stale]
        while len(_cache) >= CACHE_ENTRIES:
            del _cache[min(_cache, key=lambda k: _cache[k][0])]
        _cache[key] = (now + CACHE_SECONDS, rows)
    return rows


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()
