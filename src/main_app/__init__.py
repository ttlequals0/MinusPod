"""Main Flask web server for podcast ad removal with web UI."""
import copy
import fcntl
import json
import logging
import logging.handlers
import os
import secrets
import signal
import socket
import sys
import threading
import time
import uuid
from base_url import close_scope, get_base_url, open_scope
from utils.feed_listener import (
    FeedListenerMiddleware, is_client_port_request, is_culvert_request, is_feed_listener_request,
)
from utils.feed_port import configured_client_port, configured_feed_port
from utils.session_defaults import _default_session_cookie_secure
from utils.paths import resolve_data_dir
from utils.process_info import running_in_container
from utils.trusted_proxy import PeerGatedProxyFix, parse_trusted_networks
# Re-exported: main_app.shutdown_event stays the same object every waiter uses.
from utils.shutdown import shutdown_event
from utils.http import safe_url_for_log
from utils.url import get_private_feed_hosts
# SingleLineFormatter stays importable from main_app for its test.
from utils.log_format import (  # noqa: F401
    QueryStringRedactingFilter, SingleLineFormatter, guard_handler_errors,
    install_exception_hooks, make_formatter)
from pathlib import Path

import defusedxml
# Neutralize DTD/external-entity expansion in every stdlib XML parser before
# anything else imports them. feedparser routes namespace handling through
# xml.sax, so this also hardens RSS ingestion.
defusedxml.defuse_stdlib()

from flask import Flask, Response, abort, g, request
from flask_compress import Compress

import config
import media_address
from llm_client import llm_disabled

# Configure structured logging
_logging_configured = False


class _RequestIDFilter(logging.Filter):
    """Enrich log records with the current Flask request_id, if any."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            from flask import g, has_request_context
            if has_request_context():
                rid = getattr(g, 'request_id', None)
                if rid:
                    record.request_id = rid
        except Exception:
            pass
        return True


LOG_FILE_MAX_BYTES = 10 * 1024 * 1024
LOG_FILE_BACKUPS = 5


def _add_log_file_handler(root, formatter, filters):
    """Attach the optional MINUSPOD_LOG_FILE handler; a file that cannot be opened is skipped with a warning."""
    log_file = os.environ.get('MINUSPOD_LOG_FILE')
    if not log_file:
        return
    try:
        os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            log_file, maxBytes=LOG_FILE_MAX_BYTES, backupCount=LOG_FILE_BACKUPS, encoding='utf-8')
    except OSError as exc:
        root.warning('Log file %s unavailable, logging to the console only: %s', log_file, exc)
        return
    handler.setFormatter(formatter)
    for log_filter in filters:
        handler.addFilter(log_filter)
    root.addHandler(handler)
    # Workers rotate independently, so a rotation can clobber a backup or leave a worker on a rotated file.
    if os.environ.get('GUNICORN_WORKERS', '2').strip() not in ('1', ''):
        root.warning('MINUSPOD_LOG_FILE with more than one worker: rotation is not coordinated; use GUNICORN_WORKERS=1')


def setup_logging():
    """Configure application logging.

    Environment variables:
        LOG_LEVEL: Logging level (DEBUG, INFO, WARNING, ERROR). Default: INFO
        LOG_FORMAT: Log output format ('text' or 'json'). Default: text
        MINUSPOD_LOG_FILE: Also write logs to this rotating file (10 MB, 5 backups). Default: unset
    """
    global _logging_configured
    if _logging_configured:
        return
    _logging_configured = True

    log_level = os.environ.get('LOG_LEVEL', 'INFO').upper()
    log_format = os.environ.get('LOG_FORMAT', 'text').lower()

    formatter = make_formatter(log_format)
    guard_handler_errors()
    install_exception_hooks()

    # Console handler only - Docker captures stdout for logging
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(formatter)
    # Stamp every record with the current Flask request_id when available
    # so the JSON formatter's request_id field is always accurate inside
    # request handlers.
    console_handler.addFilter(_RequestIDFilter())
    console_handler.addFilter(QueryStringRedactingFilter())

    # Configure root logger - clear existing handlers first to prevent duplicates
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(getattr(logging, log_level, logging.INFO))
    root.addHandler(console_handler)
    _add_log_file_handler(root, formatter, console_handler.filters)

    # Set specific logger levels
    logging.getLogger('werkzeug').setLevel(logging.INFO)
    logging.getLogger('urllib3').setLevel(logging.WARNING)

    # Third-party HTTP / LLM SDK loggers stay at WARNING even when LOG_LEVEL=DEBUG:
    # their DEBUG output is request/response dumps that bury real signal in Loki.
    # The app's own podcast.llm_io logger still emits prompt bodies at DEBUG.
    #
    # Names match exactly, so a transport that renames itself escapes this list
    # (openai 3.x moved to httpx2/httpcore2, unsuppressed until 2.89.4). Check it
    # when an SDK crosses a major version.
    for noisy in ('openai', 'httpx', 'httpcore', 'httpx2', 'httpcore2',
                  'anthropic', 'asyncio', 'charset_normalizer', 'requests', 'filelock'):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    # Create application loggers
    for name in ['podcast.api', 'podcast.feed', 'podcast.audio',
                 'podcast.transcribe', 'podcast.claude', 'podcast.refresh',
                 'podcast.llm_io']:
        logging.getLogger(name).setLevel(getattr(logging, log_level, logging.INFO))


setup_logging()
logger = logging.getLogger('podcast.app')
audio_logger = logging.getLogger('podcast.audio')

# Import components
from maintenance_lock import acquire_runtime_lock
from storage import Storage
from diagnostic_log import install as install_diagnostic_log
from rss_parser import RSSParser
from transcriber import Transcriber, helper as transcription_helper
from ad_detector import AdDetector
from audio_processor import AudioProcessor
from database import Database
from processing_queue import ProcessingQueue
from audio_analysis import AudioAnalyzer
from sponsor_service import SponsorService
from status_service import StatusService
from pattern_service import PatternService
from feed_key_state import stamp_cached_feeds
from secrets_crypto import ensure_generated_key, migrate_plaintext_secrets
from utils.subprocess_registry import terminate_all

# Initialize components
_runtime_lock_fd = acquire_runtime_lock(resolve_data_dir())
storage = Storage()
install_diagnostic_log(storage.data_dir)
rss_parser = RSSParser()
transcriber = Transcriber()
ad_detector = AdDetector()
audio_processor = AudioProcessor()
db = Database()
audio_analyzer = AudioAnalyzer(db=db)
sponsor_service = SponsorService(db)
status_service = StatusService()
pattern_service = PatternService(db)

# Graceful shutdown support
processing_queue = ProcessingQueue()
_previous_signal_handlers = {}
_shutdown_started = False

# One-shot startup backfills, version-gated via system_settings so they run only
# on the first boot that ships the corresponding code, not on every worker boot
# (which would rescan the episodes table on deployments that already ran them).
_BACKFILL_VERSION_KEY = 'startup_backfills_version'
_BACKFILL_VERSION = '2.76.0'
_stored_backfill_version = None
try:
    _stored_backfill_version = db.get_system_setting(_BACKFILL_VERSION_KEY)
except Exception as e:
    audio_logger.warning(f"Could not read backfill version marker: {e}")

if _stored_backfill_version != _BACKFILL_VERSION:
    try:
        backfilled = db.backfill_processing_history()
        if backfilled > 0:
            audio_logger.info(f"Backfilled {backfilled} records to processing_history")
    except Exception as e:
        audio_logger.warning(f"History backfill failed: {e}")

    try:
        deduped = db.deduplicate_patterns()
        if deduped > 0:
            audio_logger.info(f"Removed {deduped} duplicate patterns")
    except Exception as e:
        audio_logger.warning(f"Pattern deduplication failed: {e}")

    try:
        sponsors_extracted = db.extract_sponsors_for_patterns()
        if sponsors_extracted > 0:
            audio_logger.info(f"Extracted sponsors for {sponsors_extracted} patterns")
    except Exception as e:
        audio_logger.warning(f"Sponsor extraction failed: {e}")

    try:
        from database.patterns import suppress_differential_fp_texts
        fp_suppressed = suppress_differential_fp_texts(db)
        if fp_suppressed > 0:
            audio_logger.info(
                f"Suppressed {fp_suppressed} differential-hold false-positive "
                f"texts from cross-episode matching"
            )
    except Exception as e:
        audio_logger.warning(f"Differential FP-text suppression backfill failed: {e}")

    try:
        db.set_system_setting(_BACKFILL_VERSION_KEY, _BACKFILL_VERSION)
    except Exception as e:
        audio_logger.warning(f"Could not write backfill version marker: {e}")

def _validate_configured_base_urls():
    """Best-effort sanity check on operator-configured base URLs.

    Runs once at startup. Any env var or DB setting holding a URL the SSRF
    validator would refuse surfaces at ERROR, so an operator sees it during
    deploy instead of at the first outbound call. It never aborts startup; the
    fetch-time validators catch the same URL when used.
    """
    from utils.url import validate_base_url, SSRFError
    checks = [
        ('env:OPENAI_BASE_URL', os.environ.get('OPENAI_BASE_URL')),
        ('env:WHISPER_API_BASE_URL', os.environ.get('WHISPER_API_BASE_URL')),
        ('env:OPENROUTER_BASE_URL', os.environ.get('OPENROUTER_BASE_URL')),
        ('env:ANTHROPIC_BASE_URL', os.environ.get('ANTHROPIC_BASE_URL')),
    ]
    try:
        db_settings = db.get_all_settings()
    except Exception:
        db_settings = {}
    for key in ('openai_base_url', 'whisper_api_base_url'):
        entry = db_settings.get(key)
        if isinstance(entry, dict) and entry.get('value'):
            checks.append((f"db:{key}", entry['value']))

    for source, url in checks:
        if not url:
            continue
        try:
            validate_base_url(url)
        except SSRFError as exc:
            audio_logger.error(
                "Configured base URL failed SSRF validation at startup: source=%s url=%s reason=%s",
                source, safe_url_for_log(url), exc,
            )


_validate_configured_base_urls()
get_private_feed_hosts()  # logs invalid MINUSPOD_PRIVATE_FEED_HOSTS entries once


# Re-encrypt any legacy plaintext provider secrets under the current master
# passphrase. Idempotent on ``enc:v1:`` rows, so racing gunicorn workers cannot
# corrupt the DB; backup filenames include PID and a UUID suffix.
try:
    ensure_generated_key(db)
    migrate_plaintext_secrets(db)
except Exception as e:
    audio_logger.warning(f"Secret migration failed: {e}")

# The legacy OPENAI_API_KEY -> ANTHROPIC_API_KEY fallback was removed. Warn
# operators whose env still fits the old shape. The check is env-only so the
# warning fires once per worker boot regardless of migration sentinel state.
if not os.environ.get('OPENAI_API_KEY') and os.environ.get('ANTHROPIC_API_KEY'):
    audio_logger.warning(
        "OPENAI_API_KEY is not set but ANTHROPIC_API_KEY is. The "
        "cross-provider fallback has been removed; OpenAI-compatible "
        "requests will no longer use ANTHROPIC_API_KEY. Set "
        "OPENAI_API_KEY explicitly or configure an OpenAI provider "
        "via Settings."
    )


def _secret_key_lockfile_path() -> Path:
    """Secret-key lockfile location, resolved fresh so a relocated data dir is honoured."""
    return resolve_data_dir() / '.secret_key.lock'


class SecretKeyUnavailableError(RuntimeError):
    """Raised when the Flask secret key cannot be loaded or minted safely.

    Without a stable secret key, signed session cookies from one worker cannot be
    verified by another, and a forged cookie can't be told from a real one.
    Refuse to start rather than ship a diverging or attacker-controllable key.
    Set `SECRET_KEY` via env to bypass this (e.g. dev or ephemeral test envs).
    """


def get_or_create_secret_key():
    """Get secret key from database or create and persist one under flock.

    Raises SecretKeyUnavailableError if both the lockfile and the DB write fail;
    without coordination, two workers racing the mint path produce divergent
    keys and silently invalidate each other's sessions.
    """
    from database import Database
    _db = Database()

    secret_key = _db.get_setting('flask_secret_key')
    if secret_key:
        return secret_key

    lockfile = _secret_key_lockfile_path()
    try:
        lockfile.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    try:
        lock_fd = os.open(str(lockfile), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        logger.warning("Secret-key lockfile unavailable (%s); proceeding without flock", exc)
        lock_fd = None

    try:
        if lock_fd is not None:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)

        secret_key = _db.get_setting('flask_secret_key')
        if not secret_key:
            new_key = secrets.token_hex(32)
            try:
                _db.set_setting('flask_secret_key', new_key)
            except Exception as exc:
                if lock_fd is None:
                    raise SecretKeyUnavailableError(
                        "Refusing to start: secret key DB write failed and the lockfile "
                        "is unavailable, so we cannot guarantee workers agree on the key. "
                        f"Underlying error: {exc!r}. Set SECRET_KEY via env to bypass."
                    ) from exc
                raise
            secret_key = new_key
            logger.info("Generated and persisted new Flask secret key")
    finally:
        if lock_fd is not None:
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            os.close(lock_fd)

    return secret_key


def graceful_shutdown(signum, frame):
    """Stop admission, drain this worker's runs, then continue server shutdown."""
    global _shutdown_started
    sig_name = signal.Signals(signum).name
    if _shutdown_started:
        logger.warning("Received %s again; forcing shutdown", sig_name)
        drain_seconds = 0
    else:
        _shutdown_started = True
        try:
            drain_seconds = int(os.environ.get('MINUSPOD_SHUTDOWN_DRAIN_SECONDS', '300'))
        except ValueError:
            drain_seconds = 300
        drain_seconds = min(max(drain_seconds, 0), 3600)
    logger.info(f"Received {sig_name} signal, initiating graceful shutdown...")

    shutdown_event.set()
    # The relay socket closes now so the relay marks this instance offline, not after the drain.
    try:
        culvert_lifecycle.stop_active()
    except Exception as exc:
        logger.warning("culvert shutdown failed: %s", exc)

    deadline = time.monotonic() + drain_seconds
    owned = processing_queue.owned_active_run_ids()
    if owned:
        logger.info("Draining %d processing run(s) for up to %d seconds",
                    len(owned), drain_seconds)
    while owned and time.monotonic() < deadline:
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
        owned = processing_queue.owned_active_run_ids()
    if owned is None:
        while time.monotonic() < deadline:
            time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
            owned = processing_queue.owned_active_run_ids()
            if owned == []:
                break
    if owned:
        logger.warning("Shutdown drain expired with %d processing run(s) active", len(owned))

    # Release the background-leader flock explicitly. Linux frees it on FD close,
    # so this is defensive: on NFS and layers with buggy close-on-exit semantics,
    # LOCK_UN is the only way to guarantee release inside the graceful window.
    lock_file = getattr(_try_become_background_leader, '_lock_file', None)
    if lock_file is not None:
        try:
            fcntl.flock(lock_file, fcntl.LOCK_UN)
            logger.info("Released background leader lock")
        except Exception as exc:
            logger.warning("Failed to release background leader lock: %s", exc)

    # Final at the client first, so a loader waiting on the helper cannot spawn a new one while the registry kills it.
    try:
        transcription_helper.get_client().terminate('shutdown')
    except Exception as exc:
        logger.warning("transcription helper shutdown failed: %s", exc)

    try:
        terminate_all(timeout=5.0)
    except Exception as exc:
        logger.warning("subprocess_registry terminate_all failed: %s", exc)

    previous = _previous_signal_handlers.get(signum)
    if callable(previous) and previous is not graceful_shutdown:
        previous(signum, frame)
    raise SystemExit(0)


def _background_leader_lock_path() -> Path:
    """Background-leader lockfile location, resolved fresh so a relocated data dir is honoured."""
    return resolve_data_dir() / '.background_leader.lock'


def _try_become_background_leader() -> bool:
    """Try to acquire exclusive lock for background thread ownership.

    Only one Gunicorn worker should run background tasks (RSS refresh, queue
    processor), to avoid SQLite write contention.
    """
    lock_path = _background_leader_lock_path()
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_file = open(lock_path, 'a')
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Keep file handle open (lock released when process exits)
        _try_become_background_leader._lock_file = lock_file
        return True
    except OSError:
        return False


def _init_sentry():
    """Opt-in Sentry bootstrap.

    Enabled only when both ``SENTRY_DSN`` and ``sentry-sdk`` are available.
    Scrubs cookies, the ``Authorization`` and ``X-CSRF-Token`` headers, and any
    URL-query key whose lowercased name contains ``key``, ``secret``, ``token``
    or ``password`` before events leave the process. No performance tracing.
    """
    dsn = os.environ.get('SENTRY_DSN', '').strip()
    if not dsn:
        return

    try:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration
    except ImportError:
        audio_logger.warning(
            "SENTRY_DSN is set but sentry-sdk is not installed; skipping Sentry init"
        )
        return

    _SECRET_QUERY_HINTS = ('key', 'secret', 'token', 'password')

    def _scrub(event, _hint):
        request_data = event.get('request') or {}
        headers = request_data.get('headers') or {}
        for header in list(headers):
            if header.lower() in ('authorization', 'cookie', 'x-csrf-token'):
                headers[header] = '[scrubbed]'

        query_string = request_data.get('query_string')
        if isinstance(query_string, str) and '=' in query_string:
            scrubbed_pairs = []
            for pair in query_string.split('&'):
                name, _, value = pair.partition('=')
                if any(h in name.lower() for h in _SECRET_QUERY_HINTS):
                    scrubbed_pairs.append(f"{name}=[scrubbed]")
                else:
                    scrubbed_pairs.append(pair)
            request_data['query_string'] = '&'.join(scrubbed_pairs)

        event.pop('_meta', None)
        return event

    sentry_sdk.init(
        dsn=dsn,
        integrations=[FlaskIntegration()],
        traces_sample_rate=0.0,
        send_default_pii=False,
        before_send=_scrub,
        release=os.environ.get('MINUSPOD_RELEASE') or None,
        environment=os.environ.get('SENTRY_ENVIRONMENT') or 'production',
    )
    audio_logger.info("Sentry initialized (DSN configured)")


_init_sentry()


# Initialize Flask app
app = Flask(__name__)

# Reverse-proxy awareness. Cloudflare + cloudflared puts the real client IP in
# X-Forwarded-For, so request.remote_addr is the tunnel's loopback hop. The
# lockout in api/auth.py keys on remote_addr; without ProxyFix every failed login
# looks like 127.0.0.1 and lockout never fires. Configure via
# MINUSPOD_TRUSTED_PROXY_COUNT=1 (most single-proxy setups) or higher.
_trusted_proxy_hops = int(os.environ.get('MINUSPOD_TRUSTED_PROXY_COUNT', '0') or 0)
if _trusted_proxy_hops > 0:
    # Forwarded headers are honored only from a trusted socket peer.
    _trusted_proxies_raw = os.environ.get('MINUSPOD_TRUSTED_PROXIES', '')
    app.wsgi_app = PeerGatedProxyFix(
        app.wsgi_app, _trusted_proxy_hops, parse_trusted_networks(_trusted_proxies_raw),
    )
    if not _trusted_proxies_raw.strip():
        audio_logger.warning(
            "MINUSPOD_TRUSTED_PROXIES is not set; trusting forwarded headers from "
            "loopback and private addresses. Set it to your proxy's address and "
            "bind the published port to loopback (MINUSPOD_BIND_ADDRESS=127.0.0.1)."
        )
    # Log without formatting the raw env-derived value; an operator who
    # wants the exact hop count can read MINUSPOD_TRUSTED_PROXY_COUNT. This
    # keeps CodeQL's py/clear-text-logging-sensitive-data heuristic quiet.
    audio_logger.debug("ProxyFix enabled from MINUSPOD_TRUSTED_PROXY_COUNT")
else:
    # Docker deployments behind a proxy typically need this; a loud warn
    # on startup saves a support round-trip when lockout appears not to
    # work.
    if running_in_container():
        audio_logger.warning(
            "Running in a container without MINUSPOD_TRUSTED_PROXY_COUNT set; "
            "remote_addr will reflect the proxy hop, not the real client. "
            "Login lockout decisions will be inaccurate behind Cloudflare / "
            "nginx unless you set MINUSPOD_TRUSTED_PROXY_COUNT."
        )


class _UrlPrefixMiddleware:
    """Serve the app under config.URL_PREFIX whether or not the proxy strips it."""

    def __init__(self, wsgi_app):
        self.wsgi_app = wsgi_app

    def __call__(self, environ, start_response):
        prefix = config.URL_PREFIX
        if prefix:
            environ['SCRIPT_NAME'] = prefix
            path = environ.get('PATH_INFO', '')
            if path == prefix or path.startswith(prefix + '/'):
                environ['PATH_INFO'] = path[len(prefix):]
        return self.wsgi_app(environ, start_response)


app.wsgi_app = _UrlPrefixMiddleware(app.wsgi_app)

# Outermost, so forwarded headers cannot change which port a request is judged on.
_feed_port = configured_feed_port()
_client_port = configured_client_port()
if _feed_port or _client_port:
    app.wsgi_app = FeedListenerMiddleware(app.wsgi_app, _feed_port, _client_port)

# Session configuration for authentication
app.secret_key = os.environ.get('SECRET_KEY') or get_or_create_secret_key()
app.config['SESSION_COOKIE_SECURE'] = _default_session_cookie_secure()
app.config['SESSION_COOKIE_PATH'] = config.cookie_path()
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = os.environ.get('SESSION_COOKIE_SAMESITE', 'Strict')
# Ceiling only; each session's real idle limit is enforced in api.auth_state.
app.config['PERMANENT_SESSION_LIFETIME'] = config.SESSION_LIFETIME_HOURS_MAX * 3600

# Hard cap on request body size, chosen to cover the largest legitimate request
# (OPML import and patterns export both target ~10 MB); pure JSON endpoints can
# reject well below this per route. Clients get 413 Payload Too Large above it.
app.config['MAX_CONTENT_LENGTH'] = 10 * 1024 * 1024

# Enable gzip compression for responses
compress = Compress()
app.config['COMPRESS_MIMETYPES'] = [
    'application/json',
    'text/html',
    'text/xml',
    'application/xml',
    'application/rss+xml',
    'text/plain',
]
app.config['COMPRESS_LEVEL'] = 6  # Balance between speed and compression
app.config['COMPRESS_MIN_SIZE'] = 500  # Only compress responses > 500 bytes
compress.init_app(app)

# CORS is intentionally not enabled. MinusPod is single-origin; the Vite dev
# server at :5173 proxies /api/* to :8000, so cross-origin requests never reach
# Python. Removing flask-cors closed an allow-credentials-from-any-origin footgun.

# Import and register API blueprint
from api import api as api_blueprint, init_limiter, limiter, register_api_routing_errors
from api.csrf import apply_csrf_cookie
from api.auth_state import (
    announce_generated_setup_token, cookie_auth, ensure_generated_setup_token, load_request_auth, session_cookie_secure,
)
from client_api import client as client_blueprint
from main_app.session_interface import IdleExpiryCookieSessionInterface
app.session_interface = IdleExpiryCookieSessionInterface()
app.register_blueprint(api_blueprint)
app.register_blueprint(client_blueprint)
register_api_routing_errors(app)


@app.before_request
def _attach_request_id():
    """Populate Flask ``g.request_id`` from the inbound ``X-Request-ID`` header
    or a fresh UUID hex. It is propagated to the JSON log formatter via a filter
    and echoed on the response so clients can correlate."""
    from flask import g, request
    inbound = request.headers.get('X-Request-ID', '').strip()
    g.request_id = inbound[:128] if inbound else uuid.uuid4().hex[:16]


def _serves_feed(endpoint, method):
    return method in ('GET', 'HEAD') and endpoint in FEED_LISTENER_ENDPOINTS


# Listener check -> whether the port serves (endpoint, method); the client port also serves every client endpoint.
_LISTENER_GATES = (
    (is_feed_listener_request, _serves_feed),
    (is_client_port_request, lambda endpoint, method: (endpoint or '').startswith('client.') or _serves_feed(endpoint, method)),
)


# A url_value_preprocessor because blueprint URL preprocessors can answer before any before_request hook.
@app.url_value_preprocessor
def _gate_feed_listener(endpoint, values):
    """On a listener port, 404 every endpoint the port does not serve."""
    for on_port, allows in _LISTENER_GATES:
        if on_port():
            if not allows(endpoint, request.method):
                abort(Response(status=404))
            return


@app.before_request
def _check_session():
    """Reset this request's auth state and mark it for one check on first use; anonymous pages read no settings."""
    # Public feed endpoints never read the session, so their responses stay cacheable.
    load_request_auth(check=not is_sessionless_request())


@app.before_request
def _require_culvert_feed_key():
    """A request through Culvert needs a valid feed key on every feed route, before any handler runs."""
    if is_culvert_request() and request.endpoint in FEED_LISTENER_ENDPOINTS:
        refuse_unkeyed_feed_request(db, request.view_args or {})


init_limiter(app)


@app.teardown_request
def _rollback_leaked_transaction(exc):
    """Guard point for issue #566; see Database.rollback_open_transaction."""
    from flask import request
    db.clear_leaked_transaction(audio_logger, f"{request.method} {request.path}")


@app.after_request
def _echo_request_id(response):
    from flask import g
    rid = getattr(g, 'request_id', None)
    if rid:
        response.headers['X-Request-ID'] = rid
    return response


@app.before_request
def _open_base_url_scope():
    """One base-URL settings read per request, shared by feed URLs and the cookie Secure flag."""
    g.base_url_scope_token = open_scope()


@app.teardown_request
def _close_base_url_scope(_exc):
    close_scope(g.pop('base_url_scope_token', None))


@app.after_request
def _apply_csrf_cookie(response):
    """Mint a CSRF cookie alongside the session cookie so the frontend can set
    the X-CSRF-Token header on mutating requests. Delegated to
    api.csrf.apply_csrf_cookie; see that module for the contract.

    Public podcast-app endpoints opt out: a session they cannot use costs them a
    `Vary: Cookie` that makes their (often large) responses uncacheable. See
    main_app.routes.PUBLIC_FEED_ENDPOINTS.
    """
    if is_sessionless_request():
        return response
    cookie_secure = app.config.get('SESSION_COOKIE_SECURE', True)
    state = cookie_auth()
    if state is not None and state.signed_in:
        cookie_secure = session_cookie_secure(cookie_secure)
    return apply_csrf_cookie(response, cookie_secure)


@app.after_request
def _apply_security_headers(response):
    """Attach baseline security headers to every response.

    HSTS is only meaningful over HTTPS and would break clients that reach the
    instance on plain HTTP for recovery, so it is opt-in via env. CSP is scoped
    to HTML responses (checked via Content-Type) so RSS, VTT and JSON payloads
    and podcast-app consumer endpoints get no policy they cannot enforce.
    """
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'DENY')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    if os.environ.get('MINUSPOD_ENABLE_HSTS', 'false').lower() == 'true':
        response.headers.setdefault(
            'Strict-Transport-Security',
            'max-age=31536000; includeSubDomains'
        )
    content_type = (response.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
    if content_type == 'text/html':
        response.headers.setdefault(
            'Content-Security-Policy',
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' https://fonts.gstatic.com; "
            "img-src 'self' data: https:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'"
        )
    elif content_type == 'application/json':
        # JSON API responses cannot execute script, but a permissive CSP
        # still helps if a browser is tricked into rendering one. Lock it
        # down to deny everything and block framing.
        response.headers.setdefault(
            'Content-Security-Policy',
            "default-src 'none'; frame-ancestors 'none'"
        )
    return response

# Register routes from routes module
from main_app.feed_auth import refuse_unkeyed_feed_request
from main_app.routes import FEED_LISTENER_ENDPOINTS, is_sessionless_request, register_routes
register_routes(app)
limiter.exempt(app.view_functions['serve_ui'])

# Re-export public API for downstream consumers
from main_app.feeds import (
    refresh_rss_feed, refresh_all_feeds, invalidate_feed_cache, get_feed_map, replace_default_oneoffs_artwork,
)
from main_app.processing import start_background_processing
from main_app.background import (
    background_rss_refresh, background_queue_processor,
    reset_stuck_processing_episodes, start_deferred_upgrade_steps,
)
from whisper_pool import set_background_role
from podping_listener import podping_listener_loop
import community_outbox
import culvert_lifecycle
import db_backup_service
import stall_watchdog
from youtube import ytdlp
from status_service import reconcile_startup_state

# The logo as ASCII: mirrored waveform with the strikethrough (the minus)
# and the wordmark. Logged once at leader startup so the running version
# is easy to spot in container logs.
_BANNER = r"""
        |
  |   |   |   |
| | | | | | | | |     _______ __                     ______           __
-------------------  |   |   |__|.-----.--.--.-----.|   __ \.-----.--|  |
| | | | | | | | |    |       |  ||     |  |  |__ --||    __/|  _  |  _  |
  |   |   |   |      |__|_|__|__||__|__|_____|_____||___|   |_____|_____|
        |
"""


def _background_threads_enabled() -> bool:
    """Whether to start the daemon threads below.

    Tests import this module for the app object, which used to start a real RSS
    refresh, queue processor and podping listener against the test database and
    made assertions depend on which module won the leader lock first.
    """
    background_threads = os.environ.get('MINUSPOD_BACKGROUND_THREADS')
    if background_threads in ('0', '1'):
        return background_threads == '1'
    return 'pytest' not in sys.modules


def _log_missing_model_settings(db_instance):
    """Log one ERROR line naming any of the three model settings left unset; silent under none."""
    if llm_disabled():
        return
    missing_models = [
        key for key in ('claude_model', 'verification_model', 'chapters_model')
        if not db_instance.get_setting(key)
    ]
    if missing_models:
        logger.error(
            f"No model configured for: {', '.join(missing_models)}. "
            "Set them in Settings > AI models, or set OPENAI_MODEL and restart."
        )


def _start_culvert(is_leader: bool):
    """Start the relay lifecycle thread in the background leader; not under tests or the demo snapshot backend."""
    if not (is_leader and _background_threads_enabled()):
        return None
    thread = threading.Thread(
        target=culvert_lifecycle.culvert_loop, args=(app, db, shutdown_event), name='culvert-lifecycle', daemon=True)
    thread.start()
    logger.info("Started Culvert lifecycle thread (active only when culvert_enabled)")
    return thread


def _start_feed_marker_stamp():
    """Mark feeds cached before the render marker existed, off the startup path; not under tests."""
    if not _background_threads_enabled():
        return None

    def run():
        try:
            stamped, settled = stamp_cached_feeds(db, storage, should_stop=shutdown_event.is_set)
            logger.info("Cached feed markers: %d added%s", stamped, '' if settled else ', the rest on the next start')
        except Exception as exc:
            logger.warning("Cached feed markers not added: %s", type(exc).__name__)

    thread = threading.Thread(target=run, name='feed-marker-stamp', daemon=True)
    thread.start()
    return thread


# Startup initialization (runs when module is imported by gunicorn)
def _startup():
    """Initialize the application on startup.

    Gunicorn runs N workers; only one is the background leader. Operator-facing
    banners (version, base URL, LLM verification, web UI hint) fire only on the
    leader so the boot log has one copy, not N. Followers emit one DEBUG line.
    """

    is_leader = _try_become_background_leader()
    set_background_role(is_leader)

    # Reset any episodes stuck in 'processing' status from previous crash.
    # Leader-only - the followers would just race the same UPDATE.
    if is_leader:
        # Slots without a recorded start time cannot be told from a recycled
        # pid. Ones that carry it are left alone: a respawned leader has
        # sibling workers whose runs are still live.
        processing_queue.drop_slots_without_start_time()
        processing_queue.reconcile_dead_owners()
        reset_stuck_processing_episodes()
        reconcile_startup_state(db)
        media_address.reset_stale_keys_consent(db)
        _start_feed_marker_stamp()
        community_outbox.release_stranded(db)
        announce_generated_setup_token(db)
    else:
        ensure_generated_setup_token(db)

    # Register signal handlers for graceful shutdown (every worker needs them).
    for shutdown_signal in (signal.SIGTERM, signal.SIGINT):
        _previous_signal_handlers[shutdown_signal] = signal.getsignal(shutdown_signal)
        signal.signal(shutdown_signal, graceful_shutdown)
    logger.debug("Registered signal handlers for graceful shutdown")

    # Every worker: a stall is per-process, and only the leader's threads
    # would otherwise be sampled.
    if _background_threads_enabled():
        stall_watchdog.start()
        # The version cache is per process and any worker can serve Settings.
        ytdlp.start_baked_version_warmup()

    base_url = get_base_url(db)

    if is_leader:
        from utils.app_version import APP_VERSION
        # lstrip: journald-backed log drivers (podman) drop records whose
        # first line is blank, eating the whole banner (#567 discussion).
        logger.info("%s                     v%s  https://github.com/ttlequals0/minuspod",
                    _BANNER.lstrip('\n'), APP_VERSION)
        logger.info(f"MinusPod v{APP_VERSION} starting...")

        logger.info(f"BASE_URL: {base_url}")
        if config.URL_PREFIX and not base_url.rstrip('/').endswith(config.URL_PREFIX):
            logger.warning(
                "MINUSPOD_URL_PREFIX is set but BASE_URL does not include it; "
                "feed URLs will be wrong until BASE_URL ends with the prefix")

        # Verify LLM endpoint is reachable. Leader-only - all workers run
        # on the same host and reach the same network, so a single verify
        # covers the deployment.
        try:
            from llm_client import verify_llm_connection
            verify_llm_connection()
        except Exception as e:
            logger.warning(f"LLM verification skipped: {e}")

        # Surface unconfigured models loudly: an install can legitimately
        # boot with none set, but it must not fail silently at first use.
        try:
            _log_missing_model_settings(db)
        except Exception as e:
            logger.warning(f"Model configuration check skipped: {e}")

        # Seed sponsor and normalization data. It is idempotent (per-startup
        # name-diff insert) but must run on the leader only, or workers race on
        # writes and trigger "database is locked" cascades on reprocess.
        sponsor_service.seed_initial_data()
        logger.info("Sponsor service initialized (leader)")

        # Env-seeded feed auth must never fail closed without a key.
        from main_app.feed_auth import ensure_feed_auth_key
        ensure_feed_auth_key(db)
        db_backup_service.warn_if_dest_unusable(db)
        replace_default_oneoffs_artwork()

        if _background_threads_enabled():
            # A restart may follow a database restore, so make the sync compare once.
            db.bump_gpodder_change()
            # Start background RSS refresh thread
            refresh_thread = threading.Thread(target=background_rss_refresh, daemon=True)
            refresh_thread.start()
            logger.info("Started background refresh thread")

            # Start background queue processor thread for auto-processing
            queue_thread = threading.Thread(target=background_queue_processor, daemon=True)
            queue_thread.start()
            logger.info("Started auto-process queue processor thread")

            # Upgrade scans run here, not under the startup lock the other worker waits on.
            start_deferred_upgrade_steps()

            # Start podping listener thread (active only when podping_enabled)
            podping_thread = threading.Thread(target=podping_listener_loop, daemon=True)
            podping_thread.start()
            logger.info("Started podping listener thread (active only when podping_enabled)")
        else:
            logger.debug("Background threads not started")
        _start_culvert(is_leader)

        # No inline initial RSS refresh: background_rss_refresh (started above)
        # staggers due feeds from its first tick, draining a fresh boot in batches;
        # an inline sequential pass would only block leader boot.

        logger.info(f"Web UI available at: {base_url}/ui/")
    else:
        logger.debug("Follower worker booted; background threads managed by leader")


_startup()
