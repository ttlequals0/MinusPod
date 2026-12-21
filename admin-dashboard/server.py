"""MinusPod Admin Dashboard: serves the static UI and forwards allowlisted admin calls.

Standard library only. Upstream admin tokens stay server-side and never reach the browser.
"""

import hashlib
import hmac
import http.client
import http.cookies
import json
import logging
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

COOKIE_NAME = "mp_admin_session"
SESSION_IDLE_SECONDS = 12 * 3600
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_SECONDS = 300
MAX_REQUEST_BODY = 16 * 1024
MAX_LOGIN_BODY = 4 * 1024
MAX_UPSTREAM_BODY = 4 * 1024 * 1024
UPSTREAM_TIMEOUT = 15.0
MIN_PASSWORD_LENGTH = 12
MAX_TRACKED = 10000
SERVICES = ("culvert", "adsieve")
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
TOKEN_OK = re.compile(r"[\x21-\x7e]{32,512}")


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
    if parts.scheme == "https":
        pass
    elif parts.scheme == "http" and (host in LOOPBACK_HOSTS or allow_http):
        pass
    else:
        raise ValueError("The URL must use https (http is allowed only for localhost).")
    path = parts.path.rstrip("/")
    if path and (not re.fullmatch(r"(/[A-Za-z0-9._~-]+)+", path) or ".." in path.split("/")):
        raise ValueError("The URL path contains unsupported characters.")
    return f"{parts.scheme}://{parts.netloc.lower()}{path}"


def validate_token(value):
    if not isinstance(value, str) or not TOKEN_OK.fullmatch(value):
        raise ValueError("The token must be 32 to 512 printable ASCII characters with no spaces.")
    return value


@dataclass
class Config:
    password: str | None
    auth_required: bool = True
    data_dir: Path = Path("/data")
    static_dir: Path = Path(__file__).resolve().parent / "static"
    trust_proxy: bool = False
    allow_http_upstream: bool = False
    upstream_timeout: float = UPSTREAM_TIMEOUT
    env_settings: dict = field(default_factory=dict)  # {service: {"url": str, "token": str}}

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
            env_settings[svc] = entry
        return cls(
            password=password,
            auth_required=auth_required,
            data_dir=Path(env.get("DASHBOARD_DATA_DIR") or "/data"),
            trust_proxy=env.get("DASHBOARD_TRUST_PROXY") == "1",
            allow_http_upstream=allow_http,
            env_settings=env_settings,
        )


class SettingsStore:
    """Service URL and token settings: env vars override the 0600 JSON file."""

    def __init__(self, config):
        self.config = config
        self.path = config.data_dir / "config.json"
        self.lock = threading.Lock()
        self.data = self._load()

    def _load(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            log.warning("settings file unreadable; starting with empty settings")
            return {}
        return raw if isinstance(raw, dict) else {}

    def _file_value(self, service, key):
        entry = self.data.get(service)
        value = entry.get(key) if isinstance(entry, dict) else None
        return value if isinstance(value, str) and value else None

    def effective(self, service):
        env = self.config.env_settings.get(service, {})
        with self.lock:
            return (env.get("url") or self._file_value(service, "url"), env.get("token") or self._file_value(service, "token"))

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
        if not isinstance(body, dict) or not body or set(body) - {"url", "token"}:
            raise DashboardError(422, "invalid_body", "Send a JSON object with url and/or token.")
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
            for key, value in changes.items():
                if value is None:
                    entry.pop(key, None)
                else:
                    entry[key] = value
            new_data = {**self.data, service: entry}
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
        self.failures = {}

    def create(self):
        now = self.clock()
        token = secrets.token_urlsafe(32)
        with self.lock:
            if len(self.sessions) >= MAX_TRACKED:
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

    def retry_after(self, addr):
        """Seconds until the address may try again, or 0."""
        now = self.clock()
        with self.lock:
            recent = [t for t in self.failures.get(addr, []) if now - t < LOGIN_WINDOW_SECONDS]
            if len(recent) >= LOGIN_MAX_FAILURES:
                return max(1, int(LOGIN_WINDOW_SECONDS - (now - recent[0])) + 1)
            return 0

    def record_failure(self, addr):
        now = self.clock()
        with self.lock:
            if len(self.failures) >= MAX_TRACKED:
                self.failures = {
                    a: ts for a, ts in self.failures.items() if any(now - t < LOGIN_WINDOW_SECONDS for t in ts)
                }
            kept = [t for t in self.failures.get(addr, []) if now - t < LOGIN_WINDOW_SECONDS]
            self.failures[addr] = [*kept, now]

    def clear_failures(self, addr):
        with self.lock:
            self.failures.pop(addr, None)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _opener():
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}), _NoRedirect, urllib.request.HTTPSHandler(context=ssl.create_default_context())
    )


def _read_capped(resp, deadline):
    chunks, total = [], 0
    while True:
        if time.monotonic() > deadline:
            raise DashboardError(504, "upstream_timeout", "The upstream server took too long to answer.")
        chunk = resp.read(65536)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > MAX_UPSTREAM_BODY:
            raise DashboardError(502, "response_too_large", "The upstream response was larger than 4 MiB.")
        chunks.append(chunk)


def upstream_call(base_url, token, method, path, query, body, timeout=UPSTREAM_TIMEOUT):
    """Send one request upstream; return (status, body bytes, retry_after or None)."""
    url = base_url + path + (f"?{query}" if query else "")
    headers = {"Accept": "application/json", "User-Agent": "minuspod-admin-dashboard"}
    if body:
        headers["Content-Type"] = "application/json"
    if token and path.startswith("/admin"):
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, data=body or None, headers=headers, method=method)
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
        raise DashboardError(504, "upstream_timeout", "The upstream server took too long to answer.") from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise DashboardError(504, "upstream_timeout", "The upstream server took too long to answer.") from None
        raise DashboardError(502, "upstream_unreachable", "The upstream server could not be reached.") from None
    except (OSError, http.client.HTTPException):
        raise DashboardError(502, "upstream_unreachable", "The upstream server could not be reached.") from None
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
        if isinstance(version, str) and re.fullmatch(r"[\x20-\x7e]{1,64}", version):
            out["version"] = version
    return out


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, config, clock=time.time):
        self.config = config
        self.settings = SettingsStore(config)
        self.sessions = Sessions(clock)
        self.password_digest = hashlib.sha256(config.password.encode()).digest() if config.password else None
        super().__init__(address, Handler)


class Handler(BaseHTTPRequestHandler):
    server_version = "AdminDashboard"
    sys_version = ""
    timeout = 30
    path = ""
    command = None

    def log_message(self, *args):
        pass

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

    def _is_tls(self):
        return self.server.config.trust_proxy and self.headers.get("X-Forwarded-Proto", "").lower() == "https"

    def _cookie_header(self, value, max_age):
        parts = [f"{COOKIE_NAME}={value}", "HttpOnly", "SameSite=Strict", "Path=/", f"Max-Age={max_age}"]
        if self._is_tls():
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
        return self.rfile.read(int(length))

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
        origin = self.headers.get("Origin")
        if origin is not None:
            host = self.headers.get("Host", "")
            if not host or urllib.parse.urlsplit(origin).netloc.lower() != host.lower():
                raise DashboardError(403, "csrf", "The request origin does not match this server.")

    def _authenticated(self):
        return not self.server.config.auth_required or self.server.sessions.valid(self._cookie_token())

    def _handle(self):
        started = time.monotonic()
        self._status = 0
        self._template = "{unmatched}"
        try:
            self._dispatch()
        except DashboardError as exc:
            self._send_json(exc.status, {"error": exc.code, "message": exc.message}, dash=True, extra=exc.headers)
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
        full = self.path
        path, _, query = full.partition("?")
        if not path.startswith("/api/") and path != "/api":
            self._template = "/static"
            if path == "/healthz":
                self._template = "/healthz"
                return self._send_json(200, {"status": "ok"})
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
        match = re.fullmatch(r"/api/settings/([a-z]+)(/test)?", path)
        if match and match.group(1) in SERVICES:
            service, is_test = match.group(1), bool(match.group(2))
            self._template = "/api/settings/{service}" + ("/test" if is_test else "")
            if is_test and self.command == "POST":
                return self._send_json(200, self._test(service))
            if not is_test and self.command == "PUT":
                body, _ = self._read_json(MAX_REQUEST_BODY)
                self.server.settings.update(service, body)
                return self._send_json(200, self.server.settings.view(service))
            raise DashboardError(405, "method_not_allowed", "That method is not supported here.")
        if path == "/api/settings" and self.command == "GET":
            self._template = "/api/settings"
            return self._send_json(200, {"services": {s: self.server.settings.view(s) for s in SERVICES}})
        match = re.fullmatch(r"/api/proxy/([a-z]+)(/.*)", path)
        if match and match.group(1) in SERVICES:
            return self._proxy(match.group(1), match.group(2), query)
        self._template = "/api/{unmatched}"
        raise DashboardError(404, "not_found", "No such API route.")

    def _login(self):
        cfg = self.server.config
        if not cfg.auth_required:
            return self._empty(204)
        addr = self._client_addr()
        wait = self.server.sessions.retry_after(addr)
        if wait:
            raise DashboardError(
                429, "too_many_attempts", "Too many failed sign-in attempts. Try again later.", {"Retry-After": str(wait)}
            )
        body, _ = self._read_json(MAX_LOGIN_BODY)
        password = body.get("password") if isinstance(body, dict) else None
        ok = isinstance(password, str) and hmac.compare_digest(
            hashlib.sha256(password.encode()).digest(), self.server.password_digest
        )
        if not ok:
            self.server.sessions.record_failure(addr)
            raise DashboardError(401, "invalid_password", "The password is not correct.")
        self.server.sessions.clear_failures(addr)
        token = self.server.sessions.create()
        self._empty(204, {"Set-Cookie": self._cookie_header(token, SESSION_IDLE_SECONDS)})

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
