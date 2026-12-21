import json

import pytest

import server
from conftest import H1, H2, TOKEN, UUID1

CULVERT = [
    ("GET", "/v1/health", False),
    ("GET", "/v1/contract", False),
    ("GET", "/admin/v1/health", True),
    ("GET", "/admin/v1/metrics", True),
    ("GET", "/admin/v1/limits", True),
    ("PUT", "/admin/v1/limits/kill-switch", True),
    ("GET", f"/admin/v1/instances/{H1}", True),
    ("PUT", f"/admin/v1/instances/{H1}/limits", True),
    ("GET", "/admin/v1/bans", True),
    ("POST", "/admin/v1/bans/from-url", True),
    ("POST", f"/admin/v1/bans/tokens/{H1}", True),
    ("DELETE", f"/admin/v1/bans/tokens/{H1}", True),
    ("POST", f"/admin/v1/bans/networks/{H2}", True),
    ("DELETE", f"/admin/v1/bans/networks/{H2}", True),
    ("POST", f"/admin/v1/bans/networks/from-instance/{H1}", True),
]
ADSIEVE = [
    ("GET", "/health", False),
    ("GET", "/health/ready", False),
    ("GET", "/v1/stats", False),
    ("GET", "/admin/patterns", True),
    ("POST", f"/admin/patterns/{UUID1}/remove", True),
    ("POST", f"/admin/patterns/{UUID1}/restore", True),
    ("POST", f"/admin/patterns/{UUID1}/lock", True),
    ("DELETE", f"/admin/patterns/{UUID1}/lock", True),
    ("POST", f"/admin/patterns/{UUID1}/link", True),
    ("POST", f"/admin/patterns/{UUID1}/correct", True),
    ("POST", f"/admin/shows/{H1}/archive", True),
    ("GET", "/admin/submitters", True),
    ("GET", f"/admin/submitters/{H1}", True),
    ("POST", f"/admin/submitters/{H1}/shadowban", True),
    ("POST", f"/admin/ip-hashes/{H2}/shadowban", True),
    ("GET", "/admin/ad-scopes", True),
    ("POST", "/admin/ad-scopes", True),
]
CASES = [("culvert", *c) for c in CULVERT] + [("adsieve", *c) for c in ADSIEVE]


@pytest.mark.parametrize("service,method,path,admin", CASES)
def test_allowed_route_reaches_upstream(proxied, upstream, service, method, path, admin):
    body = {"reason": "x"} if method != "GET" else None
    r = proxied.call(method, f"/api/proxy/{service}{path}", body)
    assert r.status == 200 and r.json["ok"] is True
    assert "x-dashboard-error" not in r.headers
    (req,) = upstream.requests
    assert (req["method"], req["path"]) == (method, path)
    assert req["headers"].get("authorization") == (f"Bearer {TOKEN}" if admin else None)
    if body:
        assert json.loads(req["body"]) == body
        assert req["headers"]["content-type"] == "application/json"


def test_allowed_query_keys_forwarded(proxied, upstream):
    q = "status=active&limit=5&after=" + UUID1
    assert proxied.call("GET", f"/api/proxy/adsieve/admin/patterns?{q}").status == 200
    assert upstream.requests[0]["path"] == f"/admin/patterns?{q}"
    proxied.call("GET", "/api/proxy/adsieve/admin/submitters?shadowbanned=true&limit=2")
    assert upstream.requests[1]["path"] == "/admin/submitters?shadowbanned=true&limit=2"


def test_base_path_prefix_is_kept(dash, upstream):
    dash.configure("culvert", upstream.url + "/relay")
    dash.call("GET", "/api/proxy/culvert/v1/health")
    assert upstream.requests[0]["path"] == "/relay/v1/health"


DISALLOWED = [
    ("culvert", "POST", "/v1/health"),
    ("culvert", "GET", "/admin/v1/bans/from-url"),
    ("culvert", "DELETE", "/admin/v1/limits/kill-switch"),
    ("culvert", "GET", "/admin/v1/other"),
    ("culvert", "GET", "/v1/other"),
    ("culvert", "GET", f"/admin/v1/instances/{H1.upper()}"),
    ("culvert", "GET", f"/admin/v1/instances/{H1[:-1]}"),
    ("culvert", "GET", f"/admin/v1/instances/{H1}/"),
    ("culvert", "GET", f"/admin/v1/instances/{H1}/limits"),
    ("culvert", "GET", "/admin/v1/health?x=1"),
    ("adsieve", "GET", "/admin/patterns?evil=1"),
    ("adsieve", "GET", "/admin/patterns?limit=1&limit=2"),
    ("adsieve", "GET", "/admin/patterns?limit=1;x"),
    ("adsieve", "GET", "/admin/patterns?status=a%0d%0ab"),
    ("adsieve", "GET", "/admin/patterns?status=a/b"),
    ("adsieve", "GET", "/admin/patterns?limit"),
    ("adsieve", "GET", "/admin/submitters?status=x"),
    ("adsieve", "GET", "/health?x=1"),
    ("adsieve", "PUT", "/admin/ad-scopes"),
    ("adsieve", "DELETE", f"/admin/patterns/{UUID1}/remove"),
    ("adsieve", "POST", f"/admin/patterns/{UUID1.upper()}/remove"),
    ("adsieve", "POST", f"/admin/patterns/{H1}/remove"),
    ("adsieve", "GET", "/admin/patterns/"),
    ("adsieve", "GET", "/docs"),
    ("adsieve", "GET", "/v1/patterns"),
]


@pytest.mark.parametrize("service,method,path", DISALLOWED)
def test_disallowed_never_reaches_upstream(proxied, upstream, service, method, path):
    r = proxied.call(method, f"/api/proxy/{service}{path}", {"a": 1} if method != "GET" else None)
    assert r.status == 403 and r.json["error"] == "not_allowed"
    assert r.headers["x-dashboard-error"] == "1"
    assert upstream.requests == []


TRICKS = [
    "/admin/v1/../admin/v1/health",
    "/admin/v1/health/..",
    "/%2e%2e/admin/v1/health",
    "/admin/v1/%2e%2e/v1/health",
    "/admin%2fv1/health",
    "/admin/v1%2fhealth",
    "/v1%2Fhealth",
    "//admin/v1/health",
    "/admin//v1/health",
    "/http://evil.example/admin/v1/health",
    "//evil.example/admin/v1/health",
    "/@evil.example/admin/v1/health",
    "/admin/v1/health@evil.example",
    "/v1/health%00",
    "/v1/health\\..\\x",
    "/v1/health;x",
    "/v1/health%3Fx=1",
    "/v1/health%23",
    "/./v1/health",
]


@pytest.mark.parametrize("trick", TRICKS)
@pytest.mark.parametrize("service", ["culvert", "adsieve"])
def test_path_tricks_never_reach_upstream(proxied, upstream, service, trick):
    r = proxied.call("GET", f"/api/proxy/{service}{trick}")
    assert r.status in (403, 404)
    assert upstream.requests == []


def test_absolute_url_request_target_never_reaches_upstream(proxied, upstream):
    r = proxied.call("GET", f"http://127.0.0.1:{upstream.httpd.server_address[1]}/v1/health")
    assert r.status in (400, 404, 403, 421)
    assert upstream.requests == []


def test_client_headers_and_cookies_not_forwarded(proxied, upstream):
    hdrs = {
        "Authorization": "Bearer client-supplied",
        "X-Custom": "1",
        "X-Forwarded-For": "6.6.6.6",
        "Origin": f"http://127.0.0.1:{proxied.port}",
        "Content-Type": "application/json",
    }
    proxied.call("POST", f"/api/proxy/adsieve/admin/patterns/{UUID1}/remove", {"a": 1}, hdrs)
    got = upstream.requests[0]["headers"]
    assert got["authorization"] == f"Bearer {TOKEN}"
    assert set(got) <= {"host", "accept", "user-agent", "content-type", "content-length", "authorization", "connection", "accept-encoding"}
    assert "cookie" not in got and "x-custom" not in got and "origin" not in got


def test_public_probe_has_no_token_even_with_client_bearer(proxied, upstream):
    proxied.call("GET", "/api/proxy/culvert/v1/health", headers={"Authorization": "Bearer x"})
    assert "authorization" not in upstream.requests[0]["headers"]


def test_request_body_cap_and_validation(proxied, upstream):
    path = f"/api/proxy/adsieve/admin/patterns/{UUID1}/remove"
    big = json.dumps({"x": "a" * (server.MAX_REQUEST_BODY)}).encode()
    assert proxied.call("POST", path, big).status == 413
    assert proxied.call("POST", path, b"{not json").json["error"] == "invalid_json"
    assert upstream.requests == []
    assert proxied.call("POST", path).status == 200
    assert upstream.requests[0]["body"] == b""


def test_not_configured(dash, upstream):
    r = dash.call("GET", "/api/proxy/culvert/v1/health")
    assert r.status == 409 and r.json["error"] == "not_configured"
    dash.call("PUT", "/api/settings/culvert", {"url": upstream.url})
    assert dash.call("GET", "/api/proxy/culvert/v1/health").status == 200
    r = dash.call("GET", "/api/proxy/culvert/admin/v1/health")
    assert r.status == 409 and r.json["error"] == "not_configured"
    assert upstream.requests[-1]["path"] == "/v1/health"


def test_unknown_service(proxied):
    assert proxied.call("GET", "/api/proxy/other/v1/health").status == 404


@pytest.mark.parametrize("status", [401, 404, 422, 429, 500])
def test_upstream_errors_pass_through(proxied, upstream, status):
    upstream.respond = lambda req: (status, {"Retry-After": "7"} if status == 429 else {}, b'{"code": "boom"}')
    r = proxied.call("GET", "/api/proxy/adsieve/admin/ad-scopes")
    assert r.status == status and r.json == {"code": "boom"}
    assert "x-dashboard-error" not in r.headers
    assert r.headers.get("retry-after") == ("7" if status == 429 else None)


def test_redirect_not_followed(proxied, upstream):
    upstream.respond = lambda req: (302, {"Location": "/elsewhere"}, b"")
    r = proxied.call("GET", "/api/proxy/culvert/v1/health")
    assert r.status == 502 and r.json["error"] == "bad_upstream_response"
    assert len(upstream.requests) == 1


def test_non_json_response(proxied, upstream):
    upstream.respond = lambda req: (200, {}, b"<html>nope</html>")
    r = proxied.call("GET", "/api/proxy/culvert/v1/health")
    assert r.status == 502 and r.json["error"] == "bad_upstream_response"


def test_oversized_response(proxied, upstream, monkeypatch):
    monkeypatch.setattr(server, "MAX_UPSTREAM_BODY", 1000)
    upstream.respond = lambda req: (200, {}, b'{"a": "' + b"x" * 5000 + b'"}')
    r = proxied.call("GET", "/api/proxy/culvert/v1/health")
    assert r.status == 502 and r.json["error"] == "response_too_large"


def test_upstream_timeout(proxied, upstream):
    proxied.config.upstream_timeout = 0.4

    def slow(req):
        upstream.release.wait(5)
        return 200, {}, b"{}"

    upstream.respond = slow
    r = proxied.call("GET", "/api/proxy/culvert/v1/health")
    assert r.status == 504 and r.json["error"] == "upstream_timeout"


def test_upstream_unreachable(dash):
    dash.configure("culvert", "http://127.0.0.1:1")
    r = dash.call("GET", "/api/proxy/culvert/v1/health")
    assert r.status == 502 and r.json["error"] == "upstream_unreachable"


def test_proxy_needs_csrf_for_writes(proxied, upstream):
    r = proxied.call("PUT", "/api/proxy/culvert/admin/v1/limits/kill-switch", {"enabled": True}, csrf=False)
    assert r.status == 403 and upstream.requests == []


def test_https_certificate_is_verified(dash):
    import ssl
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()

    cert = _self_signed()
    if not cert:
        pytest.skip("openssl is needed to build a test certificate")
    httpd = HTTPServer(("127.0.0.1", 0), H)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(*cert)
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)
    t = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    t.start()
    try:
        dash.configure("culvert", f"https://localhost:{httpd.server_address[1]}")
        r = dash.call("GET", "/api/proxy/culvert/v1/health")
        assert r.status == 502 and r.json["error"] == "upstream_unreachable"
    finally:
        httpd.shutdown()
        httpd.server_close()
        t.join(5)


_CERT = []


def _self_signed():
    import shutil
    import subprocess
    import tempfile

    if _CERT:
        return _CERT[0]
    if not shutil.which("openssl"):
        return None
    d = tempfile.mkdtemp()
    crt, key = f"{d}/c.pem", f"{d}/k.pem"
    subprocess.run(
        ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", crt, "-days", "1", "-subj", "/CN=localhost"],
        check=True,
        capture_output=True,
        timeout=60,
    )
    _CERT.append((crt, key))
    return _CERT[0]


def test_logs_never_contain_secrets(proxied, upstream, log_lines):
    q = "status=zzsecretquery"
    proxied.call("GET", f"/api/proxy/culvert/admin/v1/instances/{H1}")
    proxied.call("POST", f"/api/proxy/adsieve/admin/patterns/{UUID1}/remove", {"reason": "bodysecret"})
    proxied.call("GET", f"/api/proxy/adsieve/admin/patterns?{q}")
    proxied.call("GET", f"/api/proxy/culvert/admin/v1/bans/tokens/{H2}/../x")
    proxied.call("POST", "/api/login", {"password": "wrong-password-value"}, cookie=None)
    proxied.call("POST", "/api/settings/culvert/test")
    blob = "\n".join(log_lines)
    for secret in (H1, H2, UUID1, TOKEN, server_password(), "wrong-password-value", "bodysecret", "zzsecretquery", "127.0.0.1:" + str(upstream.httpd.server_address[1])):
        assert secret not in blob
    assert "/api/proxy/culvert/admin/v1/instances/{h} 200" in blob
    assert "/api/proxy/adsieve/admin/patterns/{u}/remove 200" in blob
    assert len(log_lines) >= 6


def server_password():
    from conftest import PASSWORD

    return PASSWORD
