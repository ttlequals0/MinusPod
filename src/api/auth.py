"""Authentication routes: /auth/* endpoints."""
import logging

from flask import current_app, request
from werkzeug.security import generate_password_hash, check_password_hash

from database.api_tokens import MAX_NAME_LENGTH, ApiTokenError
from base_url import get_base_url
from utils.session_defaults import base_url_is_https
from api.auth_state import (
    active_lockout, announce_generated_setup_token, setup_log_location, session_cookie_secure, authenticate_session, current_auth, password_is_set, record_attempt,
    setup_decision, setup_is_complete, sign_out,
)
from api.csrf import validate as csrf_validate

from api import (
    api, limiter, log_request, json_response, error_response,
    get_database, locked_out_response,
)

logger = logging.getLogger('podcast.api')


def _session_cookie_will_be_dropped(secure_cookie, request_is_secure, base_url):
    """True when a just-set session cookie won't survive in the browser.

    It is marked Secure but the request arrived over plain HTTP, so the browser drops
    it. Suppressed when BASE_URL is https: TLS is terminated upstream and the request
    only looks insecure because the proxy hop count is unset (warned about separately).
    """
    if not secure_cookie or request_is_secure:
        return False
    return not base_url_is_https(base_url)


def _warn_if_session_cookie_unstorable():
    """Log how to fix the silent login-bounce loop a Secure cookie causes over
    plain HTTP. Called right after authenticating so the warning lands next to
    the successful-login line in the operator's logs."""
    if _session_cookie_will_be_dropped(
        session_cookie_secure(current_app.config.get('SESSION_COOKIE_SECURE', True)),
        request.is_secure,
        get_base_url(),
    ):
        logger.warning(
            "Login authenticated over plain HTTP while SESSION_COOKIE_SECURE is "
            "enabled; the browser will discard the session cookie and bounce the "
            "user back to the login screen. Set SESSION_COOKIE_SECURE=false to "
            "serve over plain HTTP, or put the UI behind HTTPS."
        )


# ========== Authentication Endpoints ==========

@api.route('/auth/status', methods=['GET'])
@log_request
def auth_status():
    """Return password and session state, plus first-run setup needs; no auth required."""
    db = get_database()
    auth = current_auth()
    setup_required = auth.required and not auth.password_set
    # Revealed only before a password exists, so a configured instance discloses nothing.
    setup = None if auth.password_set else setup_decision(db)
    return json_response({
        'passwordSet': auth.password_set,
        'authenticated': auth.authenticated,
        'setupRequired': setup_required,
        'setupAccess': setup and setup.access,
        'setupTokenSource': setup and setup.source,
        'setupLogLocation': setup and setup_log_location(),
        # Learned only by an authenticated caller, so the UI needs no second request in the common case.
        'setupComplete': setup_is_complete(db) if auth.authenticated else None,
    })


@api.route('/auth/login', methods=['POST'])
@limiter.limit("3 per minute")
@limiter.limit("10 per hour")
@log_request
def auth_login():
    """Login with password. Body: {"password", "rememberMe" (optional bool, longer session)}."""
    db = get_database()
    stored_hash = db.get_setting('app_password')
    password_set = stored_hash is not None and stored_hash != ''

    if not password_set:
        if current_auth().required:
            return error_response('Set the application password before logging in', 503)
        return json_response({
            'authenticated': True,
            'message': 'No password configured'
        })

    ip = request.remote_addr or ''

    # Lockout fires only on public IPs so operators behind RFC1918, CGNAT, Docker bridges
    # or Tailscale ULA are not locked out by an attacker sharing their NAT. Flask-limiter
    # still rate-limits everyone.
    locked_until = active_lockout(db, ip)
    if locked_until:
        logger.warning("Login attempt on locked IP %s (until %s)", ip, locked_until)
        return locked_out_response(locked_until)

    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get('password'), str):
        return error_response('Password is required', 400)

    remember = data.get('rememberMe', False)
    if not isinstance(remember, bool):
        return error_response('rememberMe must be a boolean', 400)

    password = data['password']

    if not stored_hash or not check_password_hash(stored_hash, password):
        logger.warning(f"Failed login attempt from {ip}")
        record_attempt(db, ip, False)
        return error_response('Invalid password', 401)

    record_attempt(db, ip, True)

    # Rotate the session on login so a pre-auth cookie can't ride the new authenticated state (fixation).
    generation = db.auth_generation_if_password_equal(stored_hash)
    if generation is None:
        return error_response('Password changed during login; try again', 409)
    authenticate_session(db, generation, remembered=remember)
    logger.info(f"Successful login from {ip}")
    _warn_if_session_cookie_unstorable()

    return json_response({
        'authenticated': True,
        'message': 'Login successful'
    })


@api.route('/auth/logout', methods=['POST'])
@log_request
def auth_logout():
    """Logout and clear session.

    Listed in AUTH_EXEMPT_PATHS so an expired session can still call it, which skips the
    blueprint CSRF check in check_auth(). Enforced manually here so a cross-site POST
    cannot end a live session; callers without a live sign-in skip the token check.
    """
    csrf_err = csrf_validate(request)
    if csrf_err:
        logger.warning("CSRF check failed on /auth/logout ip=%s", request.remote_addr)
        return error_response(csrf_err, 403)

    sign_out(get_database())
    logger.info(f"Logout from {request.remote_addr}")

    return json_response({
        'authenticated': False,
        'message': 'Logged out successfully'
    })


@api.route('/auth/password', methods=['PUT'])
@limiter.limit("3 per hour")
@log_request
def auth_set_password():
    """Set or change the application password.

    Body: {"currentPassword" (required if one is set), "newPassword" (min 12 chars)}.
    An empty or null newPassword removes password protection.
    Optional boolean "revokeApiTokens" (default true) applies only when changing an existing password.
    """
    data = request.get_json()
    if not data:
        return error_response('Request body required', 400)

    db = get_database()
    current_hash = db.get_setting('app_password')
    password_set = current_hash is not None and current_hash != ''

    # If password is set, verify current password
    if password_set:
        current_password = data.get('currentPassword', '')
        if not check_password_hash(current_hash, current_password):
            logger.warning(f"Failed password change attempt from {request.remote_addr}")
            return error_response('Current password is incorrect', 401)

    new_password = data.get('newPassword', '')
    revoke_tokens = data.get('revokeApiTokens', True)
    if not isinstance(revoke_tokens, bool):
        return error_response('revokeApiTokens must be a boolean', 400)

    # Remove password protection if empty
    if not new_password:
        replaced = db.replace_password_and_revoke(current_hash, '')
        if replaced is None:
            return error_response('Password changed; try again', 409)
        sign_out(db)
        logger.info(f"Password protection removed by {request.remote_addr}")
        announce_generated_setup_token(db)
        return json_response({
            'message': 'Password protection removed',
            'passwordSet': False,
            'apiTokensRevoked': replaced[1]
        })

    # Validate new password (grandfathered: pre-existing hashes with shorter
    # passwords still verify cleanly; the new minimum only applies to the
    # set/change path).
    if len(new_password) < 12:
        return error_response('Password must be at least 12 characters', 400)

    # Pin the hash method so security decisions are visible in code rather
    # than depending on whichever default werkzeug ships today.
    password_hash = generate_password_hash(new_password, method='scrypt')
    remembered = current_auth().remembered
    replaced = db.replace_password_and_revoke(
        current_hash, password_hash, revoke_tokens=revoke_tokens and password_set)
    if replaced is None:
        return error_response('Password changed; try again', 409)
    generation, tokens_revoked = replaced
    logger.info(f"Password {'changed' if password_set else 'set'} by {request.remote_addr}")

    # Rotate the session on password change for the same reason as /auth/login.
    authenticate_session(db, generation, remembered=remembered)
    _warn_if_session_cookie_unstorable()

    return json_response({
        'message': f"Password {'changed' if password_set else 'set'} successfully",
        'passwordSet': True,
        'apiTokensRevoked': tokens_revoked
    })


# ========== API Tokens (session only; see SESSION_ONLY_ENDPOINTS) ==========

@api.route('/auth/tokens', methods=['GET'])
@log_request
def list_api_tokens():
    """Active API tokens: id, name, prefix and timestamps, never the token or its hash."""
    return json_response({'tokens': get_database().list_api_tokens()})


@api.route('/auth/tokens', methods=['POST'])
@limiter.limit('10 per hour')
@log_request
def create_api_token():
    """Create an API token. Body: {"name"}. The plaintext token is in this response only."""
    data = request.get_json(silent=True)
    name = data.get('name') if isinstance(data, dict) else None
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_NAME_LENGTH:
        return error_response(f'name must be 1 to {MAX_NAME_LENGTH} characters', 400)
    db = get_database()
    if not password_is_set(db):
        return error_response('Set an application password before creating API tokens', 409)
    try:
        created = db.create_api_token(name.strip())
    except ApiTokenError as exc:
        return error_response(str(exc), 409)
    logger.info("API token %d created by %s", created['id'], request.remote_addr)
    response = json_response(created, 201)
    response.headers['Cache-Control'] = 'no-store'
    return response


@api.route('/auth/tokens', methods=['DELETE'])
@limiter.limit('5 per hour')
@log_request
def revoke_all_api_tokens():
    """Revoke every API token at once, for a suspected compromise."""
    count = get_database().revoke_all_api_tokens()
    logger.info("All API tokens (%d) revoked by %s", count, request.remote_addr)
    return json_response({'revoked': count})


@api.route('/auth/tokens/<int:token_id>', methods=['DELETE'])
@limiter.limit('30 per hour')
@log_request
def revoke_api_token(token_id):
    """Revoke an API token; it stops working immediately."""
    if not get_database().revoke_api_token(token_id):
        return error_response('API token not found', 404)
    logger.info("API token %d revoked by %s", token_id, request.remote_addr)
    return json_response({'revoked': True})
