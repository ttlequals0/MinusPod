"""The one rule of the client path: an active device token in the Authorization header."""
from flask import g, request
from flask_limiter.util import get_remote_address

from api import error_response, get_database, json_response, lockout_retry_after, retry_after_response
from api.auth_state import active_lockout, bearer_lockout_key, bearer_value, record_attempt
from client_api import client
from database.device_tokens import TOKEN_PREFIX

# The only endpoints that answer without a token.
EXEMPT_ENDPOINTS = frozenset({'client.ping', 'client.pair_claim'})


def client_error(message: str, status: int, code: str | None = None):
    """An error body in the contract's ClientError shape."""
    response = error_response(message, status)
    if code is not None:
        body = response.get_json()
        body['code'] = code
        response = json_response(body, status)
    return response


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
        return retry_after_response(
            'Too many failed attempts; try again later', lockout_retry_after(locked_until), 429, in_body=True)
    token = bearer_value()
    # A value of another shape is refused before any token lookup.
    device = db.verify_device_token(token) if token is not None and token.startswith(TOKEN_PREFIX) else None
    profile = db.get_profile(device['profile_id']) if device else None
    if profile is None:
        if token is not None:
            record_attempt(db, ip, False, key)
        return client_error('A valid device token is required', 401, 'invalid_token')
    g.client_profile = profile
    g.client_device = device
    return None
