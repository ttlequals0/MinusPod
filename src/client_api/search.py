"""Client routes that search the profile's library: the person search and the episode and transcript search."""
from flask import g, request

from api import get_database, json_response
from client_api import client
from client_api.auth import client_error
from client_api.episodes import MAX_PAGE, _after, _page_limit
from client_api.limits import search_limit
from client_api.playback import client_episodes
from utils.cursor import encode_cursor
from utils.podcasting_fields import item_persons

# Episodes with a person tag that one request reads, newest first.
PERSON_SCAN_LIMIT = 500
MAX_NAME_LENGTH = 200
MAX_HREF_LENGTH = 2048


def _person_matches(persons: list[dict], name: str | None, href: str | None) -> bool:
    """Whether one person carries every criterion that was given: the name ignoring case, the href exactly."""
    return any((name is None or p['name'].casefold() == name) and (href is None or p['href'] == href) for p in persons)


@client.route('/people/episodes', methods=['GET'])
@search_limit
def get_person_episodes():
    db = get_database()
    name = request.args.get('name', '').strip() or None
    href = request.args.get('href', '').strip() or None
    if name is None and href is None:
        return client_error('name or href is required', 400)
    if (name and len(name) > MAX_NAME_LENGTH) or (href and len(href) > MAX_HREF_LENGTH):
        return client_error('name or href is too long', 400)
    limit = _page_limit(request.args)
    if limit is None:
        return client_error(f'limit must be a whole number from 1 to {MAX_PAGE}', 400)
    after = None
    if request.args.get('cursor') is not None:
        after = _after(request.args['cursor'])
        if after is None:
            return client_error('cursor is not one this server returned', 400)
    profile_id = g.client_profile['id']
    candidates = db.get_followed_person_candidates(profile_id, PERSON_SCAN_LIMIT, after)
    rows = db.get_client_episodes_by_row_ids([c['id'] for c in candidates])
    wanted = name.casefold() if name else None
    matched, cursor = [], None
    for candidate in candidates:
        row = rows.get(candidate['id'])
        if row is None or not _person_matches(item_persons(row.get('item_extras')), wanted, href):
            continue
        matched.append(row)
        if len(matched) == limit:
            cursor = encode_cursor(candidate['sort_key'], candidate['id'])
            break
    else:
        if len(candidates) == PERSON_SCAN_LIMIT:
            cursor = encode_cursor(candidates[-1]['sort_key'], candidates[-1]['id'])
    episodes = client_episodes(db, matched, profile_id=profile_id, device=g.client_device)
    return json_response({'episodes': episodes, 'nextCursor': cursor})
