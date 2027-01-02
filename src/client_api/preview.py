"""The ShowPreview of a feed address: what a device sees before it follows."""
import calendar
import logging
import time

import requests
from flask import request

from api import get_database, json_response
from client_api import client
from client_api.auth import client_error
from client_api.binding import bind_after_fetch, lookup_before_fetch
from client_api.feed_add import (
    BLOCKED_ADDRESS, CATEGORY_TEXT, INTERNAL, INVALID_URL, NOT_A_FEED, TIMEOUT, UNREACHABLE, FeedAddError, FetchedFeed, check_feed_url,
)
from client_api.limits import search_limit
from client_api.playback import show_key
from client_api.publisher_data import clean_text, clean_url
from database.search import strip_html
from feed_problems import classify_exception
from rss_parser import RSSParser, _content_type_looks_like_feed
from user_agent import feed_user_agent
from utils.http import safe_url_for_log
from utils.safe_http import (
    DEVICE_ADDED_FEED, IncompleteResponseError, ResponseDeadlineError, ResponseTooLargeError, URLTrust, read_response_capped, safe_get,
)
from utils.source_guid import STATUS_PRIVATE, derived_guid, permanent_redirect_target, resolve_source_guid
from utils.url import SSRFError

logger = logging.getLogger('podcast.client')

PREVIEW_TIMEOUT_SECONDS = 10
PREVIEW_DEADLINE_SECONDS = 20
PREVIEW_MAX_REDIRECTS = 5
PREVIEW_MAX_BYTES = 5 * 1024 * 1024
EPISODE_COUNT = 20
SCAN_ENTRIES = 500


def previews(db, rows: list[dict]) -> list[dict]:
    """ShowPreview objects for cleaned rows (title, feedUrl, author, description, artworkUrl), in one lookup of the server's feeds."""
    by_address = db.get_podcast_rows_by_addresses([row['feedUrl'] for row in rows])
    out = []
    for row in rows:
        existing = lookup_before_fetch(row['feedUrl'], by_address)
        out.append({**row, 'showKey': preview_key(row['feedUrl'], existing), 'onServer': existing is not None})
    return out


def preview_key(url: str, existing: dict | None) -> str | None:
    """The key the server holds the feed under, else the key a follow of the address gets; None for an address judged private."""
    if existing is not None:
        return show_key(existing)
    return None if resolve_source_guid(url)[1] == STATUS_PRIVATE else derived_guid(url)


def _fetch_body(url: str) -> tuple[str, str | None]:
    """(feed text, the address after permanent redirects) of a checked address.

    Every hop is validated under the public-only tier. Nothing here touches the per-host breaker that feed refreshes share.
    Raises FeedAddError; its category is all a caller reports.
    """
    deadline = time.monotonic() + PREVIEW_DEADLINE_SECONDS
    try:
        response = safe_get(url, trust=URLTrust.FEED_CONTENT, timeout=PREVIEW_TIMEOUT_SECONDS, max_redirects=PREVIEW_MAX_REDIRECTS,
                            stream=True, headers={'User-Agent': feed_user_agent(DEVICE_ADDED_FEED)}, deadline=deadline)
        try:
            response.raise_for_status()
            if not _content_type_looks_like_feed(response.headers.get('Content-Type')):
                raise FeedAddError(NOT_A_FEED)
            body = read_response_capped(response, PREVIEW_MAX_BYTES, deadline=deadline)
            permanent = permanent_redirect_target(url, response.history, response.url)
        finally:
            response.close()
    except FeedAddError:
        raise
    except (ResponseTooLargeError, IncompleteResponseError):
        raise FeedAddError(NOT_A_FEED) from None
    except (SSRFError, requests.RequestException, ResponseDeadlineError) as exc:
        kind = classify_exception(exc)[0]
        raise FeedAddError({'timeout': TIMEOUT, 'blocked_address': BLOCKED_ADDRESS, 'insecure_redirect': BLOCKED_ADDRESS,
                            'invalid_url': INVALID_URL}.get(kind, UNREACHABLE)) from None
    return body.decode('utf-8', errors='replace'), permanent if permanent != url else None


def _recent_episodes(parser: RSSParser, parsed) -> list[dict]:
    """The newest EPISODE_COUNT items that carry audio, among the first SCAN_ENTRIES entries."""
    items = []
    for entry in parsed.entries[:SCAN_ENTRIES]:
        audio = next((e.get('href') for e in entry.get('enclosures', []) if 'audio' in e.get('type', '')), None)
        if not audio:
            continue
        stamp = entry.get('published_parsed')
        items.append({'episodeId': parser.generate_episode_id(audio, entry.get('id', '')),
                      'title': clean_text(entry.get('title'), 300) or '',
                      'publishedAt': calendar.timegm(stamp) * 1000 if stamp else None,
                      'durationSeconds': parser._parse_itunes_duration(entry.get('itunes_duration'))})
    items.sort(key=lambda item: item['publishedAt'] or 0, reverse=True)
    return items[:EPISODE_COUNT]


def preview_feed(db, url) -> dict:
    """The ShowPreview of a feed address, with nothing stored, queued or added. Raises FeedAddError."""
    url = check_feed_url(url)
    content, permanent = _fetch_body(url)
    parser = RSSParser()
    parsed = parser.parse_feed(content, source=safe_url_for_log(url))
    if not (parsed and parsed.feed and (parsed.feed.get('title') or parsed.entries)):
        raise FeedAddError(NOT_A_FEED)
    channel = parser.find_channel_element(content)
    fields = parser.resolve_channel_fields(content, parsed_feed=parsed, channel=channel)
    identity = parser.extract_source_identity(channel)
    guid, status = resolve_source_guid(url, permanent_url=permanent, moved_url=identity['moved_url'],
                                       declared=identity['declared_guid'], blocked=identity['blocked'],
                                       generator=identity['generator'])
    fetched = FetchedFeed(url, fields['title'], guid, status, guid or derived_guid(url), permanent or url)
    existing = bind_after_fetch(db, fetched)
    artwork = next((a for a in parser.extract_podcast_artwork_url(content, channel=channel) if clean_url(a)), None)
    return {
        'showKey': show_key(existing) if existing else (None if status == STATUS_PRIVATE else derived_guid(url)),
        'title': clean_text(fields['title'], 300) or '',
        'author': clean_text(fields['author'], 300),
        'description': clean_text(strip_html(fields['description'])),
        'artworkUrl': artwork,
        'feedUrl': url,
        'onServer': existing is not None,
        'episodes': _recent_episodes(parser, parsed),
    }


@client.route('/feeds/preview', methods=['POST'])
@search_limit
def preview_show():
    body = request.get_json(silent=True)
    source = body.get('sourceUrl') if isinstance(body, dict) else None
    if not isinstance(source, str):
        return client_error('sourceUrl must be a feed address', 400)
    try:
        return json_response(preview_feed(get_database(), source))
    except FeedAddError as exc:
        return client_error(exc.message, 400)
    except Exception as exc:
        logger.warning("A feed preview failed: %s", type(exc).__name__)
        return client_error(CATEGORY_TEXT[INTERNAL], 400)
