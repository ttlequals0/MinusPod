"""Client routes for a show's episodes and the playback answer."""
import base64
import binascii
import json

from flask import g, request

from api import get_database, json_response
from client_api import client
from client_api.auth import client_error
from client_api.limits import library_limit, status_limit
from api.episodes.media import send_original
from client_api.playback import client_episodes

DEFAULT_PAGE = 50
MAX_PAGE = 200


def _unknown_show():
    return client_error('Feed not found', 404, 'unknown_show')


def _page_limit(args) -> int | None:
    raw = args.get('limit')
    if raw is None:
        return DEFAULT_PAGE
    return int(raw) if raw.isdecimal() and 1 <= int(raw) <= MAX_PAGE else None


def _encode_cursor(row: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps([row['sort_key'], row['id']]).encode()).decode().rstrip('=')


def _decode_cursor(raw: str) -> tuple[str, int] | None:
    try:
        sort_key, row_id = json.loads(base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4)))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    return (sort_key, row_id) if isinstance(sort_key, str) and type(row_id) is int else None


@client.route('/feeds/<slug>/episodes', methods=['GET'])
@library_limit
def list_feed_episodes(slug):
    db = get_database()
    podcast = db.get_podcast_row(slug)
    if podcast is None:
        return _unknown_show()
    limit = _page_limit(request.args)
    if limit is None:
        return client_error(f'limit must be a whole number from 1 to {MAX_PAGE}', 400)
    after = None
    if request.args.get('cursor') is not None:
        after = _decode_cursor(request.args['cursor'])
        if after is None:
            return client_error('cursor is not one this server returned', 400)
    rows = db.get_client_episode_page(podcast['id'], limit + 1, after)
    page = rows[:limit]
    episodes = client_episodes(db, page, profile_id=g.client_profile['id'], device=g.client_device,
                               podcasts={podcast['id']: podcast})
    return json_response({'episodes': episodes, 'nextCursor': _encode_cursor(page[-1]) if len(rows) > limit else None})


@client.route('/feeds/<slug>/episodes/<episode_id>/playback', methods=['GET'])
@status_limit
def get_playback(slug, episode_id):
    db = get_database()
    podcast = db.get_podcast_row(slug)
    if podcast is None:
        return _unknown_show()
    episode = db.get_client_episode(podcast['id'], episode_id)
    if episode is None:
        return client_error('Episode not found', 404, 'unknown_episode')
    [result] = client_episodes(db, [episode], profile_id=g.client_profile['id'], device=g.client_device,
                               podcasts={podcast['id']: podcast})
    return json_response(result)


@client.route('/feeds/<slug>/episodes/<episode_id>/original.mp3', methods=['GET'])
def get_original_audio(slug, episode_id):
    db = get_database()
    if db.get_podcast_row(slug) is None:
        return _unknown_show()
    episode = db.get_episode(slug, episode_id)
    if episode is None:
        return client_error('Episode not found', 404, 'unknown_episode')
    return send_original(slug, episode_id, episode,
                         fail=lambda message: client_error(message, 404, 'original_not_retained'))
