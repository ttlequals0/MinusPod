"""YouTube feed helpers: source preview, cookies, yt-dlp update, Data API key test."""
import difflib
import logging
import sqlite3
import subprocess

from flask import request

from api import api, error_response, get_database, get_storage, json_response, limiter, log_request
from api.episodes.core import _episode_base_json
from api.feeds import _public_feed_url, youtube_channel_json
from api.podcast_search import search_directory
from database.podcasts import ONEOFF_KIND, ONEOFFS_SLUG, is_oneoffs_feed
from utils.paths import ONEOFFS_ARTWORK_PATH
from utils.time import parse_iso_utc, utc_now
from youtube import cookies, discovery, settings as yt_settings, urls, watch, ytdlp

logger = logging.getLogger(__name__)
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
    data = request.get_json(silent=True)
    url = data.get('url') if isinstance(data, dict) else None
    source = urls.parse(url) if isinstance(url, str) else None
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
        'videoId': urls.video_id_of(url) if source.kind == 'playlist' else None,
        'rssMatches': _rss_matches(info.title),
    })


def _address_taken():
    return error_response(f'A feed already uses the address {ONEOFFS_SLUG}', 409)


def _create_oneoffs_feed(db, title) -> bool:
    """Create the one-offs feed with its settings and default artwork; False when another request won the race."""
    feed_url = _public_feed_url(ONEOFFS_SLUG, None)
    try:
        with db.transaction() as conn:
            db.create_podcast(ONEOFFS_SLUG, urls.canonical_source_url(ONEOFF_KIND, ONEOFFS_SLUG),
                              title or 'One-offs', feed_type='youtube', conn=conn)
            db.update_podcast(ONEOFFS_SLUG, conn=conn, youtube_source_kind=ONEOFF_KIND,
                              youtube_source_id=ONEOFFS_SLUG, only_expose_processed_episodes=1,
                              p20_channel_json=youtube_channel_json(feed_url))
    except sqlite3.IntegrityError:
        return False
    if ONEOFFS_ARTWORK_PATH.exists():
        get_storage().save_artwork(ONEOFFS_SLUG, ONEOFFS_ARTWORK_PATH.read_bytes(), 'image/png')
    return True


def _one_off_response(row, podcast, *, created=False, feed_created=False):
    body = {'created': created, 'feedSlug': ONEOFFS_SLUG, 'feedCreated': feed_created,
            'episode': _episode_base_json(row, slug=ONEOFFS_SLUG, is_youtube=True, storage=get_storage(),
                                          filters=podcast)}
    return json_response(body, 201 if created else 200)


@api.route('/youtube/one-offs', methods=['POST'])
@limiter.limit('20 per minute')
@log_request
def add_one_off():
    db = get_database()
    if not db.get_setting_bool('youtube_enabled', False):
        return json_response({'enabled': False, 'created': False, 'episode': None})
    data = request.get_json(silent=True)
    url = data.get('url') if isinstance(data, dict) else None
    video_id = urls.video_id_of(url) if isinstance(url, str) else None
    if video_id is None:
        return error_response('Not a single YouTube video link', 400)
    title = data.get('title', '')
    if not isinstance(title, str):
        return error_response('title must be a string', 400)
    podcast = db.get_podcast_row(ONEOFFS_SLUG)
    episode_id = discovery.video_episode_id(video_id)
    if podcast:
        if not is_oneoffs_feed(podcast):
            return _address_taken()
        existing = db.get_episode(ONEOFFS_SLUG, episode_id)
        if existing and (existing['status'] != 'discovered' or existing['sb_state'] is not None):
            return _one_off_response(existing, podcast)
    try:
        episode = discovery.fetch_one_off(db, video_id)
    except discovery.SourceNotFound as exc:
        return error_response(str(exc), 404)
    except discovery.VideoNotReady:
        return error_response('This video is live or upcoming. Add it after the stream has ended.', 409)
    except (discovery.DiscoveryError, ytdlp.YtDlpNotInstalled) as exc:
        return error_response(f'Could not look up that YouTube video: {exc}', 502)
    feed_created = podcast is None and _create_oneoffs_feed(db, title.strip())
    podcast = db.get_podcast_row(ONEOFFS_SLUG)
    if not is_oneoffs_feed(podcast):
        return _address_taken()
    now = utc_now()
    uploaded = parse_iso_utc(episode.get('published')) or now
    episode['published'] = now.isoformat()
    inserted = db.bulk_upsert_discovered_episodes(ONEOFFS_SLUG, [episode], match_title_and_date=False, insert_only=True)
    resolved = yt_settings.resolve_feed(db, podcast)
    watch.schedule_new_episode(db, ONEOFFS_SLUG, episode_id, resolved, uploaded, podcast)
    row = db.get_episode(ONEOFFS_SLUG, episode_id)
    if not row:
        return error_response('Could not save this episode', 500)
    from main_app.feeds import invalidate_feed_cache, rebuild_served_rss
    rebuild_served_rss(ONEOFFS_SLUG, podcast)
    invalidate_feed_cache()
    return _one_off_response(row, podcast, created=bool(inserted), feed_created=feed_created)


def youtube_search_response(query: str, fail, *, detail: bool = True):
    """The YouTube source search answer; `fail(message, status)` builds the caller's error response.

    detail: False keeps the lookup error's own text out of the message.
    """
    db = get_database()
    if not db.get_setting_bool('youtube_enabled', False):
        return json_response({'enabled': False, 'results': []})
    query = query.strip()
    if not query:
        return fail('Search query is required', 400)
    try:
        results = discovery.search_sources(db, query, discovery.SEARCH_LIMIT)
    except (discovery.DiscoveryError, ytdlp.YtDlpNotInstalled) as exc:
        return fail(f'Could not search YouTube: {exc}' if detail else 'Could not search YouTube', 502)
    return json_response({'enabled': True, 'results': results})


@api.route('/youtube/search', methods=['GET'])
@limiter.limit('20 per minute')
@log_request
def search_youtube_sources():
    return youtube_search_response(request.args.get('q') or '', error_response)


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
