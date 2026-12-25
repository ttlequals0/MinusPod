import http.client
import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import server

PASSWORD = "correct-horse-battery"
TOKEN = "T0ken" + "x" * 40
H1 = "ab" * 32
H2 = "cd" * 32
UUID1 = "123e4567-e89b-12d3-a456-426614174000"


class FakeUpstream:
    """Local HTTP server that records requests and answers from `respond`."""

    def __init__(self):
        self.requests = []
        self.release = threading.Event()
        self.respond = lambda req: (200, {}, b'{"ok": true, "version": "9.9.9"}')
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _do(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                req = {
                    "method": self.command,
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": body,
                }
                outer.requests.append(req)
                status, headers, payload = outer.respond(req)
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = do_DELETE = _do

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self):
        self.release.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(5)


class Resp:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    @property
    def json(self):
        return json.loads(self.body)


class Dashboard:
    def __init__(self, env, clock=None, static_dir=None):
        base = {"DASHBOARD_PASSWORD": PASSWORD}
        self.config = server.Config.from_env({**base, **env}, "127.0.0.1")
        if static_dir:
            self.config.static_dir = static_dir
        self.srv = server.DashboardServer(("127.0.0.1", 0), self.config, clock or __import__("time").time)
        self.port = self.srv.server_address[1]
        self.thread = threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()
        self.cookie = None

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(5)

    def call(self, method, path, body=None, headers=None, cookie="auto", csrf=True):
        hdrs = dict(headers or {})
        if csrf and method not in ("GET", "HEAD"):
            hdrs.setdefault("X-Dashboard-CSRF", "1")
            hdrs.setdefault("Origin", f"http://127.0.0.1:{self.port}")
        if cookie == "auto":
            cookie = self.cookie
        if cookie:
            hdrs["Cookie"] = f"{server.COOKIE_NAME}={cookie}"
        data = None
        if body is not None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        hdrs.setdefault("Connection", "close")
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(method, path, body=data, headers=hdrs)
            done = conn.sock.dup()
            try:
                r = conn.getresponse()
                resp = Resp(r.status, {k.lower(): v for k, v in r.getheaders()}, r.read())
                # The server logs after it responds; wait for it to close so the log line exists.
                done.settimeout(10)
                while done.recv(4096):
                    pass
            finally:
                done.close()
            return resp
        finally:
            conn.close()

    def login(self):
        r = self.call("POST", "/api/login", {"password": PASSWORD}, cookie=None)
        assert r.status == 204
        self.cookie = r.headers["set-cookie"].split(";")[0].split("=", 1)[1]
        return self.cookie

    def configure(self, service, url, token=TOKEN):
        r = self.call("PUT", f"/api/settings/{service}", {"url": url, "token": token})
        assert r.status == 200, r.body


@pytest.fixture
def upstream():
    up = FakeUpstream()
    try:
        yield up
    finally:
        up.close()


@pytest.fixture
def make_dashboard(tmp_path):
    made = []

    def make(env=None, clock=None, static_dir=None):
        d = Dashboard({"DASHBOARD_DATA_DIR": str(tmp_path / "data"), **(env or {})}, clock, static_dir)
        made.append(d)
        return d

    try:
        yield make
    finally:
        for d in made:
            d.close()


@pytest.fixture
def dash(make_dashboard):
    d = make_dashboard()
    d.login()
    return d


@pytest.fixture
def proxied(dash, upstream):
    dash.configure("culvert", upstream.url)
    dash.configure("adsieve", upstream.url)
    return dash


class FakeClock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture
def log_lines():
    records = []

    class H(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    h = H()
    lg = logging.getLogger("dashboard")
    old = lg.level
    lg.addHandler(h)
    lg.setLevel(logging.INFO)
    try:
        yield records
    finally:
        lg.removeHandler(h)
        lg.setLevel(old)
