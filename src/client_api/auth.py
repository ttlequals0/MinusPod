"""The one rule of the client path: an active device token in the Authorization header."""
from flask import g, request
from flask_limiter.util import get_remote_address

from api import coded_error_response, error_response, get_database, lockout_retry_after, retry_after_response
from api.auth_state import active_lockout, bearer_lockout_key, bearer_value, record_attempt
from client_api import client
from database.device_tokens import TOKEN_PREFIX

EXEMPT_ENDPOINTS = frozenset({'client.ping', 'client.pair_claim'})
# The one route that also takes the device feed key as ?key=, for players that cannot send a header.
FEED_KEY_ENDPOINTS = frozenset({'client.get_original_audio'})


def client_error(message: str, status: int, code: str | None = None):
    """An error body in the contract's ClientError shape."""
    return error_response(message, status) if code is None else coded_error_response(message, status, code)


def device_rate_key() -> str:
    """Rate-limit key: the device of the token when the hook has set one, else the remote address."""
    device = g.get('client_device')
    return f"device:{device['id']}" if device else get_remote_address()


@client.before_request
def require_device_token():
    """Set g.client_profile and g.client_device from the bearer token; reads no session and checks no CSRF."""
    if request.endpoint in EXEMPT_ENDPOINTS:
        return None
    db = get_database()
    ip = request.remote_addr or ''
    key = bearer_lockout_key(ip)
    locked_until = active_lockout(db, ip, key)
    if locked_until:
        retry = lockout_retry_after(locked_until)
        return retry_after_response(
            'Too many failed attempts; try again later', retry, 429, in_body=True, extra={'pollAfter': retry})
    token = bearer_value()
    if token is None and request.endpoint in FEED_KEY_ENDPOINTS and request.args.get('key') is not None:
        return _authenticate_feed_key(db, request.args['key'])
    # A value of another shape is refused before any token lookup.
    device = db.verify_device_token(token) if token is not None and token.startswith(TOKEN_PREFIX) else None
    profile = device.pop('profile') if device else None
    if profile is None:
        if token is not None:
            record_attempt(db, ip, False, key)
        return client_error('A valid device token is required', 401, 'invalid_token')
    g.client_profile = profile
    g.client_device = device
    return None


def _authenticate_feed_key(db, key: str):
    """Act as the device of a valid device feed key; a wrong key is a 401 that is not counted as a failed attempt."""
    device = db.verify_device_feed_key(key)
    profile = db.get_profile(device['profile_id']) if device else None
    if profile is None:
        return client_error('A valid device token is required', 401, 'invalid_token')
    g.client_profile = profile
    g.client_device = device
    return None
