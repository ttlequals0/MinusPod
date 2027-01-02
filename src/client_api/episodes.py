"""Client routes for a show's episodes and the playback answer."""
from flask import request

from api import get_database, json_response
from client_api import client
from client_api.auth import client_error
from client_api.limits import library_limit, status_limit
from api.episodes.media import send_original
from client_api.playback import client_episodes
from utils.cursor import decode_cursor, encode_cursor

DEFAULT_PAGE = 50
MAX_PAGE = 200


def _unknown_show():
    return client_error('Feed not found', 404, 'unknown_show')


def page_limit(args) -> int | None:
    """The `limit` of a request, its default when absent, None when it is not a whole number in range."""
    raw = args.get('limit')
    if raw is None:
        return DEFAULT_PAGE
    return int(raw) if raw.isdecimal() and 1 <= int(raw) <= MAX_PAGE else None


def _after(raw: str) -> tuple[str, int] | None:
    """The (sort key, id) of the row a `cursor` follows, or None when it is not one this server returned."""
    parts = decode_cursor(raw, 2)
    return (parts[0], parts[1]) if parts and isinstance(parts[0], str) and type(parts[1]) is int else None


def paging(args) -> tuple:
    """(limit, after, error): the page asked for, or the 400 response as `error` when the limit or the cursor is malformed."""
    limit = page_limit(args)
    if limit is None:
        return None, None, client_error(f'limit must be a whole number from 1 to {MAX_PAGE}', 400)
    after = None
    if args.get('cursor') is not None:
        after = _after(args['cursor'])
        if after is None:
            return None, None, client_error('cursor is not one this server returned', 400)
    return limit, after, None


@client.route('/feeds/<slug>/episodes', methods=['GET'])
@library_limit
def list_feed_episodes(slug):
    db = get_database()
    podcast = db.get_podcast_row(slug)
    if podcast is None:
        return _unknown_show()
    limit, after, error = paging(request.args)
    if error is not None:
        return error
    rows = db.get_client_episode_page(podcast['id'], limit + 1, after)
    page = rows[:limit]
    episodes = client_episodes(db, page, podcasts={podcast['id']: podcast})
    cursor = encode_cursor(page[-1]['sort_key'], page[-1]['id']) if len(rows) > limit else None
    return json_response({'episodes': episodes, 'nextCursor': cursor})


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
    [result] = client_episodes(db, [episode], podcasts={podcast['id']: podcast})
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
