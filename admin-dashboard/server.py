"""MinusPod Admin Dashboard: serves the static UI and forwards allowlisted admin calls.

Standard library only. Upstream admin tokens stay server-side and never reach the browser.
"""

import collections
import datetime
import hashlib
import hmac
import http.client
import http.cookies
import json
import logging
import math
import os
import re
import secrets
import signal
import socket
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

log = logging.getLogger("dashboard")


def read_version(path):
    try:
        return Path(path).read_text(encoding="utf-8").strip() or "dev"
    except OSError:
        return "dev"


VERSION = read_version(Path(__file__).resolve().parent / "VERSION")

COOKIE_NAME = "mp_admin_session"
SESSION_IDLE_SECONDS = 12 * 3600
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 300
MAX_REQUEST_BODY = 16 * 1024
MAX_LOGIN_BODY = 4 * 1024
MAX_UPSTREAM_BODY = 4 * 1024 * 1024
UPSTREAM_TIMEOUT = 15.0
MIN_PASSWORD_LENGTH = 12
MAX_SESSIONS = 10000
# Soft: past this many failures per window, only addresses that already failed are refused (a clean one can still sign in).
GLOBAL_SOFT_FAILURES = 20
# Hard: failures plus in-flight attempts per window past which every login is refused; bounds distributed guessing.
GLOBAL_HARD_ATTEMPTS = 300
MAX_TRACKED_ADDRS = 4096
# Per-socket-operation timeout, so a silent client cannot hold a handler thread.
REQUEST_TIMEOUT = 10.0
# Overall time allowed to receive one request (headers plus body); a slow drip is closed.
REQUEST_DEADLINE = 20.0
# Concurrent connections served at once; further ones get an immediate 503.
MAX_CONNECTIONS = 64
# Concurrent connections per client address (X-Forwarded-For behind a trusted proxy), so one source cannot fill the pool.
MAX_CONNECTIONS_PER_ADDR = 16
MAX_LOGIN_DERIVATIONS = 4
SCRYPT_PARAMS = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}
COOKIE_SECURE_MODES = ("auto", "always", "never")
SERVICES = ("culvert", "adsieve")
CLOUDFLARE_GRAPHQL_URL = "https://api.cloudflare.com/client/v4/graphql"
CLOUDFLARE_CACHE_SECONDS = 300
CLOUDFLARE_WINDOW_DAYS = 7
# Durable Object duration is billed at a flat 128 MB.
DO_BILLED_GB = 0.125
DO_MEMORY_LIMIT_MB = 128
# Incoming WebSocket messages bill at 20 to 1 as Durable Object requests.
DO_WEBSOCKET_RATIO = 20
# Workers Free plan daily limits: (key, limit)
CLOUDFLARE_CAPS = (
    ("worker_requests", 100_000),
    ("durable_object_requests", 100_000),
    ("durable_object_duration", 13_000),
    ("d1_rows_written", 100_000),
    ("d1_rows_read", 5_000_000),
)
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")

CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}
CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
}

HASH = r"[0-9a-f]{64}"
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
QUERY_VALUE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
RETRY_AFTER_OK = re.compile(r"[A-Za-z0-9 ,:+-]{1,64}")
HOST_ENTRY = re.compile(r"(\[[0-9a-f:]+\]|[a-z0-9]([a-z0-9.-]*[a-z0-9])?)(:[0-9]{1,5})?")
TOKEN_OK = re.compile(r"[\x21-\x7e]{32,512}")
SETTINGS_PATH = re.compile(r"/api/settings/([a-z]+)(/test)?")
ACCOUNT_ID_OK = re.compile(r"[0-9a-f]{32}")
DATE_OK = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
PROXY_PATH = re.compile(r"/api/proxy/([a-z]+)(/.*)")
VERSION_OK = re.compile(r"[\x20-\x7e]{1,64}")
BUSY_MESSAGE = "The dashboard is handling too many connections. Try again shortly."


def _route(methods, pattern, template, query=()):
    return (frozenset(methods.split("|")), re.compile(pattern), template, frozenset(query))


# (methods, path regex, log template, allowed query keys); a path under /admin gets the bearer token
ROUTES = {
    "culvert": [
        _route("GET", r"/v1/health", "/v1/health"),
        _route("GET", r"/v1/contract", "/v1/contract"),
        _route("GET", r"/admin/v1/health", "/admin/v1/health"),
        _route("GET", r"/admin/v1/metrics", "/admin/v1/metrics"),
        _route("GET", r"/admin/v1/limits", "/admin/v1/limits"),
        _route("PUT", r"/admin/v1/limits/kill-switch", "/admin/v1/limits/kill-switch"),
        _route("GET", rf"/admin/v1/instances/{HASH}", "/admin/v1/instances/{h}"),
        _route("PUT", rf"/admin/v1/instances/{HASH}/limits", "/admin/v1/instances/{h}/limits"),
        _route("GET", r"/admin/v1/bans", "/admin/v1/bans"),
        _route("POST", r"/admin/v1/bans/from-url", "/admin/v1/bans/from-url"),
        _route("POST|DELETE", rf"/admin/v1/bans/tokens/{HASH}", "/admin/v1/bans/tokens/{h}"),
        _route("POST|DELETE", rf"/admin/v1/bans/networks/{HASH}", "/admin/v1/bans/networks/{h}"),
        _route(
            "POST", rf"/admin/v1/bans/networks/from-instance/{HASH}", "/admin/v1/bans/networks/from-instance/{h}"
        ),
    ],
    "adsieve": [
        _route("GET", r"/health", "/health"),
        _route("GET", r"/health/ready", "/health/ready"),
        _route("GET", r"/v1/stats", "/v1/stats"),
        _route(
            "GET",
            r"/admin/patterns",
            "/admin/patterns",
            ("status", "submitter", "sponsor_match", "downvoted_within_days", "after", "limit"),
        ),
        _route("POST", rf"/admin/patterns/{UUID}/remove", "/admin/patterns/{u}/remove"),
        _route("POST", rf"/admin/patterns/{UUID}/restore", "/admin/patterns/{u}/restore"),
        _route("POST|DELETE", rf"/admin/patterns/{UUID}/lock", "/admin/patterns/{u}/lock"),
        _route("POST", rf"/admin/patterns/{UUID}/link", "/admin/patterns/{u}/link"),
        _route("POST", rf"/admin/patterns/{UUID}/correct", "/admin/patterns/{u}/correct"),
        _route("POST", rf"/admin/shows/{HASH}/archive", "/admin/shows/{h}/archive"),
        _route("GET", r"/admin/submitters", "/admin/submitters", ("shadowbanned", "after", "limit")),
        _route("GET", rf"/admin/submitters/{HASH}", "/admin/submitters/{h}"),
        _route("POST", rf"/admin/submitters/{HASH}/shadowban", "/admin/submitters/{h}/shadowban"),
        _route("POST", rf"/admin/ip-hashes/{HASH}/shadowban", "/admin/ip-hashes/{h}/shadowban"),
        _route("GET", r"/admin/ad-scopes", "/admin/ad-scopes"),
        _route("POST", r"/admin/ad-scopes", "/admin/ad-scopes"),
    ],
}

PROBES = {
    "culvert": ("/v1/health", "/admin/v1/health", ""),
    "adsieve": ("/health", "/admin/submitters", "limit=1"),
}


class DashboardError(Exception):
    def __init__(self, status, code, message, headers=None):
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}


class ConfigError(Exception):
    pass


def validate_base_url(value, allow_http=False):
    """Return the normalised base URL or raise ValueError."""
    if not isinstance(value, str) or not value or len(value) > 512:
        raise ValueError("The URL must be a non-empty string.")
    if any(ord(c) < 0x21 or ord(c) > 0x7E for c in value):
        raise ValueError("The URL must not contain spaces or non-ASCII characters.")
    if "?" in value or "#" in value or "%" in value or "\\" in value:
        raise ValueError("The URL must not contain a query, fragment or escapes.")
    parts = urllib.parse.urlsplit(value)
    host = parts.hostname
    if not host or "@" in parts.netloc:
        raise ValueError("The URL needs a host and must not contain credentials.")
    try:
        parts.port
    except ValueError:
        raise ValueError("The URL has an invalid port.") from None
    if not (parts.scheme == "https" or (parts.scheme == "http" and (host in LOOPBACK_HOSTS or allow_http))):
        raise ValueError("The URL must use https (http is allowed only for localhost).")
    path = parts.path.rstrip("/")
    if path and (not re.fullmatch(r"(/[A-Za-z0-9._~-]+)+", path) or ".." in path.split("/")):
        raise ValueError("The URL path contains unsupported characters.")
    return f"{parts.scheme}://{parts.netloc.lower()}{path}"


def validate_token(value):
    if not isinstance(value, str) or not TOKEN_OK.fullmatch(value):
        raise ValueError("The token must be 32 to 512 printable ASCII characters with no spaces.")
    return value


def validate_account_id(value):
    if not isinstance(value, str) or not ACCOUNT_ID_OK.fullmatch(value):
        raise ValueError("The account ID must be exactly 32 lowercase hexadecimal characters.")
    return value


def cloudflare_changes(body, env_keys=()):
    """Validate a Cloudflare settings body; return {key: value or None}. Raises DashboardError."""
    if not isinstance(body, dict) or not body or set(body) - {"accountId", "token"}:
        raise DashboardError(422, "invalid_body", "Send a JSON object with accountId or token.")
    for key in body:
        if key in env_keys:
            raise DashboardError(409, "set_by_environment", f"The {key} is set by an environment variable.")
    changes = {}
    for key, check, code in (("accountId", validate_account_id, "invalid_account_id"), ("token", validate_token, "invalid_token")):
        if key not in body:
            continue
        try:
            changes[key] = check(body[key]) if body[key] is not None else None
        except ValueError as exc:
            raise DashboardError(422, code, str(exc)) from None
    return changes


@dataclass
class Config:
    password: str | None
    auth_required: bool = True
    data_dir: Path = Path("/data")
    static_dir: Path = Path(__file__).resolve().parent / "static"
    trust_proxy: bool = False
    cookie_secure: str = "auto"
    allow_http_upstream: bool = False
    upstream_timeout: float = UPSTREAM_TIMEOUT
    env_settings: dict = field(default_factory=dict)  # {service: {"url": str, "token": str}}
    env_cloudflare: dict = field(default_factory=dict)  # {"accountId": str, "token": str}
    allowed_hosts: frozenset = frozenset()
    request_timeout: float = REQUEST_TIMEOUT
    request_deadline: float = REQUEST_DEADLINE

    @classmethod
    def from_env(cls, env, host="127.0.0.1"):
        password = env.get("DASHBOARD_PASSWORD") or None
        no_auth = env.get("DASHBOARD_NO_AUTH") == "1"
        if no_auth and host in LOOPBACK_HOSTS:
            auth_required = False
        elif password is None or len(password) < MIN_PASSWORD_LENGTH:
            hint = " DASHBOARD_NO_AUTH=1 is honoured only when DASHBOARD_HOST is a loopback address." if no_auth else ""
            raise ConfigError(
                f"DASHBOARD_PASSWORD must be set to at least {MIN_PASSWORD_LENGTH} characters.{hint}"
            )
        else:
            auth_required = True
        cookie_secure = (env.get("DASHBOARD_COOKIE_SECURE") or "auto").lower()
        if cookie_secure not in COOKIE_SECURE_MODES:
            raise ConfigError(f"DASHBOARD_COOKIE_SECURE must be one of: {', '.join(COOKIE_SECURE_MODES)}.")
        allow_http = env.get("DASHBOARD_ALLOW_HTTP_UPSTREAM") == "1"
        env_settings = {}
        for svc in SERVICES:
            prefix = svc.upper()
            entry = {}
            try:
                if env.get(f"{prefix}_URL"):
                    entry["url"] = validate_base_url(env[f"{prefix}_URL"], allow_http)
                if env.get(f"{prefix}_ADMIN_TOKEN"):
                    entry["token"] = validate_token(env[f"{prefix}_ADMIN_TOKEN"])
            except ValueError as exc:
                raise ConfigError(f"{prefix} environment setting is invalid: {exc}") from None
            if "token" in entry and "url" not in entry:
                raise ConfigError(f"{prefix}_ADMIN_TOKEN requires {prefix}_URL to be set in the environment too.")
            env_settings[svc] = entry
        env_cloudflare = {}
        try:
            if env.get("CLOUDFLARE_ACCOUNT_ID"):
                env_cloudflare["accountId"] = validate_account_id(env["CLOUDFLARE_ACCOUNT_ID"])
            if env.get("CLOUDFLARE_API_TOKEN"):
                env_cloudflare["token"] = validate_token(env["CLOUDFLARE_API_TOKEN"])
        except ValueError as exc:
            raise ConfigError(f"CLOUDFLARE environment setting is invalid: {exc}") from None
        hosts = set()
        for item in (env.get("DASHBOARD_ALLOWED_HOSTS") or "").split(","):
            item = item.strip().lower()
            if not item:
                continue
            if not HOST_ENTRY.fullmatch(item):
                raise ConfigError("DASHBOARD_ALLOWED_HOSTS has an invalid entry; use comma-separated host[:port] values.")
            hosts.add(item)
        return cls(
            password=password,
            auth_required=auth_required,
            data_dir=Path(env.get("DASHBOARD_DATA_DIR") or "/data"),
            trust_proxy=env.get("DASHBOARD_TRUST_PROXY") == "1",
            cookie_secure=cookie_secure,
            allow_http_upstream=allow_http,
            env_settings=env_settings,
            env_cloudflare=env_cloudflare,
            allowed_hosts=frozenset(hosts),
        )


def origin_of(url):
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


class SettingsStore:
    """Service URL and token settings: env vars override the 0600 JSON file.

    A file token is stored with the origin it was saved for and is used only against that origin.
    """

    def __init__(self, config):
        self.config = config
        self.path = config.data_dir / "config.json"
        self.lock = threading.Lock()
        self.read_only = False
        self.data = self._load()

    def _load(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            raw = None
        if not isinstance(raw, dict):
            log.warning("settings file is unreadable or corrupt; settings are read-only until it is fixed")
            self.read_only = True
            return {}
        return raw

    def _file_value(self, service, key):
        entry = self.data.get(service)
        value = entry.get(key) if isinstance(entry, dict) else None
        return value if isinstance(value, str) and value else None

    def _effective(self, service):
        env = self.config.env_settings.get(service, {})
        url = env.get("url") or self._file_value(service, "url")
        token = env.get("token")
        if token is None:
            token = self._file_value(service, "token")
            if token is not None and (not url or self._file_value(service, "tokenOrigin") != origin_of(url)):
                token = None
        return url, token

    def effective(self, service):
        with self.lock:
            return self._effective(service)

    def view(self, service):
        env = self.config.env_settings.get(service, {})
        url, token = self.effective(service)
        return {
            "url": url,
            "tokenSet": token is not None,
            "urlFromEnv": "url" in env,
            "tokenFromEnv": "token" in env,
        }

    def update(self, service, body):
        """Apply a settings change; return True when a stored token was cleared."""
        if self.read_only:
            raise DashboardError(
                500, "storage_error", "The settings file is unreadable or corrupt. Fix or remove it, then restart."
            )
        if not isinstance(body, dict) or not body or set(body) - {"url", "token"}:
            raise DashboardError(422, "invalid_body", "Send a JSON object with url or token.")
        env = self.config.env_settings.get(service, {})
        for key in body:
            if key in env:
                raise DashboardError(409, "set_by_environment", f"The {key} is set by an environment variable.")
        changes = {}
        if "url" in body:
            if body["url"] is not None:
                try:
                    changes["url"] = validate_base_url(body["url"], self.config.allow_http_upstream)
                except ValueError as exc:
                    raise DashboardError(422, "invalid_url", str(exc)) from None
            else:
                changes["url"] = None
        if "token" in body:
            if body["token"] is not None:
                try:
                    changes["token"] = validate_token(body["token"])
                except ValueError as exc:
                    raise DashboardError(422, "invalid_token", str(exc)) from None
            else:
                changes["token"] = None
        with self.lock:
            entry = dict(self.data.get(service) or {})
            old_token = self._effective(service)[1]
            for key, value in changes.items():
                if value is None:
                    entry.pop(key, None)
                else:
                    entry[key] = value
            url = env.get("url") or entry.get("url")
            if changes.get("token") and not url:
                raise DashboardError(422, "invalid_token", "Set the URL first, or send it in the same request.")
            if changes.get("token"):
                entry["tokenOrigin"] = origin_of(url)
            elif entry.get("token") and (not url or entry.get("tokenOrigin") != origin_of(url)):
                entry.pop("token", None)
            if not entry.get("token"):
                entry.pop("tokenOrigin", None)
            cleared = old_token is not None and not entry.get("token") and "token" not in body and "token" not in env
            new_data = {**self.data, service: entry}
            try:
                self._write(new_data)
            except OSError:
                raise DashboardError(500, "storage_error", "The settings file could not be written.") from None
            self.data = new_data
            return cleared

    def cloudflare_effective(self):
        """Return (account_id, token), each None when unset; the environment wins over the file."""
        env = self.config.env_cloudflare
        with self.lock:
            return tuple(env.get(k) or self._file_value("cloudflare", k) for k in ("accountId", "token"))

    def cloudflare_view(self):
        env = self.config.env_cloudflare
        account_id, token = self.cloudflare_effective()
        return {
            "accountIdSet": account_id is not None,
            "tokenSet": token is not None,
            "accountIdFromEnv": "accountId" in env,
            "tokenFromEnv": "token" in env,
        }

    def cloudflare_update(self, body):
        if self.read_only:
            raise DashboardError(
                500, "storage_error", "The settings file is unreadable or corrupt. Fix or remove it, then restart."
            )
        changes = cloudflare_changes(body, self.config.env_cloudflare)
        with self.lock:
            entry = dict(self.data.get("cloudflare") or {})
            for key, value in changes.items():
                if value is None:
                    entry.pop(key, None)
                else:
                    entry[key] = value
            new_data = {**self.data, "cloudflare": entry}
            try:
                self._write(new_data)
            except OSError:
                raise DashboardError(500, "storage_error", "The settings file could not be written.") from None
            self.data = new_data

    def _write(self, data):
        directory = self.path.parent
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".config-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise


class Sessions:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.lock = threading.Lock()
        self.sessions = {}
        self.failures = collections.OrderedDict()
        self.global_failures = collections.deque()
        self.inflight = {}
        self.inflight_total = 0
        self.global_warned = False

    def create(self):
        now = self.clock()
        token = secrets.token_urlsafe(32)
        with self.lock:
            if len(self.sessions) >= MAX_SESSIONS:
                self.sessions = {k: v for k, v in self.sessions.items() if now - v < SESSION_IDLE_SECONDS}
            self.sessions[token] = now
        return token

    def valid(self, token):
        if not token:
            return False
        now = self.clock()
        with self.lock:
            seen = self.sessions.get(token)
            if seen is None:
                return False
            if now - seen >= SESSION_IDLE_SECONDS:
                del self.sessions[token]
                return False
            self.sessions[token] = now
            return True

    def drop(self, token):
        with self.lock:
            self.sessions.pop(token, None)

    def begin_login(self, addr):
        """Atomically check the limits and register an attempt; return seconds to wait, or 0 when registered."""
        now = self.clock()
        with self.lock:
            cutoff = now - LOGIN_WINDOW_SECONDS
            while self.global_failures and self.global_failures[0] <= cutoff:
                self.global_failures.popleft()
            if len(self.global_failures) < GLOBAL_SOFT_FAILURES:
                self.global_warned = False
            mine = [t for t in self.failures.get(addr, []) if t > cutoff]
            if mine:
                self.failures[addr] = mine
            else:
                self.failures.pop(addr, None)
            if len(self.global_failures) + self.inflight_total >= GLOBAL_HARD_ATTEMPTS:
                return self._wait(now, self.global_failures)
            if len(mine) + self.inflight.get(addr, 0) >= LOGIN_MAX_FAILURES:
                return self._wait(now, mine)
            if mine and len(self.global_failures) >= GLOBAL_SOFT_FAILURES:
                return self._wait(now, self.global_failures)
            self.inflight[addr] = self.inflight.get(addr, 0) + 1
            self.inflight_total += 1
            return 0

    @staticmethod
    def _wait(now, stamps):
        return max(1, int(LOGIN_WINDOW_SECONDS - (now - stamps[0])) + 1) if stamps else 1

    def finish_login(self, addr, success):
        """Settle an attempt: True clears the address, False records a failure, None only releases it."""
        now = self.clock()
        with self.lock:
            left = self.inflight.get(addr, 0) - 1
            if left > 0:
                self.inflight[addr] = left
            else:
                self.inflight.pop(addr, None)
            self.inflight_total = max(0, self.inflight_total - 1)
            if success:
                self.failures.pop(addr, None)
            elif success is False:
                if addr not in self.failures and len(self.failures) >= MAX_TRACKED_ADDRS:
                    self.failures.popitem(last=False)
                self.failures[addr] = [*self.failures.get(addr, []), now]
                self.failures.move_to_end(addr)
                self.global_failures.append(now)
                if len(self.global_failures) >= GLOBAL_SOFT_FAILURES and not self.global_warned:
                    self.global_warned = True
                    log.warning("many failed sign-ins across clients; addresses with failures are now rate limited")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _opener():
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context())
    )


def _timeout_error():
    return DashboardError(504, "upstream_timeout", "The upstream server took too long to answer.")


def _unreachable_error():
    return DashboardError(502, "upstream_unreachable", "The upstream server could not be reached.")


def _read_capped(resp, deadline):
    chunks, total = [], 0
    while True:
        if time.monotonic() > deadline:
            raise _timeout_error()
        chunk = resp.read(65536)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > MAX_UPSTREAM_BODY:
            raise DashboardError(502, "response_too_large", "The upstream response was larger than 4 MiB.")
        chunks.append(chunk)


def _fetch(req, timeout):
    """Send one prepared request; return (status, body bytes, retry_after or None), capped and without redirects."""
    deadline = time.monotonic() + timeout
    try:
        try:
            resp = _opener().open(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            resp = exc
        with resp:
            status = resp.status if hasattr(resp, "status") else resp.code
            retry = resp.headers.get("Retry-After")
            if 300 <= status < 400:
                raise DashboardError(502, "bad_upstream_response", "The upstream server answered with a redirect.")
            length = resp.headers.get("Content-Length")
            if length and length.isdigit() and int(length) > MAX_UPSTREAM_BODY:
                raise DashboardError(502, "response_too_large", "The upstream response was larger than 4 MiB.")
            data = _read_capped(resp, deadline)
    except DashboardError:
        raise
    except (TimeoutError, socket.timeout):
        raise _timeout_error() from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise _timeout_error() from None
        raise _unreachable_error() from None
    except (OSError, http.client.HTTPException):
        raise _unreachable_error() from None
    return status, data, retry


def upstream_call(base_url, token, method, path, query, body, timeout=UPSTREAM_TIMEOUT):
    """Send one request upstream; return (status, body bytes, retry_after or None)."""
    url = base_url + path + (f"?{query}" if query else "")
    headers = {"Accept": "application/json", "User-Agent": "minuspod-admin-dashboard"}
    if body:
        headers["Content-Type"] = "application/json"
    if token and path.startswith("/admin"):
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body or None, headers=headers, method=method)
    status, data, retry = _fetch(req, timeout)
    if data.strip():
        try:
            json.loads(data)
        except ValueError:
            raise DashboardError(502, "bad_upstream_response", "The upstream server did not answer with JSON.") from None
    if retry is not None and not RETRY_AFTER_OK.fullmatch(retry):
        retry = None
    return status, data, retry


def match_route(service, method, raw_path):
    """Return (route, allowed); route is the first path match, allowed is true if any match takes the method."""
    found = None
    for route in ROUTES.get(service, ()):
        methods, pattern, template, query = route
        if pattern.fullmatch(raw_path):
            if method in methods:
                return (methods, template, query), True
            found = found or (methods, template, query)
    return found, False


def clean_query(raw_query, allowed_keys):
    if not raw_query:
        return ""
    if not allowed_keys:
        raise DashboardError(403, "not_allowed", "That route does not take query parameters.")
    try:
        pairs = urllib.parse.parse_qsl(raw_query, keep_blank_values=True, strict_parsing=True, max_num_fields=10)
    except ValueError:
        raise DashboardError(403, "not_allowed", "The query string is not allowed.") from None
    seen = set()
    for key, value in pairs:
        if key not in allowed_keys or key in seen or not QUERY_VALUE.fullmatch(value):
            raise DashboardError(403, "not_allowed", "That query parameter is not allowed.")
        seen.add(key)
    return urllib.parse.urlencode(pairs)


class ClientSlots:
    """Concurrent connection count per client address; entries vanish when their count reaches zero."""

    def __init__(self, limit):
        self.limit = limit
        self.lock = threading.Lock()
        self.counts = {}

    def acquire(self, addr):
        with self.lock:
            used = self.counts.get(addr, 0)
            if used >= self.limit:
                return False
            self.counts[addr] = used + 1
            return True

    def release(self, addr):
        with self.lock:
            left = self.counts.get(addr, 0) - 1
            if left > 0:
                self.counts[addr] = left
            else:
                self.counts.pop(addr, None)


def _probe(base_url, token, path, query, timeout, want_version=False, with_token=False):
    out = {"ok": False, "status": None, "error": None}
    if want_version:
        out["version"] = None
    if with_token and not token:
        out["error"] = "no_token"
        return out
    try:
        status, data, _ = upstream_call(base_url, token if with_token else None, "GET", path, query, None, timeout)
    except DashboardError as exc:
        out["error"] = exc.code
        return out
    out["status"] = status
    out["ok"] = 200 <= status < 300
    if not out["ok"]:
        out["error"] = f"http_{status}"
    if want_version:
        try:
            version = json.loads(data).get("version")
        except (ValueError, AttributeError):
            version = None
        if isinstance(version, str) and VERSION_OK.fullmatch(version):
            out["version"] = version
    return out


CLOUDFLARE_USAGE_QUERY = """query($a:String!){viewer{accounts(filter:{accountTag:$a}){
 p:durableObjectsPeriodicGroups(limit:1000,filter:{date_geq:"FROM",date_leq:"TO"},orderBy:[date_ASC]){dimensions{date namespaceId} sum{activeTime exceededCpuErrors exceededMemoryErrors} max{memoryUsageBytes}}
 i:durableObjectsInvocationsAdaptiveGroups(limit:5000,filter:{date_geq:"FROM",date_leq:"TO"},orderBy:[date_ASC]){dimensions{date scriptName namespaceId type} sum{requests}}
 w:workersInvocationsAdaptive(limit:5000,filter:{date_geq:"FROM",date_leq:"TO"},orderBy:[date_ASC]){dimensions{date scriptName status} sum{requests}}
 d:d1AnalyticsAdaptiveGroups(limit:1000,filter:{date_geq:"FROM",date_leq:"TO"},orderBy:[date_ASC]){dimensions{date} sum{rowsRead rowsWritten}}
}}}"""
CLOUDFLARE_PING_QUERY = "query($a:String!){viewer{accounts(filter:{accountTag:$a}){accountTag}}}"
CLOUDFLARE_AUTH_HINTS = ("authentication", "authoriz", "authz", "permission", "does not have access", "not have access")
OTHER_SCRIPT = "other"


def _count(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def _rows(account, key):
    rows = account.get(key)
    return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []


def _row(row):
    dims, total, peak = row.get("dimensions"), row.get("sum"), row.get("max")
    return (dims if isinstance(dims, dict) else {}), (total if isinstance(total, dict) else {}), (peak if isinstance(peak, dict) else {})


def cloudflare_window(today):
    """The last CLOUDFLARE_WINDOW_DAYS UTC dates, oldest first, as YYYY-MM-DD strings."""
    return [(today - datetime.timedelta(days=n)).isoformat() for n in range(CLOUDFLARE_WINDOW_DAYS - 1, -1, -1)]


def cloudflare_usage_query(dates):
    if not all(DATE_OK.fullmatch(d) for d in (dates[0], dates[-1])):
        raise ValueError("bad date")
    return CLOUDFLARE_USAGE_QUERY.replace("FROM", dates[0]).replace("TO", dates[-1])


def _percent(value, limit):
    return round(value / limit * 100, 2)


def _gb(us):
    return us / 1e6 * DO_BILLED_GB


def normalize_usage(account, today):
    """Turn one account's GraphQL answer into per-day figures, per-script breakdowns and cap percents."""
    dates = cloudflare_window(today)
    days = {
        d: {"us": 0, "http": 0, "alarm": 0, "ws": 0, "worker": 0, "read": 0, "written": 0, "exc": 0, "res": 0, "cpu": 0, "mem": 0,
            "peak": 0, "scripts": {}}
        for d in dates
    }

    def script_row(day, name):
        return day["scripts"].setdefault(name or OTHER_SCRIPT, {"workerRequests": 0, "us": 0})

    # A namespace belongs to the script that invoked it most; namespace IDs stay on the server.
    by_namespace = {}
    for row in _rows(account, "i"):
        dims, total, _ = _row(row)
        if dims.get("namespaceId") and dims.get("scriptName"):
            key = (dims["namespaceId"], dims["scriptName"])
            by_namespace[key] = by_namespace.get(key, 0) + _count(total.get("requests"))
    owner = {}
    for (namespace, script), requests in sorted(by_namespace.items(), key=lambda kv: (-kv[1], kv[0][1])):
        owner.setdefault(namespace, script)

    for row in _rows(account, "p"):
        dims, total, peak = _row(row)
        day = days.get(dims.get("date"))
        if day is None:
            continue
        us = _count(total.get("activeTime"))
        day["us"] += us
        script_row(day, owner.get(dims.get("namespaceId")))["us"] += us
        day["cpu"] += _count(total.get("exceededCpuErrors"))
        day["mem"] += _count(total.get("exceededMemoryErrors"))
        day["peak"] = max(day["peak"], _count(peak.get("memoryUsageBytes")))
    for row in _rows(account, "i"):
        dims, total, _ = _row(row)
        day = days.get(dims.get("date"))
        kind = {"http": "http", "alarm": "alarm", "hibernation": "ws"}.get(dims.get("type"))
        if day is not None and kind:
            day[kind] += _count(total.get("requests"))
    for row in _rows(account, "w"):
        dims, total, _ = _row(row)
        day = days.get(dims.get("date"))
        if day is None:
            continue
        requests = _count(total.get("requests"))
        day["worker"] += requests
        script_row(day, dims.get("scriptName"))["workerRequests"] += requests
        if dims.get("status") == "scriptThrewException":
            day["exc"] += requests
        elif dims.get("status") == "exceededResources":
            day["res"] += requests
    for row in _rows(account, "d"):
        dims, total, _ = _row(row)
        day = days.get(dims.get("date"))
        if day is not None:
            day["read"] += _count(total.get("rowsRead"))
            day["written"] += _count(total.get("rowsWritten"))

    out_days, window_scripts, values_by_date = [], {}, {}
    for date in dates:
        day = days[date]
        gb = _gb(day["us"])
        ws_billed = math.ceil(day["ws"] / DO_WEBSOCKET_RATIO)
        do_requests = day["http"] + day["alarm"] + ws_billed
        values_by_date[date] = values = {
            "worker_requests": day["worker"], "durable_object_requests": do_requests, "durable_object_duration": gb,
            "d1_rows_written": day["written"], "d1_rows_read": day["read"],
        }
        scripts = []
        for name, item in sorted(day["scripts"].items()):
            scripts.append({"name": name, "workerRequests": item["workerRequests"], "durableObjectGbSeconds": round(_gb(item["us"]), 3)})
            acc = window_scripts.setdefault(name, {"workerRequests": 0, "us": 0})
            acc["workerRequests"] += item["workerRequests"]
            acc["us"] += item["us"]
        out_days.append({
            "date": date,
            "partial": date == today.isoformat(),
            "workerRequests": day["worker"],
            "durableObjects": {
                "gbSeconds": round(gb, 3),
                "requests": do_requests,
                "requestParts": {"http": day["http"], "alarm": day["alarm"], "websocketMessages": day["ws"], "websocketBilled": ws_billed},
            },
            "d1": {"rowsWritten": day["written"], "rowsRead": day["read"]},
            "problems": {
                "workerExceptions": day["exc"], "workerResourceLimitErrors": day["res"],
                "cpuLimitErrors": day["cpu"], "memoryLimitErrors": day["mem"],
            },
            "peakMemoryMb": round(day["peak"] / (1024 * 1024), 1),
            "percents": {key: _percent(values[key], limit) for key, limit in CLOUDFLARE_CAPS},
            "scripts": scripts,
        })
    caps = []
    for key, limit in CLOUDFLARE_CAPS:
        best = max(dates, key=lambda d: (values_by_date[d][key], d))
        top = values_by_date[best][key]
        today_value = values_by_date[today.isoformat()][key]
        caps.append({
            "cap": key, "limit": limit,
            "today": {"used": round(today_value, 3), "percent": _percent(today_value, limit)},
            "highest": {"date": best if top > 0 else None, "used": round(top, 3), "percent": _percent(top, limit)},
        })
    scripts = [
        {"name": name, "workerRequests": acc["workerRequests"], "durableObjectGbSeconds": round(_gb(acc["us"]), 3)}
        for name, acc in sorted(window_scripts.items(), key=lambda kv: (-kv[1]["workerRequests"], kv[0]))
    ]
    return {"window": {"from": dates[0], "to": dates[-1]}, "memoryLimitMb": DO_MEMORY_LIMIT_MB, "caps": caps, "days": out_days, "scripts": scripts}


def cloudflare_graphql(token, query, account_id, timeout):
    """POST one query to the fixed Cloudflare GraphQL endpoint; return the account's data dict."""
    body = json.dumps({"query": query, "variables": {"a": account_id}}).encode()
    headers = {
        "Accept": "application/json", "Content-Type": "application/json", "User-Agent": "minuspod-admin-dashboard",
        "Authorization": f"Bearer {token}",
    }
    req = urllib.request.Request(CLOUDFLARE_GRAPHQL_URL, data=body, headers=headers, method="POST")
    status, data, _ = _fetch(req, timeout)
    auth = DashboardError(
        502, "cloudflare_auth", "Cloudflare refused the token. Check that it is valid and has the Account Analytics: Read permission."
    )
    if status in (401, 403):
        raise auth
    if status == 429:
        raise DashboardError(502, "cloudflare_rate_limited", "Cloudflare is limiting requests. Try again in a minute.")
    if not 200 <= status < 300:
        raise DashboardError(502, "cloudflare_error", f"Cloudflare returned HTTP {status}.")
    try:
        payload = json.loads(data)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        raise DashboardError(502, "bad_upstream_response", "Cloudflare did not return JSON.")
    errors = payload.get("errors")
    if errors:
        text = " ".join(str(e.get("message", "")) if isinstance(e, dict) else str(e) for e in errors).lower()
        if any(hint in text for hint in CLOUDFLARE_AUTH_HINTS):
            raise auth
        raise DashboardError(502, "cloudflare_error", "Cloudflare could not run the usage query.")
    try:
        accounts = payload["data"]["viewer"]["accounts"]
    except (KeyError, TypeError):
        accounts = None
    if not isinstance(accounts, list) or not accounts or not isinstance(accounts[0], dict):
        raise DashboardError(
            502, "cloudflare_account", "Cloudflare returned no data for this account. Check the account ID and that the token can read it."
        )
    return accounts[0]


class CloudflareUsage:
    """Normalized usage answers cached in memory per account."""

    def __init__(self, clock):
        self.clock = clock
        self.lock = threading.Lock()
        self.cache = {}

    def clear(self):
        with self.lock:
            self.cache.clear()

    def get(self, account_id, token, timeout, refresh=False):
        now = self.clock()
        with self.lock:
            hit = self.cache.get(account_id)
        if hit and not refresh and now - hit[0] < CLOUDFLARE_CACHE_SECONDS:
            return hit[1]
        moment = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
        today = moment.date()
        query = cloudflare_usage_query(cloudflare_window(today))
        result = normalize_usage(cloudflare_graphql(token, query, account_id, timeout), today)
        result["fetchedAt"] = moment.strftime("%Y-%m-%dT%H:%M:%SZ")
        with self.lock:
            self.cache[account_id] = (now, result)
        return result


def cloudflare_probe(account_id, token, timeout):
    out = {"ok": False, "status": None, "error": None}
    if not account_id or not token:
        out["error"] = "no_account_id" if not account_id else "no_token"
        return out
    try:
        cloudflare_graphql(token, CLOUDFLARE_PING_QUERY, account_id, timeout)
    except DashboardError as exc:
        out["error"] = exc.code
        return out
    out.update(ok=True, status=200)
    return out


def build_allowed_hosts(port, extra):
    names = ("localhost", "127.0.0.1", "[::1]")
    hosts = {f"{n}:{port}" for n in names} | set(extra)
    if port in (80, 443):
        hosts |= set(names)
    return frozenset(hosts)


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, address, config, clock=time.time):
        self.config = config
        self.settings = SettingsStore(config)
        self.sessions = Sessions(clock)
        self.cloudflare = CloudflareUsage(clock)
        self.salt = os.urandom(16)
        self.password_digest = self._derive(config.password) if config.password else None
        self.derivations = threading.BoundedSemaphore(MAX_LOGIN_DERIVATIONS)
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.client_slots = ClientSlots(MAX_CONNECTIONS_PER_ADDR)
        super().__init__(address, Handler)
        self.allowed_hosts = build_allowed_hosts(self.server_address[1], config.allowed_hosts)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self._refuse(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], (ConnectionError, TimeoutError)):
            super().handle_error(request, client_address)

    def _refuse(self, request):
        body = json.dumps({"error": "busy", "message": BUSY_MESSAGE}).encode()
        head = (
            "HTTP/1.0 503 Service Unavailable\r\nRetry-After: 1\r\nX-Dashboard-Error: 1\r\n"
            f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        )
        try:
            request.settimeout(1)
            request.sendall(head.encode() + body)
        except OSError:
            pass
        self.shutdown_request(request)

    def _derive(self, password):
        return hashlib.scrypt(password.encode("utf-8"), salt=self.salt, **SCRYPT_PARAMS)

    def password_matches(self, candidate):
        try:
            digest = self._derive(candidate)
        except UnicodeEncodeError:
            return False
        return hmac.compare_digest(digest, self.password_digest)


class Handler(BaseHTTPRequestHandler):
    server_version = "AdminDashboard"
    sys_version = ""
    path = ""
    command = None

    def log_message(self, *args):
        pass

    def setup(self):
        self.timeout = self.server.config.request_timeout
        self.claimed = None
        super().setup()
        self.deadline = threading.Timer(self.server.config.request_deadline, self._expire)
        self.deadline.daemon = True
        self.deadline.start()

    def _expire(self):
        """Close the socket when the request was not fully received in time; the blocked read then ends."""
        try:
            self.request.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _received(self):
        self.deadline.cancel()

    def finish(self):
        self._received()
        if self.claimed is not None:
            self.server.client_slots.release(self.claimed)
        super().finish()

    def parse_request(self):
        if not super().parse_request():
            return False
        addr = self._client_addr()
        if not self.server.client_slots.acquire(addr):
            self._status, self._template = 0, "{unmatched}"
            self.close_connection = True
            self._send_json(503, {"error": "busy", "message": BUSY_MESSAGE}, dash=True, extra={"Retry-After": "1"})
            return False
        self.claimed = addr
        return True

    def send_error(self, code, message=None, explain=None):
        self._status = code
        self._send_json(code, {"error": "http_error", "message": "The request could not be processed."}, dash=True)

    def _send(self, status, body, ctype, extra=None):
        self._status = status
        self.send_response(status)
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        if self.path.startswith("/api/"):
            self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, status, payload, dash=False, extra=None):
        headers = dict(extra or {})
        if dash:
            headers["X-Dashboard-Error"] = "1"
        self._send(status, json.dumps(payload).encode(), "application/json", headers)

    def _empty(self, status, extra=None):
        self._send(status, b"", "application/json", extra)

    def _client_addr(self):
        if self.server.config.trust_proxy:
            forwarded = self.headers.get("X-Forwarded-For", "")
            if forwarded.strip():
                return forwarded.split(",")[-1].strip()[:64]
        return self.client_address[0]

    def _cookie_token(self):
        try:
            jar = http.cookies.SimpleCookie(self.headers.get("Cookie", ""))
        except http.cookies.CookieError:
            return None
        morsel = jar.get(COOKIE_NAME)
        return morsel.value if morsel else None

    def _cookie_secure(self):
        config = self.server.config
        if config.cookie_secure != "auto":
            return config.cookie_secure == "always"
        return config.trust_proxy and self.headers.get("X-Forwarded-Proto", "").lower() == "https"

    def _cookie_header(self, value, max_age):
        parts = [f"{COOKIE_NAME}={value}", "HttpOnly", "SameSite=Strict", "Path=/", f"Max-Age={max_age}"]
        if self._cookie_secure():
            parts.append("Secure")
        return "; ".join(parts)

    def _read_body(self, limit):
        if self.headers.get("Transfer-Encoding"):
            raise DashboardError(400, "bad_request", "Chunked request bodies are not supported.")
        length = self.headers.get("Content-Length")
        if not length:
            return b""
        if not length.isdigit():
            raise DashboardError(400, "bad_request", "The Content-Length header is invalid.")
        if int(length) > limit:
            raise DashboardError(413, "body_too_large", f"The request body is larger than {limit} bytes.")
        raw = self.rfile.read(int(length))
        if len(raw) < int(length):
            raise ConnectionError("client closed before the body arrived")
        self._received()
        return raw

    def _read_json(self, limit):
        raw = self._read_body(limit)
        if not raw.strip():
            return None, raw
        try:
            return json.loads(raw), raw
        except ValueError:
            raise DashboardError(400, "invalid_json", "The request body is not valid JSON.") from None

    def _check_csrf(self):
        if self.headers.get("X-Dashboard-CSRF") != "1":
            raise DashboardError(403, "csrf", "The CSRF header is missing.")
        origin, host = self.headers.get("Origin"), self.headers.get("Host")
        try:
            same = bool(origin and host) and urllib.parse.urlsplit(origin).netloc.lower() == host.lower()
        except ValueError:
            same = False
        if not same:
            raise DashboardError(403, "csrf", "The request origin is missing or does not match this server.")

    def _authenticated(self):
        return not self.server.config.auth_required or self.server.sessions.valid(self._cookie_token())

    def _handle(self):
        started = time.monotonic()
        self._status = 0
        self._template = "{unmatched}"
        if not self.headers.get("Content-Length"):
            self._received()
        try:
            self._dispatch()
        except DashboardError as exc:
            self._send_json(exc.status, {"error": exc.code, "message": exc.message}, dash=True, extra=exc.headers)
        except (TimeoutError, ConnectionError):
            self.close_connection = True
            log.info("client connection timed out or dropped")
        except Exception:
            log.exception("unhandled error")
            self._send_json(500, {"error": "internal_error", "message": "The dashboard hit an internal error."}, dash=True)
        finally:
            method = self.command if self.command in ("GET", "POST", "PUT", "DELETE", "HEAD") else "OTHER"
            log.info("%s %s %d %dms", method, self._template, self._status, (time.monotonic() - started) * 1000)

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = _handle

    def do_OPTIONS(self):
        self._status = 0
        self._template = "{unmatched}"
        self._send_json(405, {"error": "method_not_allowed", "message": "That method is not supported."}, dash=True)

    def _dispatch(self):
        if (self.headers.get("Host") or "").lower() not in self.server.allowed_hosts:
            raise DashboardError(
                421, "host_not_allowed", "This host name is not allowed. Add it to DASHBOARD_ALLOWED_HOSTS."
            )
        full = self.path
        path, _, query = full.partition("?")
        if not path.startswith("/api/") and path != "/api":
            self._template = "/static"
            if path == "/healthz":
                self._template = "/healthz"
                return self._send_json(200, {"status": "ok", "version": VERSION})
            if self.command not in ("GET", "HEAD"):
                raise DashboardError(405, "method_not_allowed", "That method is not supported here.")
            return self._serve_static(path)
        if self.command != "GET" and self.command != "HEAD":
            self._template = "/api/{unmatched}"
            self._check_csrf()
        if path == "/api/session" and self.command == "GET":
            self._template = "/api/session"
            return self._send_json(200, {"authenticated": self._authenticated()})
        if path == "/api/login" and self.command == "POST":
            self._template = "/api/login"
            return self._login()
        if path == "/api/logout" and self.command == "POST":
            self._template = "/api/logout"
            self.server.sessions.drop(self._cookie_token())
            return self._empty(204, {"Set-Cookie": self._cookie_header("", 0)})
        if not self._authenticated():
            self._template = "/api/{unmatched}"
            raise DashboardError(401, "unauthenticated", "Sign in to continue.")
        match = SETTINGS_PATH.fullmatch(path)
        if match and match.group(1) == "cloudflare":
            return self._cloudflare_settings(bool(match.group(2)))
        if match and match.group(1) in SERVICES:
            service, is_test = match.group(1), bool(match.group(2))
            self._template = "/api/settings/{service}" + ("/test" if is_test else "")
            if is_test and self.command == "POST":
                return self._send_json(200, self._test(service))
            if not is_test and self.command == "PUT":
                body, _ = self._read_json(MAX_REQUEST_BODY)
                cleared = self.server.settings.update(service, body)
                return self._send_json(200, {**self.server.settings.view(service), "tokenCleared": cleared})
            raise DashboardError(405, "method_not_allowed", "That method is not supported here.")
        if path == "/api/settings" and self.command == "GET":
            self._template = "/api/settings"
            return self._send_json(
                200,
                {"services": {s: self.server.settings.view(s) for s in SERVICES}, "cloudflare": self.server.settings.cloudflare_view()},
            )
        if path == "/api/cloudflare/usage" and self.command == "GET":
            self._template = "/api/cloudflare/usage"
            return self._cloudflare_usage(query)
        match = PROXY_PATH.fullmatch(path)
        if match and match.group(1) in SERVICES:
            return self._proxy(match.group(1), match.group(2), query)
        self._template = "/api/{unmatched}"
        raise DashboardError(404, "not_found", "No such API route.")

    def _login(self):
        if not self.server.config.auth_required:
            return self._empty(204)
        addr = self._client_addr()
        body, _ = self._read_json(MAX_LOGIN_BODY)
        password = body.get("password") if isinstance(body, dict) else None
        sessions = self.server.sessions
        wait = sessions.begin_login(addr)
        if wait:
            raise self._too_many(wait)
        outcome = None
        try:
            if not self.server.derivations.acquire(blocking=False):
                raise self._too_many(1)
            try:
                ok = isinstance(password, str) and self.server.password_matches(password)
            finally:
                self.server.derivations.release()
            outcome = ok
        finally:
            sessions.finish_login(addr, outcome)
        if not ok:
            raise DashboardError(401, "invalid_password", "The password is not correct.")
        token = sessions.create()
        self._empty(204, {"Set-Cookie": self._cookie_header(token, SESSION_IDLE_SECONDS)})

    @staticmethod
    def _too_many(wait):
        return DashboardError(
            429, "too_many_attempts", "Too many sign-in attempts. Try again later.", {"Retry-After": str(wait)}
        )

    def _cloudflare_settings(self, is_test):
        self._template = "/api/settings/{service}" + ("/test" if is_test else "")
        settings = self.server.settings
        if is_test and self.command == "POST":
            account_id, token = settings.cloudflare_effective()
            return self._send_json(200, cloudflare_probe(account_id, token, self.server.config.upstream_timeout))
        if not is_test and self.command == "PUT":
            body, _ = self._read_json(MAX_REQUEST_BODY)
            settings.cloudflare_update(body)
            self.server.cloudflare.clear()
            return self._send_json(200, settings.cloudflare_view())
        raise DashboardError(405, "method_not_allowed", "That method is not supported here.")

    def _cloudflare_usage(self, raw_query):
        pairs = urllib.parse.parse_qsl(clean_query(raw_query, ("refresh",)))
        if pairs not in ([], [("refresh", "1")]):
            raise DashboardError(403, "not_allowed", "That query parameter is not allowed.")
        account_id, token = self.server.settings.cloudflare_effective()
        if not account_id or not token:
            raise DashboardError(409, "not_configured", "Cloudflare is not configured.")
        result = self.server.cloudflare.get(account_id, token, self.server.config.upstream_timeout, bool(pairs))
        self._send_json(200, result)

    def _test(self, service):
        url, token = self.server.settings.effective(service)
        timeout = self.server.config.upstream_timeout
        if not url:
            return {
                "public": {"ok": False, "status": None, "version": None, "error": "not_configured"},
                "admin": {"ok": False, "status": None, "error": "not_configured"},
            }
        public_path, admin_path, admin_query = PROBES[service]
        return {
            "public": _probe(url, None, public_path, "", timeout, want_version=True),
            "admin": _probe(url, token, admin_path, admin_query, timeout, with_token=True),
        }

    def _proxy(self, service, upstream_path, raw_query):
        self._template = f"/api/proxy/{service}/{{unmatched}}"
        route, allowed = match_route(service, self.command, upstream_path)
        if route is None or not allowed:
            raise DashboardError(403, "not_allowed", "That upstream route is not allowed.")
        methods, template, query_keys = route
        self._template = f"/api/proxy/{service}{template}"
        query = clean_query(raw_query, query_keys)
        url, token = self.server.settings.effective(service)
        if not url:
            raise DashboardError(409, "not_configured", f"The {service} URL is not configured.")
        if upstream_path.startswith("/admin") and not token:
            raise DashboardError(409, "not_configured", f"The {service} admin token is not configured.")
        body = b""
        if self.command != "GET":
            _, body = self._read_json(MAX_REQUEST_BODY)
        status, data, retry = upstream_call(
            url, token, self.command, upstream_path, query, body, self.server.config.upstream_timeout
        )
        extra = {"Retry-After": retry} if retry else None
        self._send(status, data, "application/json", extra)

    def _serve_static(self, path):
        root = self.server.config.static_dir.resolve()
        rel = urllib.parse.unquote(path)
        if rel == "/":
            rel = "/index.html"
        parts = rel.split("/")[1:]
        if "\0" in rel or "\\" in rel or any(p in ("", ".", "..") or p.startswith(".") for p in parts):
            raise DashboardError(404, "not_found", "Not found.")
        target = (root.joinpath(*parts)).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            raise DashboardError(404, "not_found", "Not found.")
        ctype = CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
        self._send(200, target.read_bytes(), ctype, {"Cache-Control": "no-cache"})


def insecure_cookie_warning(config, host):
    """Return a warning when a network-reachable dashboard would send its session cookie without Secure."""
    if host in LOOPBACK_HOSTS or not config.auth_required:
        return None
    if config.cookie_secure == "always" or (config.cookie_secure == "auto" and config.trust_proxy):
        return None
    return (
        "the session cookie is sent without Secure; "
        "set DASHBOARD_TRUST_PROXY=1 behind a TLS proxy or DASHBOARD_COOKIE_SECURE=always"
    )


def main():
    logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(asctime)s %(message)s")
    host = os.environ.get("DASHBOARD_HOST", "0.0.0.0")
    try:
        port = int(os.environ.get("DASHBOARD_PORT", "8090"))
        config = Config.from_env(os.environ, host)
    except (ValueError, ConfigError) as exc:
        print(f"Admin dashboard cannot start: {exc}", file=sys.stderr)
        return 2
    server = DashboardServer((host, port), config)
    warning = insecure_cookie_warning(config, host)
    if warning:
        log.warning(warning)
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    log.info("listening on %s:%d (auth %s)", host, server.server_address[1], "on" if config.auth_required else "off")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
