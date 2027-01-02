"""Client routes for the library: the followed shows, follow and unfollow, the route of a follow, and the first-pairing match."""
import logging
import threading

from flask import g, request

from api import daily_limit_response, get_database, json_response, retry_after_response
from base_url import served_base_url
from client_api import client
from client_api.auth import client_error
from client_api.episodes import paging
from client_api.binding import bind_after_fetch, join_same_audio, lookup_before_fetch
from client_api.feed_add import (
    CATEGORY_TEXT, DAILY_LIMIT, INTERNAL, INVALID_URL, FeedAddError, FetchedFeed, check_feed_url, create_feed, default_route,
    fetch_for_follow, fetch_many, match_lease_seconds, route_for_feed,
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
from utils.publisher_data import clean_url
from utils.source_guid import address_is_public, listed_public_hosts

logger = logging.getLogger('podcast.client')
MAX_MATCH_SHOWS = 500
MATCH_RETRY_SECONDS = 5
# One lock for "look the key up, then create the feed", so two addresses of one show end as one feed.
_create_lock = threading.Lock()


def show_json(db, podcast: dict, *, route: str, following: bool, base: str, key: str | None,
              refused: bool = False, public_hosts: list | None = None) -> dict:
    """The LibraryShow of a feed."""
    mode = resolve_feed_processing_mode(podcast)
    private = not address_is_public(podcast, public_hosts or [])
    out = {
        'showKey': show_key(podcast),
        'slug': podcast['slug'],
        'title': podcast_title(podcast),
        'author': podcast.get('author'),
        'artworkUrl': clean_url(podcast.get('artwork_url')),
        'feedUrl': None if mode == PROCESSING_MODE_DIRECT else modified_feed_url(base, podcast['slug'], key),
        'publisherFeedUrl': None if private else clean_url(podcast.get('source_url')),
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


def _shows(db, podcasts: list[dict], follows: dict[int, str], *, refused_ids=()) -> list[dict]:
    """LibraryShow objects for feeds; a feed in `follows` is followed with that route, any other gets its default."""
    base, key = served_base_url(db, allow_loopback=False), device_feed_key(db, g.client_device)
    public_hosts = listed_public_hosts(db)
    out = []
    for podcast in podcasts:
        followed = podcast['id'] in follows
        route = follows.get(podcast['id']) or default_route(podcast)
        out.append(show_json(db, podcast, route=route, following=followed, base=base, key=key,
                             refused=podcast['id'] in refused_ids, public_hosts=public_hosts))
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


def _record_follow(db, profile_id: int, podcast: dict, route: str) -> None:
    """Follow a show with a route and announce it."""
    db.follow_show(profile_id, podcast['id'], route)
    _announce(db, profile_id, podcast)


def _follow(db, profile_id: int, podcast: dict, requested: str | None) -> tuple[str, bool]:
    """Follow an existing feed for the profile; (route, refused). An existing follow keeps its route unless one is requested."""
    current = db.get_profile_follow(profile_id, podcast['id'])
    if current is not None and requested is None:
        return current['route'], False
    route, refused = route_for_feed(db, podcast, requested)
    if current is None:
        _record_follow(db, profile_id, podcast, route)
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
        return daily_limit_response(db, 'The daily limit of new feeds is reached.', 'daily_feed_limit')
    added = False

    def created():
        nonlocal added
        added = True

    try:
        podcast, route, refused, _ = _settle(db, profile_id, None, fetch_for_follow(RSSParser(), url), requested, created)
    except FeedAddError as exc:
        return _fetch_error_response(exc)
    except Exception as exc:
        logger.warning("A feed could not be added for a client: %s", type(exc).__name__)
        return client_error(CATEGORY_TEXT[INTERNAL], 500)
    finally:
        if not added:
            db.release_new_feed(profile_id, day)
    return podcast, route, refused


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
        podcast = resolve_show_key(db, showKey)
    if podcast is None:
        if not feed_url or not feed_url.strip():
            return _unknown_show('The server does not have this show; send feedUrl')
        added = _add_feed(db, profile_id, feed_url, requested)
        if not isinstance(added, tuple):
            return added
        podcast, route, refused = added
    else:
        route, refused = _follow(db, profile_id, podcast, requested)
    [show] = _shows(db, [podcast], {podcast['id']: route}, refused_ids={podcast['id']} if refused else ())
    return json_response(show)


@client.route('/library/shows/<showKey>', methods=['DELETE'])
@library_limit
def unfollow_show(showKey):
    db = get_database()
    profile_id = g.client_profile['id']
    podcast = resolve_show_key(db, showKey)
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
    podcast = resolve_show_key(db, showKey)
    if podcast is None:
        return _unknown_show()
    if db.get_profile_follow(profile_id, podcast['id']) is None:
        return _unknown_show('This profile does not follow the show')
    route, refused = route_for_feed(db, podcast, route)
    db.set_follow_route(profile_id, podcast['id'], route)
    [show] = _shows(db, [podcast], {podcast['id']: route}, refused_ids={podcast['id']} if refused else ())
    return json_response(show)


def _match_item(raw) -> tuple[str, str | None, bool]:
    """(feed address, client key, usable) of a match entry; an unusable entry keeps the address it sent, else ''."""
    url = raw.get('feedUrl') if isinstance(raw, dict) else None
    if not isinstance(url, str) or not url.strip():
        return (url if isinstance(url, str) else ''), None, False
    client_key = raw.get('showKey')
    return url.strip(), client_key if isinstance(client_key, str) and client_key.strip() else None, True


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
    lease = db.claim_match_lease(profile_id, match_lease_seconds())
    if lease is None:
        return retry_after_response('A match of this profile is already running; try again shortly', MATCH_RETRY_SECONDS, 429,
                                    in_body=True, extra={'pollAfter': MATCH_RETRY_SECONDS})
    try:
        return _match(db, profile_id, shows)
    finally:
        db.release_match_lease(profile_id, lease)


def _match(db, profile_id: int, shows: list):
    """The results of a match of the profile's shows; its new feeds draw on the lifetime allowance before the daily limit."""
    items = [_match_item(raw) for raw in shows]
    by_address = db.get_podcast_rows_by_addresses([url for url, _, usable in items if usable])
    limit = client_limit(db, 'newFeedsPerDay')
    existing, reservations, refused = {}, {}, {}
    for index, (url, _, usable) in enumerate(items):
        if not usable:
            continue
        found = lookup_before_fetch(url, by_address)
        if found is not None:
            existing[index] = found
        else:
            reservation = db.reserve_match_feed(profile_id, limit)
            if reservation is not None:
                reservations[index] = reservation
            else:
                refused[index] = DAILY_LIMIT
    fetched = fetch_many(RSSParser(), list(dict.fromkeys(items[i][0] for i in reservations)), profile_id)
    results, podcasts, follows, shown_refused = [], {}, {}, set()
    for index, (url, client_key, usable) in enumerate(items):
        if not usable:
            results.append(_failed(url, None, INVALID_URL))
            continue
        if index in refused:
            results.append(_failed(url, client_key, refused[index]))
            continue
        added = False

        def created():
            nonlocal added
            added = True

        try:
            podcast, route, is_refused, _ = _settle(db, profile_id, existing.get(index), fetched.get(url), None, created)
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
        if index in reservations and not added:
            db.release_match_feed(profile_id, reservations[index])
    rendered = {s['slug']: s for s in _shows(db, list(podcasts.values()), follows, refused_ids=shown_refused)}
    for result in results:
        if 'show' in result:
            result['show'] = rendered[podcasts[result['show']]['slug']]
    return json_response({'results': results})


def _settle(db, profile_id: int, podcast: dict | None, outcome, requested: str | None = None,
            on_created=None) -> tuple[dict, str, bool, bool]:
    """Follow a feed, creating it from its fetch when the server lacks it; (row, route, refused, added). on_created runs once the feed row exists, before the follow write."""
    if podcast is None:
        if not isinstance(outcome, FetchedFeed):
            raise outcome if isinstance(outcome, FeedAddError) else FeedAddError(INTERNAL)
        with _create_lock:
            podcast = bind_after_fetch(db, outcome) or join_same_audio(db, outcome)
            if podcast is None:
                podcast, route, refused = create_feed(db, outcome, requested)
                if on_created is not None:
                    on_created()
                _record_follow(db, profile_id, podcast, route)
                return podcast, route, refused, True
    return (podcast, *_follow(db, profile_id, podcast, requested), False)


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
    limit, after, error = paging(request.args)
    if error is not None:
        return error
    rows = db.get_latest_followed_episodes(g.client_profile['id'], limit + 1, after)
    page = rows[:limit]
    episodes = client_episodes(db, page)
    cursor = encode_cursor(page[-1]['sort_key'], page[-1]['id']) if len(rows) > limit else None
    return json_response({'episodes': episodes, 'nextCursor': cursor})
