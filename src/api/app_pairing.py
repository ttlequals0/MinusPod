"""Mac app routes: pairing, plus the launcher's Culvert state, reconnect, update notice and active episode count."""
import logging
import re

from flask import Response, request

import config
import culvert_status_store
import pairing_tokens
import update_checker
from api import api, error_response, get_database, get_feed_auth_key, get_status_service, json_response, limiter, log_request
from base_url import local_name_base_url, served_base_url
from culvert_urls import remote_address
from utils.culvert_defaults import culvert_enabled
from utils.opml import modified_feed_url, podcast_title
from utils.trusted_proxy import direct_peer, parse_peer

logger = logging.getLogger('podcast.api')

LAUNCHER_SECRET_HEADER = 'X-MinusPod-Launcher-Secret'
TOKEN_RE = re.compile(r'[A-Za-z0-9_-]{20,100}')
PRIVATE_HEADERS = {'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer'}


def _private(response):
    response.headers.update(PRIVATE_HEADERS)
    return response


def _not_found():
    return _private(error_response('Not found', 404))


def _launcher_error():
    """The refusal for a call that is not from the launcher, else None."""
    if pairing_tokens.launcher_secret() is None:
        return _not_found()
    peer = parse_peer(direct_peer(request.environ))
    if (peer is None or not peer.is_loopback
            or not pairing_tokens.secret_matches(request.headers.get(LAUNCHER_SECRET_HEADER))):
        return _private(error_response('Forbidden', 403))
    return None


def live_token_expiry(db, token):
    """Expiry of a usable pairing token, else None."""
    if pairing_tokens.launcher_secret() is None or not TOKEN_RE.fullmatch(token):
        return None
    return pairing_tokens.token_expiry(db, token)


@api.route('/app/pairing', methods=['POST'])
@limiter.limit('30 per minute')
@log_request
def app_pairing_create():
    """Mint a pairing token. Launcher only: loopback peer plus the launcher secret header."""
    error = _launcher_error()
    if error is not None:
        return error
    token, expires_at = pairing_tokens.mint_token(get_database())
    return _private(json_response(
        {'token': token, 'expiresAt': expires_at, 'path': f'{config.URL_PREFIX}/pair/{token}'}, 201))


@api.route('/app/pairing', methods=['GET'])
@limiter.limit('60 per minute')
@log_request
def app_pairing_state():
    """Whether any phone was added by IP address. Launcher only."""
    error = _launcher_error()
    if error is not None:
        return error
    return _private(json_response({'ipPaired': pairing_tokens.ip_paired(get_database())}))


@api.route('/app/culvert', methods=['GET'])
@limiter.limit('120 per minute')
@log_request
def app_culvert_state():
    """Whether Culvert is on and its connection state, for the launcher. Launcher only."""
    error = _launcher_error()
    if error is not None:
        return error
    db = get_database()
    enabled = culvert_enabled(db)
    state = culvert_status_store.current_state(db, enabled)
    return _private(json_response({'enabled': enabled, 'state': state}))


@api.route('/app/culvert/reconnect', methods=['POST'])
@limiter.limit('30 per minute')
@log_request
def app_culvert_reconnect():
    """Ask the leader's Culvert client to reconnect now (wake, network change). Launcher only."""
    error = _launcher_error()
    if error is not None:
        return error
    db = get_database()
    if not culvert_enabled(db):
        return _private(json_response({'requested': False}))
    culvert_status_store.request_reconnect(db)
    return _private(json_response({'requested': True}, 202))


@api.route('/app/update', methods=['GET'])
@limiter.limit('60 per minute')
@log_request
def app_update_state():
    """The update notice for the launcher: the channel's newer release and its DMG. Launcher only."""
    error = _launcher_error()
    if error is not None:
        return error
    try:
        status = update_checker.get_update_status(get_database())
    except Exception as e:
        logger.warning(f"Update check failed: {e}")
        return _private(error_response('Update check failed; GitHub may be unreachable', 502))
    target = (status['stable'] if status['channel'] == 'stable' else status['edge']) or {}
    available = bool(status['updateAvailable'])
    return _private(json_response({
        'updateAvailable': available,
        'version': target.get('version') if available else None,
        'releaseUrl': target.get('url') if available else None,
        'macDownloadUrl': status.get('macDownloadUrl') if available else None,
    }))


@api.route('/app/processing', methods=['GET'])
@limiter.limit('60 per minute')
@log_request
def app_processing_count():
    """How many episodes are processing now, for the launcher's quit confirmation. Launcher only."""
    error = _launcher_error()
    if error is not None:
        return error
    db = get_database()
    rows = db.get_connection().execute(
        "SELECT p.slug, e.episode_id FROM episodes e JOIN podcasts p ON e.podcast_id = p.id "
        "WHERE e.status = 'processing'").fetchall()
    active = {(r['slug'], r['episode_id']) for r in rows}
    active.update((j.slug, j.episode_id) for j in get_status_service().get_status().jobs)
    return _private(json_response({'count': len(active)}))


@api.route('/app/pairing/<token>', methods=['GET'])
@limiter.limit('30 per minute')
@log_request
def app_pairing_feeds(token):
    """Feed paths for a phone, authorized by the pairing token alone."""
    db = get_database()
    expires_at = live_token_expiry(db, token)
    if expires_at is None:
        return _not_found()
    key = get_feed_auth_key(db)
    remote = remote_address(db)  # with Culvert usable the page hands out addresses that also work away from home
    slug_key = remote.slug_key if remote else None
    feeds = [{'slug': p['slug'], 'title': podcast_title(p), 'path': modified_feed_url('', p['slug'], key, slug_key)}
             for p in db.get_all_podcast_rows()]
    return _private(json_response({
        'ipBase': remote.base if remote else served_base_url(db, allow_loopback=False),
        'nameBase': None if remote else local_name_base_url(),
        'healthPath': '/api/v1/health',
        'addPage': culvert_status_store.add_page(db, remote is not None),
        'expiresAt': expires_at,
        'feeds': feeds,
    }))


@api.route('/app/pairing/<token>/address', methods=['POST'])
@limiter.limit('30 per minute')
@log_request
def app_pairing_address(token):
    """Record which address a phone uses, authorized by the pairing token alone."""
    db = get_database()
    if live_token_expiry(db, token) is None:
        return _not_found()
    body = request.get_json(silent=True)
    choice = body.get('address') if isinstance(body, dict) else None
    if choice not in pairing_tokens.ADDRESS_CHOICES:
        return _private(error_response('address must be "ip" or "name"', 400))
    if choice == 'ip' and remote_address(db) is None:  # remote addresses do not depend on the Mac's IP address
        pairing_tokens.mark_ip_paired(db)
    return _private(Response(status=204))
