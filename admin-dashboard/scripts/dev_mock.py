"""Development mock of the dashboard server. Placeholder data only.

Run: python3 admin-dashboard/scripts/dev_mock.py [--port 8099]
Modes (env MOCK_MODE or GET /__mode?m=...): normal, empty, error, unconfigured.
Set MOCK_AUTH=1 to require the password "demo".
"""
import argparse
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

STATIC = Path(__file__).resolve().parent.parent / "static"
STATE = {"mode": os.environ.get("MOCK_MODE", "normal"), "auth": os.environ.get("MOCK_AUTH") == "1", "kill": False}
SESSIONS = set()
SETTINGS = {
    "culvert": {"url": "https://relay.example.com", "tokenSet": True, "urlFromEnv": False, "tokenFromEnv": False},
    "adsieve": {"url": "https://adsieve.example.com", "tokenSet": True, "urlFromEnv": True, "tokenFromEnv": False},
}


def digest(label):
    return hashlib.sha256(label.encode()).hexdigest()


def uuid_for(i):
    h = digest(f"pattern-{i}")
    return f"{h[:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


SPONSORS = ["Acme", "Example Co", "Widgets Inc", "Sample Brand", None]
CATEGORIES = ["sponsor", "cross_promo", "self_promo", "intro", "outro"]
STATUSES = ["active", "active", "active", "hidden", "removed", "archived"]
PATTERNS = []
for i in range(60):
    sponsor = SPONSORS[i % len(SPONSORS)]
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
        "text_template": f"This part of the show is brought to you by {sponsor or 'a sponsor'}. Visit example.com/offer {i} and use the code SHOW for ten percent off your first order, then get back to the conversation.",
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


def respond_culvert(method, path, body):
    if path == "/v1/health":
        return {"status": "ok", "environment": "production", "version": "0.4.0", "protocol": 1}
    if path == "/v1/contract":
        return {"contract": "0.3.0", "protocol": 1, "version": "0.4.0", "limits": {"maxStreams": 4}, "idleExpiryDays": 30}
    if path == "/admin/v1/health":
        return {"status": "ok", "version": "0.4.0", "environment": "production", "day": "2026-12-20", "instancesSeenToday": 188, "instancesWithTrafficToday": 143,
                "listenerRequestsToday": 42800, "errorsToday": {"offline": 310, "limited": 92, "origin_error": 41, "timeout": 12}, "errorPercentToday": {"offline": 0.72, "limited": 0.21, "origin_error": 0.1, "timeout": 0.03}}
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
            return {**data, "errorsToday": {}, "errorPercentToday": {}, "listenerRequestsToday": 0}
    else:
        if path == "/admin/patterns":
            return {"patterns": [], "next_after": None}
        if path == "/admin/submitters":
            return {"submitters": [], "next_after": None}
        if path == "/admin/ad-scopes":
            return {**data, "networks": [], "ad_platforms": [], "candidates": []}
    return data


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, status, payload=None, headers=None):
        raw = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:")
        if payload is not None:
            self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def dash_error(self, status, code, message):
        self.send_json(status, {"error": code, "message": message}, {"X-Dashboard-Error": "1"})

    def authed(self):
        if not STATE["auth"]:
            return True
        cookie = SimpleCookie(self.headers.get("Cookie", ""))
        return "sid" in cookie and cookie["sid"].value in SESSIONS

    def body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length))
        except ValueError:
            return {}

    def do_GET(self):
        self.route("GET")

    do_POST = do_PUT = do_DELETE = lambda self: self.route(self.command)

    def route(self, method):
        url = urlparse(self.path)
        path, query = url.path, parse_qs(url.query)
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        if host not in ("localhost", "127.0.0.1", "[::1]"):
            return self.dash_error(421, "host_not_allowed", "This address is not accepted.")
        origin = self.headers.get("Origin")
        if method != "GET" and origin and urlparse(origin).netloc != self.headers.get("Host"):
            return self.dash_error(403, "csrf", "Origin does not match.")
        if path == "/__mode":
            STATE["mode"] = query.get("m", ["normal"])[0]
            if "auth" in query:
                STATE["auth"] = query["auth"][0] == "1"
            return self.send_json(200, {"mode": STATE["mode"], "auth": STATE["auth"]})
        if not path.startswith("/api/"):
            return self.static(path)
        body = self.body() if method != "GET" else {}
        if path == "/api/session":
            return self.send_json(200, {"authenticated": self.authed()})
        if path == "/api/login":
            if body.get("password") == "demo":
                SESSIONS.add("s1")
                return self.send_json(204, None, {"Set-Cookie": "sid=s1; Path=/; HttpOnly; SameSite=Strict"})
            if body.get("password") == "wait":
                return self.send_json(429, {"error": "too_many_attempts", "message": "Too many attempts."}, {"X-Dashboard-Error": "1", "Retry-After": "30"})
            return self.dash_error(401, "invalid_password", "Wrong password.")
        if path == "/api/logout":
            SESSIONS.clear()
            return self.send_json(204)
        if not self.authed():
            return self.dash_error(401, "unauthenticated", "Sign in first.")
        if method != "GET" and self.headers.get("X-Dashboard-CSRF") != "1":
            return self.dash_error(403, "csrf", "Missing CSRF header.")
        if path == "/api/settings":
            return self.send_json(200, {"services": SETTINGS})
        m = re.fullmatch(r"/api/settings/(culvert|adsieve)(/test)?", path)
        if m:
            service = m.group(1)
            if m.group(2):
                bad = STATE["mode"] == "error"
                return self.send_json(200, {"public": {"ok": not bad, "status": 200 if not bad else None, "version": "0.4.0", "error": "Could not connect." if bad else None},
                                            "admin": {"ok": not bad, "status": 200 if not bad else 401, "error": "The token was refused." if bad else None}})
            cleared = False
            cur = SETTINGS[service]
            if body.get("url") is not None and not cur["urlFromEnv"]:
                if urlparse(body["url"]).netloc != urlparse(cur["url"] or "").netloc and "token" not in body:
                    cleared = cur["tokenSet"]
                    cur["tokenSet"] = False
                cur["url"] = body["url"]
            if "token" in body:
                if body["token"] is not None and not cur["url"]:
                    return self.dash_error(422, "invalid_token", "Save an address first.")
                cur["tokenSet"] = body["token"] is not None
            return self.send_json(200, {"services": SETTINGS, "tokenCleared": cleared})
        m = re.fullmatch(r"/api/proxy/(culvert|adsieve)(/.*)", path)
        if not m:
            return self.dash_error(404, "not_found", "No such route.")
        return self.proxy(m.group(1), method, m.group(2), query, body)

    def proxy(self, service, method, path, query, body):
        mode = STATE["mode"]
        if mode == "unconfigured":
            return self.dash_error(409, "not_configured", "Set the address in Settings first.")
        if mode == "error":
            if service == "culvert":
                return self.dash_error(502, "upstream_unreachable", "The relay did not answer.")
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
        target = (STATIC / rel).resolve()
        if STATIC not in target.parents or not target.is_file():
            self.send_response(404)
            self.end_headers()
            return
        raw = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8099)
    args = parser.parse_args()
    print(f"mock dashboard on http://127.0.0.1:{args.port} mode={STATE['mode']}", file=sys.stderr)
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()
