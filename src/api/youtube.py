"""YouTube feed helpers: source preview, cookies, yt-dlp update, Data API key test."""
import difflib
import logging
import sqlite3
import subprocess
from urllib.parse import parse_qs, urlparse

from flask import request

from api import api, error_response, get_database, get_storage, json_response, limiter, log_request
from api.episodes.core import _episode_base_json
from api.podcast_search import search_directory
from database.podcasts import ONEOFF_KIND, ONEOFFS_SLUG, is_oneoffs_feed
from utils.paths import RECENTS_ARTWORK_PATH
from utils.time import parse_iso_utc, utc_now
from youtube import cookies, discovery, settings as yt_settings, urls, watch, ytdlp

logger = logging.getLogger(__name__)
ONEOFFS_SOURCE_URL = f'youtube://oneoff/{ONEOFFS_SLUG}'
RSS_MATCH_LIMIT = 3
RSS_MATCH_THRESHOLD = 0.6
# Stable public channel id used only to exercise the key.
_KEY_PROBE_CHANNEL = 'UC_x5XG1OV2P6uZZ5FSM9Ttw'


def _rss_matches(title: str) -> list[dict]:
    try:
        results, _ = search_directory(title)
    except Exception as exc:
        logger.info(f"Directory lookup for YouTube preview skipped: {type(exc).__name__}")
        return []
    wanted = discovery.normalize_title(title)
    scored = []
    for r in results:
        score = difflib.SequenceMatcher(None, wanted, discovery.normalize_title(r.get('title', ''))).ratio()
        if score >= RSS_MATCH_THRESHOLD:
            scored.append((score, {'title': r.get('title', ''), 'feedUrl': r.get('feedUrl', ''),
                                   'artworkUrl': r.get('artworkUrl', '')}))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [m for _, m in scored[:RSS_MATCH_LIMIT]]


@api.route('/youtube/preview', methods=['POST'])
@limiter.limit('20 per minute')
@log_request
def preview_youtube_source():
    db = get_database()
    if not db.get_setting_bool('youtube_enabled', False):
        return json_response({'enabled': False, 'source': None, 'rssMatches': []})
    data = request.get_json(silent=True) or {}
    source = urls.parse(str(data.get('url') or ''))
    if source is None:
        return error_response('Not a YouTube playlist, channel or video URL', 400)
    try:
        info = discovery.resolve_source(db, source)
    except discovery.SourceNotFound as exc:
        return error_response(str(exc), 404)
    except (discovery.DiscoveryError, ytdlp.YtDlpNotInstalled) as exc:
        return error_response(f'Could not look up that YouTube source: {exc}', 502)
    canonical = urls.canonical_source_url(info.kind, info.id)
    existing = next((p['slug'] for p in db.get_podcast_feed_urls() if p['source_url'] == canonical), None)
    return json_response({
        'enabled': True,
        'source': {'kind': info.kind, 'id': info.id, 'title': info.title, 'description': info.description,
                   'author': info.author, 'artworkUrl': info.artwork_url, 'videoCount': info.video_count,
                   'alreadyAdded': existing},
        'rssMatches': _rss_matches(info.title),
    })


def _one_off_video_id(text: str) -> str | None:
    """Video id from a single-video link; a watch link carrying a playlist still names its video."""
    source = urls.parse(text)
    if source is not None and source.kind == 'video':
        return source.id
    parsed = urlparse(text.strip() if '://' in text else f'https://{text.strip()}')
    if (parsed.hostname or '').lower() not in urls._HOSTS:
        return None
    candidate = parse_qs(parsed.query).get('v', [''])[0]
    return candidate if urls.VIDEO_ID.match(candidate) else None


def _holds_oneoffs_address(podcast) -> bool:
    """True for the one-offs feed, including a row whose creator has not yet set its source kind."""
    return bool(podcast) and (is_oneoffs_feed(podcast) or podcast.get('source_url') == ONEOFFS_SOURCE_URL)


def _finish_oneoffs_setup(db) -> None:
    """Apply the one-offs settings and default artwork to a freshly created row."""
    db.update_podcast(ONEOFFS_SLUG, youtube_source_kind=ONEOFF_KIND, youtube_source_id=ONEOFFS_SLUG,
                      only_expose_processed_episodes=1, title_prefix_author=1)
    if RECENTS_ARTWORK_PATH.exists():
        get_storage().save_artwork(ONEOFFS_SLUG, RECENTS_ARTWORK_PATH.read_bytes(), 'image/png')


def _ensure_oneoffs_feed(db, title):
    """Create the one-offs feed on first use; returns (created, error_response)."""
    existing = db.get_podcast_by_slug(ONEOFFS_SLUG)
    if existing is None:
        try:
            db.create_podcast(ONEOFFS_SLUG, ONEOFFS_SOURCE_URL, title or 'One-offs', feed_type='youtube')
        except sqlite3.IntegrityError:
            existing = db.get_podcast_by_slug(ONEOFFS_SLUG)
        else:
            _finish_oneoffs_setup(db)
            return True, None
    if not _holds_oneoffs_address(existing):
        return False, error_response(f'A feed already uses the address {ONEOFFS_SLUG}', 409)
    return False, None


@api.route('/youtube/one-offs', methods=['POST'])
@limiter.limit('20 per minute')
@log_request
def add_one_off():
    db = get_database()
    if not db.get_setting_bool('youtube_enabled', False):
        return json_response({'enabled': False, 'created': False, 'episode': None})
    data = request.get_json(silent=True) or {}
    video_id = _one_off_video_id(str(data.get('url') or ''))
    if video_id is None:
        return error_response('Not a single YouTube video link', 400)
    title = data.get('title')
    title = title.strip() if isinstance(title, str) else None
    existing_feed = db.get_podcast_by_slug(ONEOFFS_SLUG)
    if existing_feed and not _holds_oneoffs_address(existing_feed):
        return error_response(f'A feed already uses the address {ONEOFFS_SLUG}', 409)
    try:
        episode = discovery.fetch_one_off(db, video_id)
    except discovery.SourceNotFound as exc:
        return error_response(str(exc), 404)
    except discovery.VideoNotReady:
        return error_response('This video is live or upcoming. Add it after the stream has ended.', 409)
    except (discovery.DiscoveryError, ytdlp.YtDlpNotInstalled) as exc:
        return error_response(f'Could not look up that YouTube video: {exc}', 502)
    feed_created, conflict = _ensure_oneoffs_feed(db, title)
    if conflict:
        return conflict
    podcast = db.get_podcast_by_slug(ONEOFFS_SLUG)
    before = db.get_episode(ONEOFFS_SLUG, episode['id'])
    prior = before['status'] if before else None
    db.bulk_upsert_discovered_episodes(ONEOFFS_SLUG, [episode])
    if before is None or (prior == 'discovered' and before.get('sb_state') is None):
        published = parse_iso_utc(episode.get('published')) or utc_now()
        resolved = yt_settings.resolve_feed(db, podcast)
        watch.schedule_new_episode(db, ONEOFFS_SLUG, episode['id'], resolved, published, podcast)
    from main_app.feeds import invalidate_feed_cache, rebuild_served_rss
    rebuild_served_rss(ONEOFFS_SLUG, podcast)
    invalidate_feed_cache()
    row = db.get_episode(ONEOFFS_SLUG, episode['id'])
    body = {'created': prior is None, 'feedSlug': ONEOFFS_SLUG, 'feedCreated': feed_created,
            'episode': _episode_base_json(row, slug=ONEOFFS_SLUG, is_youtube=True, storage=get_storage(),
                                          filters=podcast)}
    return json_response(body, 201 if prior is None else 200)


@api.route('/youtube/search', methods=['GET'])
@limiter.limit('20 per minute')
@log_request
def search_youtube_sources():
    if not get_database().get_setting_bool('youtube_enabled', False):
        return json_response({'enabled': False, 'results': []})
    query = (request.args.get('q') or '').strip()
    if not query:
        return error_response('Search query is required', 400)
    try:
        results = discovery.search_sources(get_database(), query, discovery.SEARCH_LIMIT)
    except (discovery.DiscoveryError, ytdlp.YtDlpNotInstalled) as exc:
        return error_response(f'Could not search YouTube: {exc}', 502)
    return json_response({'enabled': True, 'results': results})


@api.route('/youtube/test-key', methods=['POST'])
@limiter.limit('10 per minute')
@log_request
def test_youtube_key():
    db = get_database()
    data = request.get_json(silent=True) or {}
    key = str(data.get('apiKey') or '').strip() or yt_settings.api_key(db)
    if not key:
        return error_response('No API key to test', 400)
    try:
        # Same proxy as discovery, so the test fails where discovery would.
        body = discovery._api_get('channels', {'part': 'snippet', 'id': _KEY_PROBE_CHANNEL}, key,
                                  proxy=ytdlp.configured_proxy(db))
    except discovery.QuotaExceeded as exc:
        return error_response(str(exc), 400)
    except discovery.SourceNotFound:
        return error_response('YouTube accepted the key but the test channel was not found', 400)
    except discovery.DiscoveryError as exc:
        return error_response(f'YouTube rejected the request: {exc}', 400)
    items = body.get('items') or []
    return json_response({'ok': True, 'channelTitle': items[0]['snippet']['title'] if items else None})


@api.route('/youtube/cookies', methods=['POST'])
@log_request
def put_youtube_cookies():
    data = request.get_json(silent=True) or {}
    try:
        return json_response(cookies.save(get_storage(), str(data.get('cookies') or '')))
    except cookies.InvalidCookiesError as exc:
        return error_response(str(exc), 400)


@api.route('/youtube/cookies', methods=['DELETE'])
@log_request
def delete_youtube_cookies():
    storage = get_storage()
    cookies.clear(storage)
    return json_response(cookies.status(storage))


@api.route('/youtube/ytdlp/update', methods=['POST'])
@limiter.limit('6 per hour')
@log_request
def update_ytdlp_now():
    try:
        return json_response(ytdlp.update_binary(get_storage(), get_database()))
    except ytdlp.YtDlpNotInstalled as exc:
        return error_response(str(exc), 503)
    except subprocess.TimeoutExpired:
        return error_response('yt-dlp update timed out', 504)
