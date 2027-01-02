"""Client routes that search the profile's library: the person search and the episode and transcript search."""
from flask import g, request

from api import get_database, json_response
from client_api import client
from client_api.auth import client_error
from client_api.episodes import MAX_PAGE, _after, _page_limit
from client_api.limits import search_limit
from client_api.playback import client_episodes
from listening_position import to_cut
from utils.cursor import encode_cursor
from utils.episode_paths import media_version
from utils.podcasting_fields import item_persons
from utils.publisher_data import MAX_URL_LENGTH
from utils.time import parse_applied_cuts
from utils.transcript_position import first_match_seconds

# Episodes with a person tag that one request reads, newest first.
PERSON_SCAN_LIMIT = 500
MAX_NAME_LENGTH = 200
MAX_QUERY_LENGTH = 200
# Transcript hits whose stored transcript one request reads to find the position.
TRANSCRIPT_HIT_LIMIT = 25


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
    if (name and len(name) > MAX_NAME_LENGTH) or (href and len(href) > MAX_URL_LENGTH):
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


def _position(row: dict, stored: tuple[str, str | None] | None, query: str) -> float | None:
    """Where the query is first spoken, in seconds on the cut the episode has now; None without a timed match."""
    if stored is None:
        return None
    original = first_match_seconds(stored[0], query)
    if original is None:
        return None
    cuts = parse_applied_cuts(stored[1]) if row.get('processed_file') else None
    return max(0.0, to_cut(original, cuts or []))


@client.route('/search', methods=['GET'])
@search_limit
def search_library():
    db = get_database()
    query = request.args.get('q', '').strip()
    if not query or len(query) > MAX_QUERY_LENGTH:
        return client_error(f'q must be 1 to {MAX_QUERY_LENGTH} characters', 400)
    limit = _page_limit(request.args)
    if limit is None:
        return client_error(f'limit must be a whole number from 1 to {MAX_PAGE}', 400)
    profile_id = g.client_profile['id']
    titles = db.search_followed_library(profile_id, query, ('title', 'metadata'), limit)
    spoken = db.search_followed_library(profile_id, query, ('body',), min(limit, TRANSCRIPT_HIT_LIMIT))
    hits = [('episode', h) for h in titles] + [('transcript', h) for h in spoken]
    hits = hits[:limit]
    rows = db.get_client_episodes_by_row_ids([h['row_id'] for _, h in hits])
    stored = db.get_transcripts_for_positions([h['row_id'] for kind, h in hits if kind == 'transcript'])
    hits = [(kind, h) for kind, h in hits if h['row_id'] in rows]
    episodes = client_episodes(db, [rows[h['row_id']] for _, h in hits], profile_id=profile_id, device=g.client_device)
    out = []
    for (kind, hit), episode in zip(hits, episodes, strict=True):
        row = rows[hit['row_id']]
        item = {'type': kind, 'episode': episode, 'snippet': hit['snippet']}
        if kind == 'transcript':
            position = _position(row, stored.get(hit['row_id']), query)
            if position is not None:
                item['positionSeconds'] = position
                version = media_version(row)
                if version is not None:
                    item['mediaVersion'] = version
        out.append(item)
    return json_response({'hits': out})
