"""Shared authentication state and session revocation checks."""

import logging
import ipaddress
import math
import os
import secrets
import time
from dataclasses import dataclass, replace

from flask import g, has_request_context, request, session

from base_url import effective_base_url, env_base_url
from config import coerce_bool_setting, get_env_backed_int
from database import Database
from database.api_tokens import TOKEN_PREFIX, hash_token
from database.settings import GENERATED_SETUP_TOKEN_KEY
from utils.feed_port import configured_feed_port
from utils.process_info import running_in_container
from utils.trusted_proxy import direct_peer, is_tokenless_setup_peer, parse_peer
from utils.session_defaults import base_url_is_https
from utils.validation import is_public_ip_for_lockout


logger = logging.getLogger('podcast.api')

AUTH_GENERATION_KEY = 'auth_session_generation'
SESSION_GENERATION_KEY = 'auth_generation'
SESSION_REMEMBERED_KEY = 'auth_remembered'
SESSION_LAST_USED_KEY = 'auth_last_used'
CSRF_SESSION_KEY = '_csrf_token'
# Any of these in the session means a check is needed before cookies are written.
_AUTH_MARKER_KEYS = ('authenticated', SESSION_GENERATION_KEY, SESSION_LAST_USED_KEY)
LAST_USED_REFRESH_SECONDS = 60
CLOCK_SKEW_SECONDS = 60
# Probes answer without the session check so a database failure cannot turn them into a 500.
AUTH_HOOK_EXEMPT_ENDPOINTS = frozenset({'api.health_live', 'api.health_check'})
# Pairing and launcher routes answer to the launcher secret or a pairing token, never a session.
APP_PAIRING_ENDPOINTS = frozenset({
    'api.app_pairing_create', 'api.app_pairing_state', 'api.app_pairing_feeds', 'api.app_pairing_address',
    'api.app_culvert_state', 'api.app_culvert_reconnect',
    'api.app_update_state', 'api.app_processing_count',
})
# Routes an API token can never call: credential and session management, config import, secret reveal.
SESSION_ONLY_ENDPOINTS = frozenset({
    'api.list_api_tokens', 'api.create_api_token', 'api.revoke_api_token', 'api.revoke_all_api_tokens',
    'api.auth_set_password', 'api.auth_logout',
    'api.rotate_master_passphrase', 'api.get_sb_user_id', 'api.get_community_instance_id',
    'api.preview_runtime_config_import', 'api.apply_runtime_config_import',
    'api.update_db_backup_settings',
    'api.get_encryption_key', 'api.acknowledge_encryption_key', 'api.update_base_url',
    'api.enable_culvert', 'api.disable_culvert', 'api.set_culvert_server_url', 'api.reset_culvert_address',
    'api.rotate_culvert_secret',
})
BEARER_INVALID = 'invalid'
BEARER_LOCKED = 'locked'
# Bearer failures count under their own auth_failures key, apart from password logins.
_BEARER_KEY_PREFIX = 'bearer:'
_SETUP_KEY_PREFIX = 'setup:'
SETUP_NONE = 'none'
SETUP_TOKEN = 'token'
SETUP_UNAVAILABLE = 'unavailable'
SETUP_SOURCE_ENV = 'env'
SETUP_SOURCE_GENERATED = 'generated'
_SETUP_TOKEN_BYTES = 32
# Generated tokens already announced by this process, so the log line is not repeated.
_announced_setup_tokens: set[str] = set()
_HOLDER = 'auth_holder'


@dataclass(frozen=True)
class AuthState:
    """One request's auth result; signed_in means the session holds a live sign-in."""
    password_set: bool
    required: bool
    authenticated: bool
    signed_in: bool
    remembered: bool = False
    limit_seconds: int | None = None
    token_id: int | None = None
    bearer_error: str | None = None


# Used when a request reads auth state the request hook never stored.
_HOOK_MISSING = AuthState(password_set=True, required=True, authenticated=False, signed_in=False)


def _now() -> float:
    return time.time()


def valid_last_used(value) -> bool:
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value))


def session_limit_seconds(remembered: bool) -> int:
    """Idle limit for a session: the Remember me days or the normal hours."""
    if remembered:
        return get_env_backed_int('session_remember_days') * 86400
    return get_env_backed_int('session_lifetime_hours') * 3600


def current_generation(db) -> int:
    return db.get_setting_int(AUTH_GENERATION_KEY, default=0)


SETUP_COMPLETED_SETTING = 'setup_completed'


def setup_is_complete(db) -> bool:
    """The one reading of the first-run completion flag, shared by /auth/status and /setup/state."""
    return db.get_setting_bool(SETUP_COMPLETED_SETTING)


def password_is_set(db) -> bool:
    return bool(db.get_setting('app_password'))


def _auth_forced() -> bool:
    return os.environ.get('MINUSPOD_REQUIRE_AUTH', 'false').lower() == 'true'


def authentication_required(db) -> bool:
    return password_is_set(db) or _auth_forced()


def _bearer_token() -> str | None:
    """The mp_ token in an API request's Authorization header; other schemes and bearer values are not ours."""
    if request.blueprint != 'api':
        return None
    scheme, _, value = request.headers.get('Authorization', '').partition(' ')
    value = value.strip()
    if scheme.lower() != 'bearer' or not value.startswith(TOKEN_PREFIX):
        return None
    return value


def bearer_lockout_key(ip: str) -> str:
    return _BEARER_KEY_PREFIX + ip


def setup_lockout_key(ip: str) -> str:
    return _SETUP_KEY_PREFIX + ip


def active_lockout(db, ip: str, key: str | None = None) -> str | None:
    """The ISO time an active lockout ends, or None; only public IPs are ever locked out."""
    return db.check_lockout(key or ip) if is_public_ip_for_lockout(ip) else None


def record_attempt(db, ip: str, ok: bool, key: str | None = None) -> None:
    """Count a failed attempt, or clear the count on success; a no-op for non-public IPs."""
    if not is_public_ip_for_lockout(ip):
        return
    if ok:
        db.record_auth_success(key or ip)
    else:
        db.record_auth_failure(key or ip)


def effective_setup_token(db=None, create: bool = False) -> tuple[str | None, str | None]:
    """(token, source) for the first password: env wins; a generated token exists only while auth is forced and no password is set.

    Reads only unless ``create``; request paths must not write.
    """
    env = os.environ.get('MINUSPOD_SETUP_TOKEN', '')
    if env:
        return env, SETUP_SOURCE_ENV
    if not _auth_forced():
        return None, None
    db = db or Database()
    try:
        if password_is_set(db):
            return None, None
        token = db.get_setting(GENERATED_SETUP_TOKEN_KEY)
        if not token and create:
            token = db.get_or_create_generated_setup_token(secrets.token_urlsafe(_SETUP_TOKEN_BYTES))
    except Exception:
        logger.exception("Could not read or create the generated setup token")
        return None, None
    return (token, SETUP_SOURCE_GENERATED) if token else (None, None)


def _setup_token_required() -> bool:
    return coerce_bool_setting(os.environ.get('MINUSPOD_SETUP_TOKEN_REQUIRED', ''))


def ensure_generated_setup_token(db=None) -> None:
    """Store the generated token if one is needed and missing; every worker calls this at startup."""
    effective_setup_token(db, create=True)


def setup_log_location() -> str:
    """Category of place the generated setup token is logged: container, file or console (never a path)."""
    if running_in_container():
        return 'container'
    return 'file' if os.environ.get('MINUSPOD_LOG_FILE') else 'console'


def announce_generated_setup_token(db=None) -> None:
    """Log the generated token once per process while no password exists, creating it if missing; the only place it is logged."""
    token, source = effective_setup_token(db, create=True)
    if source != SETUP_SOURCE_GENERATED or token in _announced_setup_tokens:
        return
    _announced_setup_tokens.add(token)
    opening = ("First-run setup: enter this setup token on the setup page to set the password" if _setup_token_required()
               else "First-run setup needs no token from a private network; to set the password through a reverse "
                    "proxy or from a public address, enter this setup token")
    if setup_log_location() == 'container':
        logger.warning("%s: %s (find it again with `docker compose logs minuspod`)", opening, token)
    else:
        logger.warning("%s: %s", opening, token)


@dataclass(frozen=True)
class SetupDecision:
    """What this caller needs to set the first password, and the token that would satisfy it."""
    access: str
    token: str | None
    source: str | None


_PROXY_MARKER_HEADERS = ('X-Forwarded-For', 'Forwarded', 'X-Forwarded-Proto', 'X-Forwarded-Host',
                         'X-Forwarded-Port', 'X-Real-IP', 'Via')


def _host_is_local(host: str) -> bool:
    """True when the Host header names localhost or a loopback IP literal (port stripped, IPv6 brackets handled)."""
    host = host.strip()
    if host.startswith('['):
        end = host.find(']')
        if end < 0:
            return False
        name = host[1:end]
    else:
        name = host.rsplit(':', 1)[0] if host.count(':') == 1 else host
    name = name.rstrip('.').lower()
    if name == 'localhost':
        return True
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        return False
    return (ip.ipv4_mapped or ip).is_loopback if ip.version == 6 else ip.is_loopback


def setup_decision(db=None) -> SetupDecision:
    """The one decision behind /auth/status and the password route; access is none, token or unavailable."""
    token, source = effective_setup_token(db)
    # Setting an env token opts in to the gate even when required auth is off.
    if not _auth_forced() and not token:
        return SetupDecision(SETUP_NONE, token, source)
    direct = not any(h in request.headers for h in _PROXY_MARKER_HEADERS) and _host_is_local(request.headers.get('Host', ''))
    peer = direct_peer(request.environ)
    parsed = parse_peer(peer)
    if direct and parsed is not None:
        if parsed.is_loopback:
            return SetupDecision(SETUP_NONE, token, source)
        # Only generated-token installs: an env token or the opt-out keeps every non-loopback caller gated.
        if source == SETUP_SOURCE_GENERATED and not _setup_token_required() and is_tokenless_setup_peer(peer):
            return SetupDecision(SETUP_NONE, token, source)
    return SetupDecision(SETUP_TOKEN if token else SETUP_UNAVAILABLE, token, source)


def _check_bearer(db, token: str, required: bool) -> AuthState:
    """Authenticate by token alone; the session cookie is never read, so a token request has no cookie authority."""
    ip = request.remote_addr or ''
    key = bearer_lockout_key(ip)
    if active_lockout(db, ip, key):
        return AuthState(True, required, authenticated=False, signed_in=False,
                         bearer_error=BEARER_LOCKED)
    token_id = db.verify_api_token(token)
    if token_id is None:
        logger.warning("Rejected API token from %s", ip)
        record_attempt(db, ip, False, key)
        return AuthState(True, required, authenticated=False, signed_in=False,
                         bearer_error=BEARER_INVALID)
    # signed_in stays False: CSRF and the CSRF cookie apply only to cookie sign-ins.
    return AuthState(True, required, authenticated=True, signed_in=False, token_id=token_id)


def session_hash() -> str | None:
    """The request session's key in signed_out_sessions: a hash of its CSRF token, which signing out requires."""
    token = session.get(CSRF_SESSION_KEY)
    return hash_token(token) if token else None


def check_session(db) -> AuthState:
    """Apply the idle and generation checks to the request session, clearing it when they fail."""
    password_set = password_is_set(db)
    required = password_set or _auth_forced()
    token = _bearer_token() if password_set else None
    if token is not None:
        return _check_bearer(db, token, required)
    if not session.get('authenticated'):
        # Leftover auth keys can never sign in; drop them so the cookie is not kept alive.
        if required and _session_has_auth_marker():
            session.clear()
        return AuthState(password_set, required, authenticated=not required, signed_in=False)
    remembered = bool(session.get(SESSION_REMEMBERED_KEY, False))
    if not required:
        return AuthState(password_set, required, authenticated=True, signed_in=True,
                         remembered=remembered)
    signed_out = AuthState(password_set, required, authenticated=False, signed_in=False)
    now = _now()
    last_used = session.get(SESSION_LAST_USED_KEY)
    if not valid_last_used(last_used) or last_used - now > CLOCK_SKEW_SECONDS:
        session.clear()
        return signed_out
    limit = session_limit_seconds(remembered)
    idle = now - last_used
    # A revoked session is dropped so its response deletes the cookie and mints no CSRF token.
    if (idle > limit or session.get(SESSION_GENERATION_KEY) != current_generation(db)
            or db.session_signed_out(session_hash())):
        session.clear()
        return signed_out
    # Concurrent refreshes may be lost; that only shortens the idle period.
    if idle >= LAST_USED_REFRESH_SECONDS:
        session[SESSION_LAST_USED_KEY] = now
    return AuthState(password_set, required, authenticated=True, signed_in=True,
                     remembered=remembered, limit_seconds=limit)


class _RequestAuth:
    """Auth bookkeeping for one request; ignored by any other request sharing the same g."""
    __slots__ = ('request', 'pending', 'state', 'failed', 'ended')

    def __init__(self, req, pending: bool):
        self.request = req
        self.pending = pending
        self.state = None
        self.failed = False
        self.ended = None


def _holder(create: bool = False) -> _RequestAuth | None:
    if not has_request_context():
        return None
    req = request._get_current_object()
    holder = g.get(_HOLDER)
    # A preserved test-client context can keep g alive across requests, so match the request.
    if holder is None or holder.request is not req:
        if not create:
            return None
        holder = _RequestAuth(req, pending=False)
        setattr(g, _HOLDER, holder)
    return holder


def refresh_auth(db=None, state: AuthState | None = None) -> AuthState | None:
    """Store this request's auth state: the one given, or a fresh session check; no-op outside a request."""
    if not has_request_context():
        return None
    if state is None:
        state = check_session(db or Database())
    holder = _holder(create=True)
    holder.state, holder.pending = state, False
    return state


def load_request_auth(check: bool = True) -> None:
    """Before-request hook: drop any earlier request's auth state and mark this one for a lazy check."""
    setattr(g, _HOLDER, _RequestAuth(
        request._get_current_object(),
        pending=check and request.endpoint not in AUTH_HOOK_EXEMPT_ENDPOINTS))


def stored_auth() -> AuthState | None:
    """The auth state already resolved for this request, or None."""
    holder = _holder()
    return holder.state if holder else None


def _record_failure(exc: Exception) -> None:
    holder = _holder(create=True)
    holder.state, holder.pending, holder.failed = None, False, True
    logger.error("Session check failed: %s: %s", type(exc).__name__, exc)


def resolve_auth() -> AuthState | None:
    """Run the pending session check once and cache it; None when it failed or the hook never ran."""
    holder = _holder()
    if holder is None:
        return None
    if holder.state is None and holder.pending:
        try:
            refresh_auth()
        except Exception as exc:
            _record_failure(exc)
    return holder.state


def _session_has_auth_marker() -> bool:
    return any(session.get(key) is not None for key in _AUTH_MARKER_KEYS)


def cookie_auth() -> AuthState | None:
    """State for cookie decisions: checked only when the session carries a sign-in marker."""
    holder = _holder()
    if holder is None:
        return None
    if holder.state is None and holder.pending and _session_has_auth_marker():
        return resolve_auth()
    return holder.state


def session_ended_during_request() -> bool:
    """Whether the session ended after its check. The browser may hold a newer one, so the response must set no cookie."""
    holder = _holder()
    if holder is None or holder.state is None or not holder.state.signed_in:
        return False
    if holder.ended is None:
        try:
            db = Database()
            # Without a password, check_session accepts a session of any generation.
            holder.ended = (db.session_ended(session.get(SESSION_GENERATION_KEY), session_hash())
                            and authentication_required(db))
        except Exception as exc:
            logger.error("Session check failed: %s: %s", type(exc).__name__, exc)
            holder.ended = True
    return holder.ended


def auth_check_failed() -> bool:
    """Whether this request's session check raised or found no stored state."""
    holder = _holder()
    return bool(holder and holder.failed and holder.state is None)


def note_missing_auth() -> None:
    """Log, once per request, that auth state was read before the hook stored it."""
    holder = _holder(create=True)
    if holder is not None and holder.failed:
        return
    logger.error("Auth state read before the request hook stored it; treating as signed out")
    if holder is not None:
        holder.failed = True


def current_auth() -> AuthState:
    """This request's auth state, checked on first use; signed out when the check is unavailable."""
    state = resolve_auth()
    if state is None:
        note_missing_auth()
        return _HOOK_MISSING
    return state


def authenticate_session(
        db, generation: int | None = None, remembered: bool = False) -> None:
    session.clear()
    session.permanent = True
    session['authenticated'] = True
    session[SESSION_GENERATION_KEY] = (
        current_generation(db) if generation is None else generation
    )
    session[SESSION_REMEMBERED_KEY] = remembered
    session[SESSION_LAST_USED_KEY] = _now()
    refresh_auth(state=AuthState(
        password_set=True, required=True, authenticated=True, signed_in=True,
        remembered=remembered, limit_seconds=session_limit_seconds(remembered)))
    # Made by this request, so a failing check must not withhold its cookies.
    _holder().ended = False


def sign_out(db) -> AuthState:
    """End the session for every copy of its cookie and record the signed-out state for this request."""
    signed_out = session_hash()
    session.clear()
    # Stored first so a failing re-check cannot leave the earlier signed-in state in place.
    before = stored_auth() or _HOOK_MISSING
    refresh_auth(state=replace(before, authenticated=not before.required, signed_in=False,
                               remembered=False, limit_seconds=None))
    if signed_out:
        db.record_signed_out_session(signed_out)
    return refresh_auth(db)


def recheck_auth(db) -> AuthState:
    """Re-run the session check after a settings change; if it fails, nothing from before is trusted."""
    try:
        return refresh_auth(db)
    except Exception:
        holder = _holder(create=True)
        holder.state, holder.pending, holder.failed = None, False, True
        raise


def session_cookie_secure(configured: bool) -> bool:
    """Secure flag for this response: the startup value, or the base URL / request when auto and no env BASE_URL."""
    explicit = os.environ.get('SESSION_COOKIE_SECURE')
    if explicit is not None and explicit.strip().lower() != 'auto':
        return configured
    if not has_request_context():
        return configured
    # BASE_URL is the public feed address when a feed listener is on, so only the request decides.
    if configured_feed_port():
        return request.is_secure
    if env_base_url() is not None:
        return configured
    url = effective_base_url()[0]
    # Follow the request so plain-http LAN logins work; an https address turns Secure on but a saved http one never off.
    return request.is_secure or base_url_is_https(url)
