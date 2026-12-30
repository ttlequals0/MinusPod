"""Development mock of the dashboard server. Placeholder data only.

Run: python3 admin-dashboard/scripts/dev_mock.py [--port 8099]
Modes (env MOCK_MODE or GET /__mode?m=...): normal, empty, error, unconfigured, legacy (Culvert health omits instancesTotal).
Set MOCK_AUTH=1 to require the password "demo".
Host check, CSRF, settings validation and the route allowlist come from server.py so the mock cannot drift.
"""
import argparse
import datetime
import hashlib
import json
import mimetypes
import os
import re
import sys
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import server  # noqa: E402

STATIC = ROOT / "static"
ALLOWED_HOSTS = frozenset()
STATE = {"mode": os.environ.get("MOCK_MODE", "normal"), "auth": os.environ.get("MOCK_AUTH") == "1", "kill": False}
SESSIONS = set()
SETTINGS = {
    "culvert": {"url": "https://relay.example.com", "tokenSet": True, "urlFromEnv": False, "tokenFromEnv": False},
    "adsieve": {"url": "https://adsieve.example.com", "tokenSet": True, "urlFromEnv": True, "tokenFromEnv": True},
}
CLOUDFLARE = {"accountIdSet": True, "tokenSet": True, "accountIdFromEnv": False, "tokenFromEnv": False}
MOCK_NAMESPACES = {"example-worker": "0123456789abcdef0123456789abcdef", "example-relay": "fedcba9876543210fedcba9876543210"}


def digest(label):
    return hashlib.sha256(label.encode()).hexdigest()


def uuid_for(i):
    h = digest(f"pattern-{i}")
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


SPONSORS = ["Acme", "Example Co", "Widgets Inc", "Sample Brand", None]
LONG_SPONSORS = {
    3: "Example Mattress and Bedding Company of North America",
    8: "Sample Brand Premium Subscription Meal Kit Delivery Service",
    13: "Placeholder Financial Planning and Wealth Management Group",
}
LONG_TEXT = (
    " Placeholder words repeat here to make a long read: the offer runs until the end of the month, applies to new customers only,"
    " and cannot be combined with any other promotion, so visit example.com/long-offer and enter the code at checkout."
)
CATEGORIES = ["sponsor", "cross_promo", "self_promo", "intro", "outro"]
STATUSES = ["active", "active", "active", "hidden", "removed", "archived"]
PATTERNS = []
for i in range(60):
    sponsor = LONG_SPONSORS.get(i, SPONSORS[i % len(SPONSORS)])
    PATTERNS.append({
        "ad_platform_id": "megaphone_example" if i % 7 == 0 else None,
        "avg_duration": 28.5 + i % 9,
        "canonical_hash": digest(f"text-{i}"),
        "category": CATEGORIES[i % len(CATEGORIES)],
        "community_id": uuid_for(i),
        "counted_strikes": i % 3,
        "created_at": f"2026-11-{1 + i % 28:02d}T10:{i % 60:02d}:00Z",
        "downvotes": i % 4,
        "intro_variants": ["This episode is sponsored by Acme."] if i % 5 == 0 else [],
        "last_confirmed_at": f"2026-12-{1 + i % 19:02d}T08:00:00Z",
        "locked": i % 6 == 0,
        "network_id": "example_network" if i % 4 == 0 else None,
        "outro_variants": [],
        "removal_reason": "abuse" if STATUSES[i % 6] == "removed" else None,
        "show_hash": digest(f"show-{i % 5}"),
        "source_language": "en",
        "sponsor": sponsor,
        "sponsor_aliases": ["Acme Corp"] if sponsor == "Acme" else [],
        "sponsor_match": ["exact", "alias", "fuzzy", "unknown"][i % 4],
        "status": STATUSES[i % 6],
        "submitter": digest(f"submitter-{i % 8}"),
        "text_template": f"This part of the show is brought to you by {sponsor or 'a sponsor'}. Visit example.com/offer {i} and use the code SHOW for ten percent off your first order, then get back to the conversation." + (LONG_TEXT * 2 if i in LONG_SPONSORS else ""),
        "tier": ["all", "network", "ad_platform", "show"][i % 4],
        "upvotes": 3 + i % 11,
        "variant_of": None,
    })
SUBMITTERS = [{
    "first_seen": f"2026-0{1 + i % 9}-1{i % 9}T12:00:00Z", "public_id": digest(f"submitter-{i}"),
    "role": "seed" if i == 0 else None, "shadowbanned": i == 3, "shadowbanned_at": "2026-12-02T09:00:00Z" if i == 3 else None,
    "submissions": {"active": 12 - i, "archived": i % 2, "hidden": 1 if i == 3 else 0, "removed": i % 3}, "votes_cast": 40 + i * 7,
} for i in range(8)]
BANS = [{"kind": "token" if i % 2 == 0 else "ip", "hash": digest(f"ban-{i}"), "reason": "takedown, issue 12" if i % 2 == 0 else "abuse", "bannedDay": f"2026-12-{10 + i:02d}"} for i in range(5)]
INSTANCES = [{"tokenHash": digest(f"instance-{i}"), "requests": 4200 - i * 180, "bytes": (3900 - i * 170) * 1024 * 1024, "activeSeconds": 40000 - i * 1500, "peakStreams": 4 - i % 3} for i in range(20)]
SCOPES = {
    "ad_scopes_version": 7,
    "networks": [
        {"added_in": 1, "id": "example_network", "name": "Example Network", "retired": False, "signatures": ["examplenetwork.com", "ads.example.net"]},
        {"added_in": 3, "id": "old_network", "name": "Old Network", "retired": True, "signatures": ["old.example.org"]},
    ],
    "ad_platforms": [{"added_in": 2, "id": "megaphone_example", "name": "Megaphone Example", "retired": False, "signatures": ["traffic.example.com/megaphone"]}],
    "candidates": [{"active_show_count": 14, "id": "candidate_network", "kind": "network", "name": "Candidate Network", "signatures": ["candidate.example.com"]}],
}


def metrics():
    caps = [("worker_requests", 42100, 100000, 42.1), ("durable_object_requests", 71300, 100000, 71.3), ("durable_object_duration", 11200, 13000, 86.2), ("d1_writes", 93500, 100000, 93.5)]
    return {"day": "2026-12-20", "requests": 42100, "bytes": 53 * 1024**3 + 400 * 1024**2, "activeSeconds": 640000, "estimated": True, "lagSeconds": 300,
            "caps": [{"cap": c, "used": u, "limit": limit, "percent": p} for c, u, limit, p in caps], "instances": INSTANCES}


def cloudflare_usage():
    """Build a plausible account answer for the last 7 UTC days and run it through the real normalizer."""
    today = datetime.datetime.now(datetime.timezone.utc).date()
    dates = server.cloudflare_window(today)
    p, i, w, d = [], [], [], []
    for n, date in enumerate(dates):
        # Day 3 passes 60 percent of the duration cap; day 5 has CPU-limit errors.
        active_s = [3200, 4100, 5200, 9000, 4800, 5100, 3900][n] * 8 + n * 111
        for script, ns in MOCK_NAMESPACES.items():
            share = 0.8 if script == "example-worker" else 0.2
            row = {"dimensions": {"date": date, "namespaceId": ns},
                   "sum": {"activeTime": int(active_s * share * 1e6), "cpuTime": 80_000_000, "exceededCpuErrors": 3 if n == 5 and share == 0.8 else 0, "exceededMemoryErrors": 0},
                   "max": {"memoryUsageBytes": (70 + n * 4) * 1024 * 1024}}
            p.append(row)
            for kind, count in (("http", 3000 + n * 400), ("alarm", 40 + n), ("hibernation", 900 + n * 70)):
                i.append({"dimensions": {"date": date, "namespaceId": ns, "scriptName": script, "type": kind, "status": "success"}, "sum": {"requests": int(count * share), "errors": 0}})
            w.append({"dimensions": {"date": date, "scriptName": script, "status": "success"}, "sum": {"requests": int((9000 + n * 1500) * share), "errors": 0}})
        w.append({"dimensions": {"date": date, "scriptName": "example-worker", "status": "scriptThrewException"}, "sum": {"requests": 2 if n == 5 else 0, "errors": 0}})
        d.append({"dimensions": {"date": date}, "sum": {"rowsRead": 1_200_000 + n * 250_000, "rowsWritten": 20_000 + n * 3_000}})
    result = server.normalize_usage({"p": p, "i": i, "w": w, "d": d}, today)
    now = datetime.datetime.now(datetime.timezone.utc)
    return {**result, "today": today.isoformat(), "fetchedAt": now.strftime("%Y-%m-%dT%H:%M:%SZ")}


def respond_culvert(method, path, body):
    if path == "/v1/health":
        return {"status": "ok", "environment": "production", "version": "0.4.0", "protocol": 1}
    if path == "/v1/contract":
        return {"contract": "0.3.0", "protocol": 1, "version": "0.4.0", "limits": {"maxStreams": 4}, "idleExpiryDays": 30}
    if path == "/admin/v1/health":
        data = {"status": "ok", "version": "0.4.0", "environment": "production", "day": "2026-12-20", "instancesTotal": 412, "instancesSeenToday": 188, "instancesWithTrafficToday": 143,
                "listenerRequestsToday": 42800, "errorsToday": {"offline": 310, "limited": 92, "origin_error": 41, "timeout": 12}, "errorPercentToday": {"offline": 0.72, "limited": 0.21, "origin_error": 0.1, "timeout": 0.03}}
        if STATE["mode"] == "legacy":
            del data["instancesTotal"]
        return data
    if path == "/admin/v1/metrics":
        return metrics()
    if path == "/admin/v1/limits":
        return {"dailyBytes": 5 * 1024**3, "dailyRequests": 5000, "killSwitch": STATE["kill"], "killSwitchRuntime": STATE["kill"], "killSwitchVar": False, "maxStreams": 4, "provisional": True, "registrationsPerIpPerDay": 5}
    if path == "/admin/v1/limits/kill-switch" and method == "PUT":
        STATE["kill"] = bool(body.get("enabled"))
        return {"killSwitch": STATE["kill"], "killSwitchRuntime": STATE["kill"], "killSwitchVar": False}
    if path == "/admin/v1/bans" and method == "GET":
        return {"bans": BANS}
    if path.startswith("/admin/v1/bans"):
        return {"banned": method != "DELETE", "hash": digest("banned"), "kind": "token", "notified": 1}
    m = re.fullmatch(r"/admin/v1/instances/([0-9a-f]{64})", path)
    if m:
        return {"tokenHash": m.group(1), "registeredDay": "2026-10-04", "lastConnectedDay": "2026-12-20", "expired": False, "banned": False,
                "overrides": {"streams": None, "dailyRequests": 8000, "dailyBytes": None}, "effective": {"maxStreams": 4, "dailyRequests": 8000, "dailyBytes": 5 * 1024**3},
                "usageToday": {"requests": 812, "bytes": 912 * 1024**2, "active_seconds": 18000, "peak_streams": 3}}
    if re.fullmatch(r"/admin/v1/instances/[0-9a-f]{64}/limits", path):
        return {"notified": True, "tokenHash": path.split("/")[4]}
    return None


def respond_adsieve(method, path, query, body):
    if path == "/health":
        return {"status": "healthy", "environment": "production", "version": "1.8.0", "contract_version": "0.9.0"}
    if path == "/health/ready":
        return {"status": "ready", "database": "connected", "environment": "production", "version": "1.8.0", "contract_version": "0.9.0"}
    if path == "/v1/stats":
        return {"patterns": 5120, "contributors": 214, "shows": 1630, "active_users": 301, "sponsors": 840, "version": "1.8.0", "contract_version": "0.9.0", "by_tier": {}, "by_category": {},
                "latest_change": {"at": "2026-12-20T07:00:00Z", "seq": 4411},
                "added_per_day": [{"date": f"2026-12-{14 + i}", "patterns": n} for i, n in enumerate([12, 30, 18, 44, 25, 9, 33])]}
    if path == "/admin/patterns" and method == "GET":
        items = [p for p in PATTERNS if all([
            not query.get("status") or p["status"] == query["status"][0],
            not query.get("sponsor_match") or p["sponsor_match"] == query["sponsor_match"][0],
            not query.get("submitter") or p["submitter"] == query["submitter"][0]])]
        limit = int(query.get("limit", ["50"])[0])
        after = query.get("after", [""])[0]
        start = next((i + 1 for i, p in enumerate(items) if p["community_id"] == after), 0) if after else 0
        page = items[start:start + limit]
        return {"patterns": page, "next_after": page[-1]["community_id"] if start + limit < len(items) else None}
    m = re.fullmatch(r"/admin/patterns/([0-9a-f-]{36})/(remove|restore|lock|correct|link)", path)
    if m:
        pattern = next((p for p in PATTERNS if p["community_id"] == m.group(1)), None)
        if not pattern:
            return ("error", 404, {"code": "not_found", "message": "No such pattern."})
        action = m.group(2)
        if action == "remove":
            pattern.update(status="removed", removal_reason=body.get("reason"))
        elif action == "restore":
            pattern.update(status="active", removal_reason=None, locked=True)
        elif action == "lock":
            pattern["locked"] = method == "POST"
        elif action == "correct":
            pattern.update({k: v for k, v in body.items() if k in ("sponsor", "category")})
        return {"pattern": pattern}
    if path == "/admin/submitters" and method == "GET":
        sb = query.get("shadowbanned", [""])[0]
        items = [s for s in SUBMITTERS if not sb or s["shadowbanned"] == (sb == "true")]
        return {"submitters": items, "next_after": None}
    m = re.fullmatch(r"/admin/submitters/([0-9a-f]{64})", path)
    if m:
        s = next((x for x in SUBMITTERS if x["public_id"] == m.group(1)), SUBMITTERS[1])
        return {"first_seen": s["first_seen"], "public_id": s["public_id"], "role": s["role"], "shadowbanned": s["shadowbanned"],
                "submissions": [{"community_id": uuid_for(i), "created_at": f"2026-11-0{1 + i}T09:00:00Z", "status": "active" if i % 2 == 0 else "removed"} for i in range(4)],
                "votes": [{"community_id": uuid_for(10 + i), "counted": i % 2 == 0, "created_at": f"2026-12-0{1 + i}T09:00:00Z", "hidden": False, "ip_hash": digest(f"net-{i}"),
                           "reason": "false_positive" if i % 2 == 0 else None, "value": "down" if i % 2 == 0 else "up"} for i in range(3)]}
    if re.fullmatch(r"/admin/(submitters/[0-9a-f]{64}|ip-hashes/[0-9a-f]{64})/shadowban", path):
        return {"shadowbanned": bool(body.get("banned")), "purged": 6 if body.get("purge") else 0, "restored": 4 if body.get("restore") else 0}
    if path == "/admin/ad-scopes" and method == "GET":
        return SCOPES
    if path == "/admin/ad-scopes":
        return {"ad_scopes_version": 8, "id": body.get("id"), "kind": body.get("kind"), "state": "published"}
    if re.fullmatch(r"/admin/shows/[0-9a-f]{64}/archive", path):
        return {"archived": bool(body.get("archived")), "changed": 12, "show_hash": path.split("/")[3]}
    return None


def emptied(service, path, data):
    if service == "culvert":
        if path == "/admin/v1/bans":
            return {"bans": []}
        if path == "/admin/v1/metrics":
            return {**data, "requests": 0, "bytes": 0, "activeSeconds": 0, "instances": [], "caps": [{**c, "used": 0, "percent": 0} for c in data["caps"]]}
        if path == "/admin/v1/health":
            return {**data, "instancesTotal": 0, "errorsToday": {}, "errorPercentToday": {}, "listenerRequestsToday": 0}
    else:
        if path == "/admin/patterns":
            return {"patterns": [], "next_after": None}
        if path == "/admin/submitters":
            return {"submitters": [], "next_after": None}
        if path == "/admin/ad-scopes":
            return {**data, "networks": [], "ad_platforms": [], "candidates": []}
    return data


def update_cloudflare(body):
    """Mirror SettingsStore.cloudflare_update: same validation and error codes."""
    if not isinstance(body, dict) or not body or set(body) - {"accountId", "token"}:
        raise server.DashboardError(422, "invalid_body", "Send a JSON object with accountId or token.")
    for key in body:
        if CLOUDFLARE[f"{key}FromEnv"]:
            raise server.DashboardError(409, "set_by_environment", f"The {key} is set by an environment variable.")
    for key, check, code in (("accountId", server.validate_account_id, "invalid_account_id"), ("token", server.validate_token, "invalid_token")):
        if body.get(key) is not None:
            try:
                check(body[key])
            except ValueError as exc:
                raise server.DashboardError(422, code, str(exc)) from None
    for key in body:
        CLOUDFLARE[f"{key}Set"] = body[key] is not None


def update_settings(cur, body):
    """Mirror SettingsStore.update: same validation and error codes; return True when a stored token was cleared."""
    if not isinstance(body, dict) or not body or set(body) - {"url", "token"}:
        raise server.DashboardError(422, "invalid_body", "Send a JSON object with url or token.")
    for key in body:
        if cur[f"{key}FromEnv"]:
            raise server.DashboardError(409, "set_by_environment", f"The {key} is set by an environment variable.")
    url = cur["url"]
    if "url" in body:
        try:
            url = server.validate_base_url(body["url"]) if body["url"] is not None else None
        except ValueError as exc:
            raise server.DashboardError(422, "invalid_url", str(exc)) from None
    if body.get("token") is not None:
        try:
            server.validate_token(body["token"])
        except ValueError as exc:
            raise server.DashboardError(422, "invalid_token", str(exc)) from None
        if not url:
            raise server.DashboardError(422, "invalid_token", "Set the URL first, or send it in the same request.")
    was_set = cur["tokenSet"]
    if "token" in body:
        cur["tokenSet"] = body["token"] is not None
    elif url is None or server.origin_of(url) != server.origin_of(cur["url"] or url):
        cur["tokenSet"] = False
    cur["url"] = url
    return was_set and not cur["tokenSet"] and "token" not in body


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, status, payload=None, headers=None):
        raw = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        for k, v in server.SECURITY_HEADERS.items():
            self.send_header(k, v)
        if payload is not None:
            self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def dash_error(self, status, code, message, headers=None):
        self.send_json(status, {"error": code, "message": message}, {"X-Dashboard-Error": "1", **(headers or {})})

    def authed(self):
        if not STATE["auth"]:
            return True
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        return "sid" in cookie and cookie["sid"].value in SESSIONS

    def body(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            raise server.DashboardError(400, "invalid_json", "The request body is not valid JSON.") from None

    def do_GET(self):
        self.route("GET")

    do_POST = do_PUT = do_DELETE = lambda self: self.route(self.command)

    def route(self, method):
        try:
            self.dispatch(method)
        except server.DashboardError as exc:
            self.dash_error(exc.status, exc.code, exc.message, exc.headers)

    def dispatch(self, method):
        url = urlparse(self.path)
        path, query = url.path, parse_qs(url.query, keep_blank_values=True)
        host = self.headers.get("Host") or ""
        if host.lower() not in ALLOWED_HOSTS:
            raise server.DashboardError(421, "host_not_allowed", "This host name is not allowed. Add it to DASHBOARD_ALLOWED_HOSTS.")
        if path == "/__mode":
            STATE["mode"] = query.get("m", ["normal"])[0]
            if "auth" in query:
                STATE["auth"] = query["auth"][0] == "1"
            return self.send_json(200, {"mode": STATE["mode"], "auth": STATE["auth"]})
        if path == "/healthz":
            return self.send_json(200, {"status": "ok", "version": server.VERSION})
        if not path.startswith("/api/"):
            return self.static(path)
        if method != "GET":
            if self.headers.get("X-Dashboard-CSRF") != "1":
                raise server.DashboardError(403, "csrf", "The CSRF header is missing.")
            origin = self.headers.get("Origin")
            if not origin or urlparse(origin).netloc.lower() != host.lower():
                raise server.DashboardError(403, "csrf", "The request origin is missing or does not match this server.")
        if path == "/api/session" and method == "GET":
            return self.send_json(200, {"authenticated": self.authed()})
        if path == "/api/login" and method == "POST":
            return self.login()
        if path == "/api/logout" and method == "POST":
            SESSIONS.clear()
            return self.send_json(204)
        if not self.authed():
            raise server.DashboardError(401, "unauthenticated", "Sign in to continue.")
        if path == "/api/settings" and method == "GET":
            return self.send_json(200, {"services": SETTINGS, "cloudflare": CLOUDFLARE})
        if path == "/api/cloudflare/usage" and method == "GET":
            return self.cloudflare_usage(self.raw_query())
        m = re.fullmatch(r"/api/settings/([a-z]+)(/test)?", path)
        if m and m.group(1) == "cloudflare":
            if m.group(2) and method == "POST":
                return self.send_json(200, self.cloudflare_test())
            if not m.group(2) and method == "PUT":
                update_cloudflare(self.body())
                return self.send_json(200, CLOUDFLARE)
            raise server.DashboardError(405, "method_not_allowed", "That method is not supported here.")
        if m and m.group(1) in server.SERVICES:
            service = m.group(1)
            if m.group(2) and method == "POST":
                return self.send_json(200, self.test(service))
            if not m.group(2) and method == "PUT":
                cleared = update_settings(SETTINGS[service], self.body())
                return self.send_json(200, {**SETTINGS[service], "tokenCleared": cleared})
            raise server.DashboardError(405, "method_not_allowed", "That method is not supported here.")
        m = re.fullmatch(r"/api/proxy/([a-z]+)(/.*)", path)
        if m and m.group(1) in server.SERVICES:
            return self.proxy(m.group(1), method, m.group(2), self.raw_query())
        raise server.DashboardError(404, "not_found", "No such API route.")

    def raw_query(self):
        return self.path.partition("?")[2]

    def login(self):
        if not STATE["auth"]:
            return self.send_json(204)
        password = self.body().get("password")
        if password == "demo":
            SESSIONS.add("s1")
            return self.send_json(204, None, {"Set-Cookie": "sid=s1; Path=/; HttpOnly; SameSite=Strict"})
        if password == "wait":
            raise server.DashboardError(429, "too_many_attempts", "Too many sign-in attempts. Try again later.", {"Retry-After": "30"})
        raise server.DashboardError(401, "invalid_password", "The password is not correct.")

    def cloudflare_configured(self):
        return CLOUDFLARE["accountIdSet"] and CLOUDFLARE["tokenSet"] and STATE["mode"] != "unconfigured"

    def cloudflare_usage(self, raw_query):
        server.clean_query(raw_query, ("refresh",))
        if not self.cloudflare_configured():
            raise server.DashboardError(409, "not_configured", "Cloudflare is not configured.")
        if STATE["mode"] == "error":
            raise server.DashboardError(502, "cloudflare_auth", "Cloudflare refused the token. Check that it is valid and has the Account Analytics: Read permission.")
        data = cloudflare_usage()
        if STATE["mode"] == "empty":
            data = {**data, "scripts": [], "days": [{**day, "scripts": [], "workerRequests": 0} for day in data["days"]]}
        self.send_json(200, data)

    def cloudflare_test(self):
        if not CLOUDFLARE["accountIdSet"] or not CLOUDFLARE["tokenSet"]:
            return {"ok": False, "status": None, "error": "no_account_id" if not CLOUDFLARE["accountIdSet"] else "no_token"}
        bad = STATE["mode"] == "error"
        return {"ok": not bad, "status": None if bad else 200, "error": "cloudflare_auth" if bad else None}

    def test(self, service):
        cur = SETTINGS[service]
        if not cur["url"]:
            return {"public": {"ok": False, "status": None, "version": None, "error": "not_configured"},
                    "admin": {"ok": False, "status": None, "error": "not_configured"}}
        bad = STATE["mode"] == "error"
        return {"public": {"ok": not bad, "status": None if bad else 200, "version": None if bad else "0.4.0", "error": "upstream_unreachable" if bad else None},
                "admin": {"ok": not bad, "status": 401 if bad else 200, "error": "http_401" if bad else None}}

    def proxy(self, service, method, path, raw_query):
        route, allowed = server.match_route(service, method, path)
        if route is None or not allowed:
            raise server.DashboardError(403, "not_allowed", "That upstream route is not allowed.")
        server.clean_query(raw_query, route[2])
        cur = SETTINGS[service]
        mode = STATE["mode"]
        if mode == "unconfigured" or not cur["url"]:
            raise server.DashboardError(409, "not_configured", f"The {service} URL is not configured.")
        if path.startswith("/admin") and not cur["tokenSet"]:
            raise server.DashboardError(409, "not_configured", f"The {service} admin token is not configured.")
        body = self.body() if method != "GET" else {}
        query = parse_qs(raw_query, keep_blank_values=True)
        if mode == "error":
            if service == "culvert":
                raise server.DashboardError(502, "upstream_unreachable", "The upstream server could not be reached.")
            return self.send_json(500, {"code": "internal_error", "message": "The server hit an error."})
        data = respond_culvert(method, path, body) if service == "culvert" else respond_adsieve(method, path, query, body)
        if data is None:
            return self.send_json(404, {"code": "not_found", "message": "No such route."} if service == "adsieve" else {"error": "not_found"})
        if isinstance(data, tuple):
            return self.send_json(data[1], data[2])
        if mode == "empty" and method == "GET":
            data = emptied(service, path, data)
        self.send_json(200, data)

    def static(self, path):
        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        # Look the path up among the real files so no path is built from the request.
        files = {f.relative_to(STATIC).as_posix(): f for f in STATIC.rglob("*") if f.is_file()}
        target = files.get(rel)
        if target is None:
            self.send_response(404)
            self.end_headers()
            return
        raw = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        for k, v in server.SECURITY_HEADERS.items():
            self.send_header(k, v)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8099)
    args = parser.parse_args()
    ALLOWED_HOSTS = server.build_allowed_hosts(args.port, ())
    print(f"mock dashboard on http://127.0.0.1:{args.port} mode={STATE['mode']}", file=sys.stderr)
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
