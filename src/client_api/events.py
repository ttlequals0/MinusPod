"""Client route for the change feed."""
import base64
import binascii
import json

from flask import g, request

from api import get_database, json_response
from client_api import client
from client_api.auth import client_error
from client_api.limits import status_limit
from client_api.playback import POLL_IDLE, client_episodes
from database.client_events import PAGE_SIZE

OPEN_REQUEST_LIMIT = 50


def encode_cursor(event_id: int) -> str:
    return base64.urlsafe_b64encode(json.dumps([event_id]).encode()).decode().rstrip('=')


def decode_cursor(raw: str) -> int | None:
    try:
        [event_id] = json.loads(base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4)))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    return event_id if type(event_id) is int and event_id >= 0 else None


def _event_json(row: dict, episodes: dict) -> dict | None:
    """The Event of a stored row, or None when it is about an episode that no longer exists."""
    out = {'type': row['type'], 'at': row['at']}
    if row['episode_id'] is not None:
        episode = episodes.get((row['podcast_id'], row['episode_id']))
        if episode is None:
            return None
        out['episode'] = episode
    if row['type'] == 'version_changed':
        out.update(previousVersion=row['previous_version'], currentVersion=row['current_version'])
    if row['type'] == 'wrap_ready':
        out['year'] = row['year']
    return out


def _page(db, profile_id: int, rows: list[dict], cursor: int, more: bool, *, resync: bool = False) -> dict:
    """The EventPage body: each event's episode rendered once for the page, and pollAfter of the profile's requests."""
    keys = list(dict.fromkeys((r['podcast_id'], r['episode_id']) for r in rows if r['episode_id'] is not None))
    requested = db.open_requested_episode_keys(profile_id, OPEN_REQUEST_LIMIT)
    found = db.get_client_episodes_by_keys(list(dict.fromkeys([*keys, *requested])))
    rendered = client_episodes(db, list(found.values()), profile_id=profile_id, device=g.client_device)
    episodes = {key: out for key, out in zip(found, rendered, strict=True)}
    poll = min((episodes[key]['playback']['pollAfter'] for key in requested if key in episodes), default=POLL_IDLE)
    body = {'events': [event for event in (_event_json(r, episodes) for r in rows) if event is not None],
            'cursor': encode_cursor(cursor), 'more': more, 'pollAfter': poll}
    if resync:
        body['resync'] = True
    return body


@client.route('/events', methods=['GET'])
@status_limit
def get_events():
    db = get_database()
    profile_id = g.client_profile['id']
    raw = request.args.get('since')
    after = None
    if raw is not None:
        after = decode_cursor(raw)
        if after is None:
            return client_error('since is not a cursor this server returned', 400)
    head = db.client_events_head()
    if after is None:
        return json_response(_page(db, profile_id, [], head, False))
    if after > head or after < db.client_events_purged_id():
        return json_response(_page(db, profile_id, [], head, False, resync=True))
    rows = db.list_client_events(profile_id, after, head, PAGE_SIZE + 1)
    more = len(rows) > PAGE_SIZE
    page = rows[:PAGE_SIZE]
    return json_response(_page(db, profile_id, page, page[-1]['id'] if more else head, more))
