"""Media address routes: the second address for file links, the key switch and the reachability test."""
import logging
import os

import requests
from flask import request

import media_address
from feed_build_support import feed_auth_enabled
from api import api, coded_error_response, error_response, get_database, get_storage, json_response, limiter, log_request
from base_url import get_base_url
from utils.safe_http import URLTrust, safe_head
from utils.url import SSRFError

logger = logging.getLogger('podcast.api')

TEST_TIMEOUT_SECONDS = 10
TEST_EPISODES_SCANNED = 20


def _view(db) -> dict:
    state = media_address.media_address_state(db)
    return {'mediaAddress': state, 'sendFeedKeys': media_address.send_keys_enabled(db, state['value'])}


@api.route('/settings/media-address', methods=['GET'])
@log_request
def get_media_address():
    """The media address with its source, and whether feed keys may be sent to it."""
    return json_response(_view(get_database()))


@api.route('/settings/media-address', methods=['PUT'])
@limiter.limit('30 per hour')
@log_request
def update_media_address():
    """Save the media address ({"mediaAddress": url or null}) and the key switch ({"sendFeedKeys": bool}); 409 while MEDIA_BASE_URL is set."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not ({'mediaAddress', 'sendFeedKeys'} & data.keys()):
        return error_response('mediaAddress or sendFeedKeys required', 400)
    db = get_database()
    current = media_address.media_address_state(db)['value']
    address = current
    if 'mediaAddress' in data:
        if (os.environ.get(media_address.MEDIA_BASE_URL_ENV) or '').strip():
            return coded_error_response(
                'MEDIA_BASE_URL is set in the environment; remove it to change the address here', 409, 'media_address_from_env')
        raw = data['mediaAddress']
        address = None
        if raw is not None and not (isinstance(raw, str) and not raw.strip()):
            address, problem = media_address.normalize_media_address(raw)
            if problem:
                return error_response(f'mediaAddress {problem}', 400)
    if 'sendFeedKeys' in data and not isinstance(data['sendFeedKeys'], bool):
        return error_response('sendFeedKeys must be a boolean', 400)
    if data.get('sendFeedKeys') is True and not address:
        return error_response('sendFeedKeys needs a media address', 400)
    if 'mediaAddress' in data:
        old = db.get_setting(media_address.MEDIA_BASE_URL_SETTING)
        db.set_setting(media_address.MEDIA_BASE_URL_SETTING, address or '', is_default=False)
        logger.info("Media address changed from %s to %s by %s", old or '(none)', address or '(none)', request.remote_addr)
    if 'sendFeedKeys' in data:
        send = data['sendFeedKeys']
    else:
        # Consent belongs to the host it was given for: a new origin starts with keys off.
        send = media_address.send_keys_enabled(db, current) and media_address.origin_of(address) == media_address.origin_of(current)
    if 'sendFeedKeys' in data or 'mediaAddress' in data:
        media_address.record_keys_consent(db, send, address)
        logger.info("Sending feed keys to the media address set to %s by %s", send, request.remote_addr)
    return json_response(_view(db))


def _test_path(db) -> str | None:
    """Path of one small public file (a transcript, else a chapters file) of a recent processed episode."""
    storage = get_storage()
    for ep in db.get_recent_processed_episodes('1970-01-01T00:00:00Z', limit=TEST_EPISODES_SCANNED, details=True):
        slug, episode_id = ep['source_slug'], ep['episode_id']
        if ep.get('has_transcript_vtt') and storage.has_transcript_vtt(slug, episode_id):
            return f'/episodes/{slug}/{episode_id}.vtt'
        if storage.has_chapters_json(slug, episode_id):
            return f'/episodes/{slug}/{episode_id}/chapters.json'
    return None


def _head(url: str):
    """(status, media type, length) of a HEAD, or None when the host cannot be reached."""
    try:
        response = safe_head(url, URLTrust.OPERATOR_CONFIGURED, timeout=TEST_TIMEOUT_SECONDS)
    except (SSRFError, requests.RequestException):
        return None
    return (response.status_code, (response.headers.get('Content-Type') or '').split(';')[0].strip().lower(),
            response.headers.get('Content-Length'))


@api.route('/settings/media-address/test', methods=['POST'])
@limiter.limit('10 per minute')
@log_request
def test_media_address():
    """Fetch one public file through the media address and through the server address and compare status, type and length.

    With feed authentication on, the request carries the feed key only while the key switch is on. The answer
    holds a fixed result and the compared values, never a response body.
    """
    db = get_database()
    state = media_address.media_address_state(db)
    if not state['value']:
        return json_response({'result': 'not_set'})
    path = _test_path(db)
    if path is None:
        return json_response({'result': 'no_file'})
    links = media_address.load_media_links(db)
    key = db.get_setting('feed_auth_key') if feed_auth_enabled(db) and links.send_keys else None
    query = f'?key={key}' if key else ''
    media = _head(f'{state["value"]}{path}{query}')
    if media is None:
        return json_response({'result': 'unreachable', 'unreachable': 'media'})
    served = _head(f'{get_base_url(db).rstrip("/")}{path}{query}')
    if served is None:
        return json_response({'result': 'unreachable', 'unreachable': 'server'})
    differs = [name for name, a, b in zip(('status', 'type', 'length'), media, served, strict=True) if a != b]
    body = {'result': 'mismatch' if differs else 'ok', 'differs': differs,
            'media': dict(zip(('status', 'type', 'length'), media, strict=True)),
            'server': dict(zip(('status', 'type', 'length'), served, strict=True))}
    return json_response(body)
