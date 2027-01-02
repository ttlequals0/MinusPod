"""Client routes for the library: the followed shows, follow and unfollow, the route of a follow, and the first-pairing match."""
import logging
import threading

from flask import g, request

from api import daily_limit_response, get_database, json_response
from base_url import served_base_url
from client_api import client
from client_api.auth import client_error
from client_api.episodes import _after, _page_limit, MAX_PAGE
from client_api.binding import bind_after_fetch, lookup_before_fetch
from client_api.feed_add import (
    CATEGORY_TEXT, DAILY_LIMIT, INTERNAL, INVALID_URL, FeedAddError, FetchedFeed, check_feed_url, create_feed, fetch_feed, fetch_many,
    route_for_feed,
)
from client_api.limits import library_limit
from client_api.playback import client_episodes, device_feed_key, resolve_show_key, show_key
from config import PROCESSING_MODE_DIRECT, resolve_feed_processing_mode
from database.client_settings import client_limit
from database.follows import ROUTES
from rss_parser import RSSParser
from streaming_jit import streaming_enabled
from utils.cursor import encode_cursor
from utils.opml import modified_feed_url, podcast_title
from utils.podcasting_fields import show_fields
from utils.source_guid import STATUS_DECLARED, STATUS_DERIVED, private_reason

logger = logging.getLogger('podcast.client')
MAX_MATCH_SHOWS = 500
# One lock for "look the key up, then create the feed", so two addresses of one show end as one feed.
_create_lock = threading.Lock()


def listed_public_hosts(db) -> list:
    """The host signatures of the ad platforms whose feed addresses are known to be public."""
    return [sig for _, sigs in db.get_ad_scope_signatures('platforms') for sig in sigs]


def _address_is_public(db, podcast: dict, public_hosts: list) -> bool:
    """Whether the publisher address may be shown: no status that says otherwise, and the current address passes the private check."""
    status = podcast.get('source_guid_status')
    if status and status not in (STATUS_DECLARED, STATUS_DERIVED):
        return False
    return private_reason(podcast.get('source_url'), public_hosts=public_hosts) is None


def show_json(db, podcast: dict, *, route: str, following: bool, base: str, key: str | None,
              refused: bool = False, public_hosts: list | None = None) -> dict:
    """The LibraryShow of a feed."""
    mode = resolve_feed_processing_mode(podcast)
    private = not _address_is_public(db, podcast, public_hosts or [])
    source = podcast.get('source_url') or ''
    artwork = podcast.get('artwork_url') or ''
    out = {
        'showKey': show_key(podcast),
        'slug': podcast['slug'],
        'title': podcast_title(podcast),
        'author': podcast.get('author'),
        'artworkUrl': artwork if artwork.startswith(('https://', 'http://')) else None,
        'feedUrl': None if mode == PROCESSING_MODE_DIRECT else modified_feed_url(base, podcast['slug'], key),
        'publisherFeedUrl': source if source.startswith(('https://', 'http://')) and not private else None,
        'following': following,
        'route': route,
        'feedMode': mode,
        'streaming': streaming_enabled(db, podcast),
        'autoProcess': db.auto_process_block(podcast['slug'], podcast) is None,
        'private': private,
        **show_fields(podcast),
    }
    if refused:
        out['routeRefused'] = True
    return out


def _shows(db, podcasts: list[dict], follows: dict[int, str], *, refused: frozenset = frozenset()) -> list[dict]:
    """LibraryShow objects for feeds; a feed in `follows` is followed with that route, any other gets its default."""
    base, key = served_base_url(db, allow_loopback=False), device_feed_key(db, g.client_device)
    public_hosts = listed_public_hosts(db)
    out = []
    for podcast in podcasts:
        followed = podcast['id'] in follows
        route = follows.get(podcast['id']) or route_for_feed(db, podcast, None)[0]
        out.append(show_json(db, podcast, route=route, following=followed, base=base, key=key,
                             refused=podcast['id'] in refused, public_hosts=public_hosts))
    return out


def _body() -> dict | None:
    """The JSON object body, an empty one when there is no body, or None when it is not an object."""
    if not request.get_data():
        return {}
    body = request.get_json(silent=True)
    return body if isinstance(body, dict) else None


def _route_of(body: dict, *, required: bool = False) -> tuple[str | None, bool]:
    """(route, valid) of a request body."""
    route = body.get('route')
    if route is None:
        return None, not required
    return route, route in ROUTES


def _unknown_show(message: str = 'Show not found'):
    return client_error(message, 404, 'unknown_show')


def _announce(db, profile_id: int, podcast: dict) -> None:
    """library_changed for a follow added or removed."""
    db.record_client_event('library_changed', podcast_id=podcast['id'], profile_id=profile_id)


def _follow(db, profile_id: int, podcast: dict, requested: str | None) -> tuple[str, bool]:
    """Follow an existing feed for the profile; (route, refused). An existing follow keeps its route unless one is requested."""
    current = db.get_profile_follow(profile_id, podcast['id'])
    if current is not None and requested is None:
        return current['route'], False
    route, refused = route_for_feed(db, podcast, requested)
    if current is None:
        db.follow_show(profile_id, podcast['id'], route)
        _announce(db, profile_id, podcast)
    elif current['route'] != route:
        db.set_follow_route(profile_id, podcast['id'], route)
    return route, refused


def _fetch_error_response(exc: FeedAddError):
    """The answer for a feed that cannot be added: 404 when it cannot be reached, else 400."""
    status = 404 if exc.category in ('unreachable', 'timeout') else 400
    return client_error(exc.message, status, 'unknown_show' if status == 404 else None)


def _add_feed(db, profile_id: int, url: str, requested: str | None):
    """Fetch, key and create a feed the server lacks, counting it against the profile's day; (row, route, refused) or an error response."""
    try:
        url = check_feed_url(url)
    except FeedAddError as exc:
        return _fetch_error_response(exc)
    day = db.reserve_new_feed(profile_id, client_limit(db, 'newFeedsPerDay'))
    if day is None:
        return daily_limit_response(db, 'The daily limit of new feeds is reached.')
    try:
        fetched = fetch_feed(RSSParser(), url)
        with _create_lock:
            existing = bind_after_fetch(db, fetched)
            if existing is None:
                return create_feed(db, fetched, requested, profile_id)
    except FeedAddError as exc:
        db.release_new_feed(profile_id, day)
        return _fetch_error_response(exc)
    except Exception as exc:
        db.release_new_feed(profile_id, day)
        logger.warning("A feed could not be added for a client: %s", type(exc).__name__)
        return client_error(CATEGORY_TEXT[INTERNAL], 500)
    db.release_new_feed(profile_id, day)
    route, refused = _follow(db, profile_id, existing, requested)
    return existing, route, refused


@client.route('/library', methods=['GET'])
@library_limit
def get_library():
    db = get_database()
    follows = {row['podcast_id']: row['route'] for row in db.list_profile_follows(g.client_profile['id'])}
    rows = db.get_podcast_rows_by_ids(list(follows))
    podcasts = [rows[pid] for pid in follows if pid in rows]
    return json_response({'shows': _shows(db, podcasts, follows)})


@client.route('/library/shows/<showKey>', methods=['PUT'])
@library_limit
def follow_show(showKey):
    db = get_database()
    profile_id = g.client_profile['id']
    body = _body()
    if body is None:
        return client_error('A JSON object is required', 400)
    requested, valid = _route_of(body)
    if not valid:
        return client_error('route must be direct or minuspod', 400)
    feed_url = body.get('feedUrl')
    if feed_url is not None and not isinstance(feed_url, str):
        return client_error('feedUrl must be a string', 400)
    url = feed_url.strip() if feed_url else ''
    if url:
        podcast = lookup_before_fetch(url, db.get_podcast_rows_by_addresses([url]))
    else:
        podcast = resolve_show_key(db, showKey, profile_id)
    if podcast is None:
        if not feed_url or not feed_url.strip():
            return _unknown_show('The server does not have this show; send feedUrl')
        added = _add_feed(db, profile_id, feed_url, requested)
        if not isinstance(added, tuple):
            return added
        podcast, route, refused = added
        if db.get_profile_follow(profile_id, podcast['id']) is None:
            db.follow_show(profile_id, podcast['id'], route)
            _announce(db, profile_id, podcast)
    else:
        route, refused = _follow(db, profile_id, podcast, requested)
    [show] = _shows(db, [podcast], {podcast['id']: route}, refused=frozenset({podcast['id']}) if refused else frozenset())
    return json_response(show)


@client.route('/library/shows/<showKey>', methods=['DELETE'])
@library_limit
def unfollow_show(showKey):
    db = get_database()
    profile_id = g.client_profile['id']
    podcast = resolve_show_key(db, showKey, profile_id)
    if podcast is None:
        return _unknown_show()
    if db.unfollow_show(profile_id, podcast['id']):
        _announce(db, profile_id, podcast)
    return '', 204


@client.route('/library/shows/<showKey>/route', methods=['POST'])
@library_limit
def set_show_route(showKey):
    db = get_database()
    profile_id = g.client_profile['id']
    body = _body()
    route, valid = _route_of(body or {}, required=True)
    if body is None or not valid:
        return client_error('route must be direct or minuspod', 400)
    podcast = resolve_show_key(db, showKey, profile_id)
    if podcast is None:
        return _unknown_show()
    if db.get_profile_follow(profile_id, podcast['id']) is None:
        return _unknown_show('This profile does not follow the show')
    route, refused = route_for_feed(db, podcast, route)
    db.set_follow_route(profile_id, podcast['id'], route)
    [show] = _shows(db, [podcast], {podcast['id']: route}, refused=frozenset({podcast['id']}) if refused else frozenset())
    return json_response(show)


def _match_item(raw) -> tuple[str, str | None] | None:
    """(feed address, client key) of a match entry, or None when the entry is not usable."""
    if not isinstance(raw, dict) or not isinstance(raw.get('feedUrl'), str) or not raw['feedUrl'].strip():
        return None
    client_key = raw.get('showKey')
    return raw['feedUrl'].strip(), client_key if isinstance(client_key, str) and client_key.strip() else None


def _failed(url, client_key, category: str) -> dict:
    return {'feedUrl': url, 'clientShowKey': client_key, 'result': 'failed', 'error': category}


@client.route('/library/match', methods=['POST'])
@library_limit
def match_library():
    db = get_database()
    profile_id = g.client_profile['id']
    body = _body()
    shows = body.get('shows') if body else None
    if not isinstance(shows, list) or len(shows) > MAX_MATCH_SHOWS:
        return client_error(f'shows must be a list of at most {MAX_MATCH_SHOWS}', 400)
    items = [_match_item(raw) for raw in shows]
    asked = [item for item in items if item]
    by_address = db.get_podcast_rows_by_addresses([url for url, _ in asked])
    exempt = db.claim_first_match(profile_id)
    limit = client_limit(db, 'newFeedsPerDay')
    existing, days, refused = {}, {}, {}
    for index, item in enumerate(items):
        if item is None:
            continue
        url, client_key = item
        found = lookup_before_fetch(url, by_address)
        if found is not None:
            existing[index] = found
        elif exempt:
            days[index] = None
        else:
            day = db.reserve_new_feed(profile_id, limit)
            if day is not None:
                days[index] = day
            else:
                refused[index] = DAILY_LIMIT
    fetched = fetch_many(RSSParser(), list(dict.fromkeys(items[i][0] for i in days)))
    results, podcasts, follows, shown_refused = [], {}, {}, set()
    for index, item in enumerate(items):
        if item is None:
            raw = shows[index]
            results.append(_failed(raw.get('feedUrl') if isinstance(raw, dict) and isinstance(raw.get('feedUrl'), str) else '',
                                   None, INVALID_URL))
            continue
        url, client_key = item
        if index in refused:
            results.append(_failed(url, client_key, refused[index]))
            continue
        added = False
        try:
            podcast, route, is_refused, added = _settle(db, profile_id, existing.get(index), fetched.get(url))
        except FeedAddError as exc:
            results.append(_failed(url, client_key, exc.category))
        except Exception as exc:
            logger.warning("A show could not be matched: %s", type(exc).__name__)
            results.append(_failed(url, client_key, INTERNAL))
        else:
            podcasts[podcast['id']], follows[podcast['id']] = podcast, route
            if is_refused:
                shown_refused.add(podcast['id'])
            results.append({'feedUrl': url, 'clientShowKey': client_key, 'show': podcast['id'],
                            'result': 'added_direct' if added else 'followed_existing'})
        if days.get(index) and not added:
            db.release_new_feed(profile_id, days[index])
    rendered = {s['slug']: s for s in _shows(db, list(podcasts.values()), follows, refused=frozenset(shown_refused))}
    for result in results:
        if 'show' in result:
            result['show'] = rendered[podcasts[result['show']]['slug']]
    return json_response({'results': results})


def _settle(db, profile_id: int, podcast: dict | None, outcome) -> tuple[dict, str, bool, bool]:
    """Follow a matched feed, creating it from its fetch when the server lacks it; (row, route, refused, added)."""
    if podcast is not None:
        return (podcast, *_follow(db, profile_id, podcast, None), False)
    if not isinstance(outcome, FetchedFeed):
        raise outcome if isinstance(outcome, FeedAddError) else FeedAddError(INTERNAL)
    with _create_lock:
        podcast = bind_after_fetch(db, outcome)
        if podcast is None:
            podcast, route, refused = create_feed(db, outcome, None, profile_id)
            db.follow_show(profile_id, podcast['id'], route)
            _announce(db, profile_id, podcast)
            return podcast, route, refused, True
    return (podcast, *_follow(db, profile_id, podcast, None), False)


@client.route('/feeds/<slug>', methods=['GET'])
@library_limit
def get_feed(slug):
    db = get_database()
    podcast = db.get_podcast_row(slug)
    if podcast is None:
        return _unknown_show('Feed not found')
    follow = db.get_profile_follow(g.client_profile['id'], podcast['id'])
    [show] = _shows(db, [podcast], {podcast['id']: follow['route']} if follow else {})
    return json_response(show)


@client.route('/library/latest', methods=['GET'])
@library_limit
def get_latest():
    db = get_database()
    limit = _page_limit(request.args)
    if limit is None:
        return client_error(f'limit must be a whole number from 1 to {MAX_PAGE}', 400)
    after = None
    if request.args.get('cursor') is not None:
        after = _after(request.args['cursor'])
        if after is None:
            return client_error('cursor is not one this server returned', 400)
    rows = db.get_latest_followed_episodes(g.client_profile['id'], limit + 1, after)
    page = rows[:limit]
    episodes = client_episodes(db, page, profile_id=g.client_profile['id'], device=g.client_device)
    cursor = encode_cursor(page[-1]['sort_key'], page[-1]['id']) if len(rows) > limit else None
    return json_response({'episodes': episodes, 'nextCursor': cursor})
