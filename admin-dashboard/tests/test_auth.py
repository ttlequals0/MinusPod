import stat

import pytest

import server
from conftest import PASSWORD, FakeClock


def test_healthz_and_session_need_no_auth(make_dashboard):
    d = make_dashboard()
    assert d.call("GET", "/healthz", cookie=None).json == {"status": "ok", "version": server.VERSION}
    assert d.call("GET", "/api/session", cookie=None).json == {"authenticated": False}


def test_login_sets_hardened_cookie_and_session(make_dashboard):
    d = make_dashboard()
    r = d.call("POST", "/api/login", {"password": PASSWORD}, cookie=None)
    assert r.status == 204
    cookie = r.headers["set-cookie"]
    for part in ("mp_admin_session=", "HttpOnly", "SameSite=Strict", "Path=/"):
        assert part in cookie
    assert "Secure" not in cookie
    d.cookie = cookie.split(";")[0].split("=", 1)[1]
    assert d.call("GET", "/api/session").json == {"authenticated": True}


def test_wrong_password(make_dashboard):
    d = make_dashboard()
    r = d.call("POST", "/api/login", {"password": "nope"}, cookie=None)
    assert r.status == 401 and r.json["error"] == "invalid_password"
    assert r.headers["x-dashboard-error"] == "1"
    assert "set-cookie" not in r.headers


def test_api_requires_session(make_dashboard):
    d = make_dashboard()
    r = d.call("GET", "/api/settings", cookie=None)
    assert r.status == 401 and r.json["error"] == "unauthenticated"
    assert d.call("GET", "/api/proxy/culvert/v1/health", cookie=None).status == 401


def test_lockout_after_five_failures_with_fake_clock(make_dashboard):
    clock = FakeClock()
    d = make_dashboard(clock=clock)
    for _ in range(5):
        assert d.call("POST", "/api/login", {"password": "bad"}, cookie=None).status == 401
    r = d.call("POST", "/api/login", {"password": PASSWORD}, cookie=None)
    assert r.status == 429 and r.json["error"] == "too_many_attempts"
    assert int(r.headers["retry-after"]) > 0
    clock.now += server.LOGIN_WINDOW_SECONDS + 1
    assert d.call("POST", "/api/login", {"password": PASSWORD}, cookie=None).status == 204


def test_logout_clears_cookie_and_session(dash):
    old = dash.cookie
    r = dash.call("POST", "/api/logout")
    assert r.status == 204 and "Max-Age=0" in r.headers["set-cookie"]
    assert dash.call("GET", "/api/session", cookie=old).json == {"authenticated": False}


def test_session_idle_expiry_and_sliding(make_dashboard):
    clock = FakeClock()
    d = make_dashboard(clock=clock)
    d.login()
    clock.now += server.SESSION_IDLE_SECONDS - 10
    assert d.call("GET", "/api/session").json == {"authenticated": True}
    clock.now += server.SESSION_IDLE_SECONDS - 10
    assert d.call("GET", "/api/session").json == {"authenticated": True}
    clock.now += server.SESSION_IDLE_SECONDS + 1
    assert d.call("GET", "/api/session").json == {"authenticated": False}


def test_secure_cookie_only_when_proxy_trusted(make_dashboard):
    hdr = {"X-Forwarded-Proto": "https"}
    d = make_dashboard()
    assert "Secure" not in d.call("POST", "/api/login", {"password": PASSWORD}, hdr, cookie=None).headers["set-cookie"]
    t = make_dashboard({"DASHBOARD_TRUST_PROXY": "1"})
    assert "Secure" in t.call("POST", "/api/login", {"password": PASSWORD}, hdr, cookie=None).headers["set-cookie"]


@pytest.mark.parametrize("env", [{}, {"DASHBOARD_PASSWORD": "short"}])
def test_startup_refused_without_strong_password(env):
    with pytest.raises(server.ConfigError, match="DASHBOARD_PASSWORD"):
        server.Config.from_env(env, "127.0.0.1")


def test_no_auth_only_on_loopback(make_dashboard):
    env = {"DASHBOARD_NO_AUTH": "1"}
    with pytest.raises(server.ConfigError):
        server.Config.from_env(env, "0.0.0.0")
    cfg = server.Config.from_env(env, "127.0.0.1")
    assert cfg.auth_required is False
    d = make_dashboard({"DASHBOARD_PASSWORD": "", "DASHBOARD_NO_AUTH": "1"})
    assert d.call("GET", "/api/settings", cookie=None).status == 200


def test_main_refuses_to_start(monkeypatch, capsys):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    monkeypatch.delenv("DASHBOARD_NO_AUTH", raising=False)
    assert server.main() == 2
    assert "DASHBOARD_PASSWORD" in capsys.readouterr().err


def test_csrf_header_required(dash):
    r = dash.call("POST", "/api/logout", csrf=False)
    assert r.status == 403 and r.json["error"] == "csrf"
    r = dash.call("PUT", "/api/settings/culvert", {"url": None}, csrf=False)
    assert r.status == 403


def test_csrf_origin_required_and_must_match_host(dash):
    ok = {"Origin": f"https://127.0.0.1:{dash.port}"}
    assert dash.call("PUT", "/api/settings/culvert", {"url": None}, ok).status == 200
    bad = ("http://evil.example", "null", f"http://127.0.0.1:{dash.port + 1}", "http://[")
    for origin in bad:
        r = dash.call("PUT", "/api/settings/culvert", {"url": None}, {"Origin": origin})
        assert r.status == 403 and r.json["error"] == "csrf"
    raw = dash.call("PUT", "/api/settings/culvert", {"url": None}, {"Origin": ""})
    assert raw.status == 403
    assert dash.call("POST", "/api/login", {"password": PASSWORD}, {"Origin": "http://evil.example"}).status == 403


def test_origin_missing_is_refused(dash):
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", dash.port, timeout=10)
    try:
        conn.request("POST", "/api/logout", headers={"X-Dashboard-CSRF": "1", "Cookie": f"mp_admin_session={dash.cookie}"})
        r = conn.getresponse()
        assert r.status == 403 and b"csrf" in r.read()
    finally:
        conn.close()


@pytest.mark.parametrize("path", ["/", "/healthz", "/api/session", "/api/settings", "/missing"])
@pytest.mark.parametrize("host", ["evil.example", "evil.example:80", "127.0.0.1", "localhost", "", "127.0.0.1:1"])
def test_host_header_validated_everywhere(dash, path, host):
    r = dash.call("GET", path, headers={"Host": host})
    assert r.status == 421 and r.json["error"] == "host_not_allowed"
    assert r.headers["x-dashboard-error"] == "1"
    assert host not in r.body.decode() or host == ""
    assert "DASHBOARD_ALLOWED_HOSTS" in r.json["message"]


def test_host_allowlist_defaults_and_env(make_dashboard):
    d = make_dashboard({"DASHBOARD_ALLOWED_HOSTS": "Dash.Example.com:9000, [::1]:7"})
    for host in (f"localhost:{d.port}", f"127.0.0.1:{d.port}", f"[::1]:{d.port}", "dash.example.com:9000", "[::1]:7", "DASH.example.com:9000"):
        assert d.call("GET", "/healthz", headers={"Host": host}).status == 200
    assert d.call("GET", "/healthz", headers={"Host": "dash.example.com"}).status == 421


@pytest.mark.parametrize("value", ["*.example.com", "a b", "host:99999x", "http://x", "x/y", "-bad"])
def test_invalid_allowed_hosts_refuse_start(value):
    with pytest.raises(server.ConfigError, match="DASHBOARD_ALLOWED_HOSTS"):
        server.Config.from_env({"DASHBOARD_PASSWORD": "p" * 12, "DASHBOARD_ALLOWED_HOSTS": value}, "127.0.0.1")


def test_portless_hosts_only_for_80_and_443():
    assert "localhost" not in server.build_allowed_hosts(8090, ())
    for port in (80, 443):
        assert {"localhost", "127.0.0.1", "[::1]", f"localhost:{port}"} <= server.build_allowed_hosts(port, ())


def test_password_hash_is_scrypt(make_dashboard):
    d = make_dashboard()
    assert len(d.srv.password_digest) == 32
    assert d.srv.password_matches(PASSWORD) and not d.srv.password_matches("wrong")
    assert not d.srv.password_matches("\ud800")


def test_login_race_is_atomic(make_dashboard):
    import threading

    d = make_dashboard()
    n = 14
    barrier = threading.Barrier(n)
    out = []

    def attempt():
        barrier.wait(10)
        out.append(d.call("POST", "/api/login", {"password": "bad"}, cookie=None).status)

    threads = [threading.Thread(target=attempt) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert len(out) == n and set(out) <= {401, 429}
    assert out.count(401) <= server.LOGIN_MAX_FAILURES
    final = d.call("POST", "/api/login", {"password": PASSWORD}, cookie=None).status
    assert final == (429 if out.count(401) == server.LOGIN_MAX_FAILURES else 204)


def test_global_limit_never_blocks_clean_address(log_lines):
    clock = FakeClock()
    s = server.Sessions(clock)
    for i in range(server.GLOBAL_SOFT_FAILURES):
        assert s.begin_login(f"addr{i}") == 0
        s.finish_login(f"addr{i}", False)
    assert s.begin_login("fresh") == 0
    s.finish_login("fresh", True)
    assert s.begin_login("addr0") > 0
    clock.now += server.LOGIN_WINDOW_SECONDS + 1
    assert s.begin_login("addr0") == 0


def test_global_threshold_warns_once_without_identifiers(caplog):
    import logging

    s = server.Sessions(FakeClock())
    with caplog.at_level(logging.WARNING, logger="dashboard"):
        for i in range(server.GLOBAL_SOFT_FAILURES + 3):
            s.begin_login(f"10.0.0.{i}")
            s.finish_login(f"10.0.0.{i}", False)
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1 and "10.0.0" not in warnings[0]


def test_global_limit_over_http_clean_address_signs_in(make_dashboard):
    d = make_dashboard({"DASHBOARD_TRUST_PROXY": "1"})
    for i in range(server.GLOBAL_SOFT_FAILURES):
        d.srv.sessions.begin_login(f"o{i}")
        d.srv.sessions.finish_login(f"o{i}", False)
    ok = d.call("POST", "/api/login", {"password": PASSWORD}, {"X-Forwarded-For": "clean"}, cookie=None)
    assert ok.status == 204
    d.srv.sessions.begin_login("dirty")
    d.srv.sessions.finish_login("dirty", False)
    r = d.call("POST", "/api/login", {"password": PASSWORD}, {"X-Forwarded-For": "dirty"}, cookie=None)
    assert r.status == 429


def test_hard_ceiling_refuses_clean_addresses_until_window_passes():
    clock = FakeClock()
    s = server.Sessions(clock)
    for i in range(server.GLOBAL_HARD_ATTEMPTS):
        assert s.begin_login(f"a{i}") == 0
        s.finish_login(f"a{i}", False)
    wait = s.begin_login("clean")
    assert 0 < wait <= server.LOGIN_WINDOW_SECONDS + 1
    clock.now += server.LOGIN_WINDOW_SECONDS + 1
    assert s.begin_login("clean") == 0


def test_hard_ceiling_counts_inflight():
    s = server.Sessions(FakeClock())
    for i in range(server.GLOBAL_HARD_ATTEMPTS):
        assert s.begin_login(f"a{i}") == 0
    assert s.begin_login("clean") > 0
    s.finish_login("a0", None)
    assert s.begin_login("clean") == 0


def test_tracked_addresses_capped_and_oldest_evicted():
    clock = FakeClock()
    s = server.Sessions(clock)
    for i in range(10000):
        clock.now += 0.001
        s.begin_login(f"x{i}")
        s.finish_login(f"x{i}", False)
        assert len(s.failures) <= server.MAX_TRACKED_ADDRS
    assert "x0" not in s.failures and "x9999" in s.failures
    assert len(s.failures) == server.MAX_TRACKED_ADDRS


def test_retried_address_is_not_evicted_first():
    clock = FakeClock()
    s = server.Sessions(clock)
    for i in range(server.MAX_TRACKED_ADDRS):
        clock.now += 0.001
        s.begin_login(f"x{i}")
        s.finish_login(f"x{i}", False)
    clock.now += 0.001
    s.begin_login("x0")
    s.finish_login("x0", False)
    s.begin_login("new")
    s.finish_login("new", False)
    assert "x0" in s.failures and "x1" not in s.failures


def test_inflight_released_on_invalid_json_and_derivation_error(make_dashboard, monkeypatch):
    d = make_dashboard()
    r = d.call("POST", "/api/login", b"{not json", {"Content-Type": "application/json"}, cookie=None)
    assert r.status == 400
    assert d.srv.sessions.inflight == {} and d.srv.sessions.inflight_total == 0
    assert not d.srv.sessions.failures

    def boom(_):
        raise RuntimeError("kdf failed")

    monkeypatch.setattr(d.srv, "password_matches", boom)
    assert d.call("POST", "/api/login", {"password": "x"}, cookie=None).status == 500
    assert d.srv.sessions.inflight == {} and d.srv.sessions.inflight_total == 0
    assert d.srv.derivations.acquire(blocking=False)
    d.srv.derivations.release()


def test_inflight_attempts_count_and_cancel_releases():
    s = server.Sessions(FakeClock())
    for _ in range(server.LOGIN_MAX_FAILURES):
        assert s.begin_login("a") == 0
    assert s.begin_login("a") > 0
    s.finish_login("a", None)
    assert s.begin_login("a") == 0
    s.finish_login("a", True)


def test_derivation_cap_returns_429(make_dashboard):
    d = make_dashboard()
    for _ in range(server.MAX_LOGIN_DERIVATIONS):
        assert d.srv.derivations.acquire(blocking=False)
    try:
        r = d.call("POST", "/api/login", {"password": PASSWORD}, cookie=None)
        assert r.status == 429 and r.json["error"] == "too_many_attempts" and r.headers["retry-after"] == "1"
        assert not d.srv.sessions.failures and not d.srv.sessions.global_failures
        assert d.srv.sessions.inflight == {} and d.srv.sessions.inflight_total == 0
    finally:
        for _ in range(server.MAX_LOGIN_DERIVATIONS):
            d.srv.derivations.release()


def test_client_address_ignores_forwarded_header_by_default(make_dashboard):
    d = make_dashboard()
    for i in range(5):
        d.call("POST", "/api/login", {"password": "bad"}, {"X-Forwarded-For": f"9.9.9.{i}"}, cookie=None)
    r = d.call("POST", "/api/login", {"password": PASSWORD}, {"X-Forwarded-For": "1.2.3.4"}, cookie=None)
    assert r.status == 429


def test_trusted_proxy_uses_last_forwarded_entry(make_dashboard):
    d = make_dashboard({"DASHBOARD_TRUST_PROXY": "1"})
    for i in range(5):
        d.call("POST", "/api/login", {"password": "bad"}, {"X-Forwarded-For": f"spoof{i}, 10.0.0.1"}, cookie=None)
    r = d.call("POST", "/api/login", {"password": PASSWORD}, {"X-Forwarded-For": "other, 10.0.0.1"}, cookie=None)
    assert r.status == 429
    r = d.call("POST", "/api/login", {"password": PASSWORD}, {"X-Forwarded-For": "x, 10.0.0.2"}, cookie=None)
    assert r.status == 204


def test_session_cookie_attributes_fixed(make_dashboard):
    d = make_dashboard({"DASHBOARD_TRUST_PROXY": "1"})
    for hdr in ({}, {"X-Forwarded-Proto": "https"}):
        c = d.call("POST", "/api/login", {"password": PASSWORD}, hdr, cookie=None).headers["set-cookie"]
        assert {"HttpOnly", "SameSite=Strict", "Path=/"} <= set(c.split("; "))


def test_settings_file_is_private(make_dashboard):
    d = make_dashboard()
    d.login()
    d.configure("culvert", "https://relay.example.com")
    path = d.config.data_dir / "config.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def _raw(port):
    import socket

    sock = socket.create_connection(("127.0.0.1", port), timeout=10)
    return sock


LOGIN_HEAD = b"POST /api/login HTTP/1.0\r\nHost: 127.0.0.1:%d\r\nContent-Length: 50\r\nContent-Type: application/json\r\nOrigin: http://127.0.0.1:%d\r\nX-Dashboard-CSRF: 1\r\n\r\n"


def _held(port, addr):
    sock = _raw(port)
    head = LOGIN_HEAD.replace(b"X-Dashboard-CSRF: 1\r\n", b"X-Dashboard-CSRF: 1\r\nX-Forwarded-For: " + addr + b"\r\n")
    sock.sendall(head % (port, port))
    return sock


def test_half_open_login_consumes_no_attempt_and_is_closed(make_dashboard):
    d = make_dashboard()
    d.config.request_timeout = 0.3
    sock = _raw(d.port)
    try:
        sock.sendall(LOGIN_HEAD % (d.port, d.port))
        assert sock.recv(4096) == b""
    finally:
        sock.close()
    s = d.srv.sessions
    assert s.inflight_total == 0 and not s.failures and not s.global_failures


def test_many_half_open_logins_do_not_block_real_login(make_dashboard):
    import threading

    d = make_dashboard({"DASHBOARD_TRUST_PROXY": "1"})
    d.srv.slots = threading.BoundedSemaphore(400)
    socks = []
    try:
        for i in range(server.GLOBAL_HARD_ATTEMPTS):
            socks.append(_held(d.port, b"10.1.%d.%d" % (i // 200, i % 200)))
        assert d.srv.sessions.inflight_total == 0
        assert d.call("POST", "/api/login", {"password": PASSWORD}, cookie=None).status == 204
    finally:
        for sock in socks:
            sock.close()


def test_malformed_login_bodies_leave_limiter_untouched(make_dashboard, monkeypatch):
    d = make_dashboard()
    calls = []
    monkeypatch.setattr(d.srv.sessions, "begin_login", lambda addr: calls.append(addr) or 0)
    assert d.call("POST", "/api/login", b"{not json", cookie=None).status == 400
    assert d.call("POST", "/api/login", b"x" * 5000, cookie=None).status == 413
    assert calls == []


def test_connection_cap_returns_503_and_recovers(make_dashboard):
    import json
    import threading

    d = make_dashboard()
    d.srv.slots = threading.BoundedSemaphore(2)
    idle = [_raw(d.port), _raw(d.port)]
    extra = _raw(d.port)
    try:
        extra.sendall(b"GET /healthz HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n\r\n" % d.port)
        data = b""
        try:
            while chunk := extra.recv(4096):
                data += chunk
        except ConnectionResetError:
            # macOS can reset after the response if the server closed with unread input.
            pass
        assert data.startswith(b"HTTP/1.0 503") and b"Retry-After: 1" in data
        assert json.loads(data.split(b"\r\n\r\n", 1)[1])["error"] == "busy"
    finally:
        extra.close()
        for sock in idle:
            sock.close()
    assert d.srv.slots.acquire(timeout=10)
    d.srv.slots.release()
    assert d.call("GET", "/healthz").status == 200


def _drip_until_closed(sock, data, interval, limit):
    """Send one byte per interval; return seconds until the server cuts the connection, or None."""
    import time

    start = time.monotonic()
    for byte in data:
        if time.monotonic() - start > limit:
            return None
        try:
            sock.sendall(bytes([byte]))
        except OSError:
            return time.monotonic() - start
        time.sleep(interval)
    return None


def test_dripping_client_hits_the_request_deadline(make_dashboard):
    d = make_dashboard()
    d.config.request_deadline = 0.5
    sock = _raw(d.port)
    try:
        sent = b"GET /healthz HTTP/1.0\r\nHost: 127.0.0.1:%d\r\nX-Pad: " % d.port + b"a" * 400
        elapsed = _drip_until_closed(sock, sent, 0.05, 5)
        assert elapsed is not None and elapsed < 2.5
        sock.settimeout(5)
        try:
            assert sock.recv(4096) == b""
        except ConnectionResetError:
            pass
    finally:
        sock.close()
    assert d.call("GET", "/healthz").status == 200


def test_dripping_body_hits_the_request_deadline(make_dashboard):
    d = make_dashboard()
    d.config.request_deadline = 0.5
    sock = _raw(d.port)
    try:
        sock.sendall(LOGIN_HEAD % (d.port, d.port))
        elapsed = _drip_until_closed(sock, b'{"password": "' + b"a" * 400, 0.05, 5)
        assert elapsed is not None and elapsed < 2.5
    finally:
        sock.close()
    assert d.srv.sessions.inflight_total == 0 and not d.srv.sessions.failures


def _wait_for(predicate, seconds=5):
    import time

    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_per_address_connection_cap(make_dashboard):
    d = make_dashboard({"DASHBOARD_TRUST_PROXY": "1"})
    slots = d.srv.client_slots
    held = [_held(d.port, b"10.0.0.1") for _ in range(server.MAX_CONNECTIONS_PER_ADDR)]
    try:
        assert _wait_for(lambda: slots.counts.get("10.0.0.1") == server.MAX_CONNECTIONS_PER_ADDR)
        refused = d.call("GET", "/healthz", headers={"X-Forwarded-For": "10.0.0.1"})
        assert refused.status == 503 and refused.headers["retry-after"] == "1"
        assert refused.json["error"] == "busy"
        assert d.call("GET", "/healthz", headers={"X-Forwarded-For": "10.0.0.2"}).status == 200
    finally:
        for sock in held:
            sock.close()
    assert _wait_for(lambda: not slots.counts)
    assert d.call("GET", "/healthz", headers={"X-Forwarded-For": "10.0.0.1"}).status == 200
    # The slot is released after the response is sent
    assert _wait_for(lambda: not slots.counts)


def _cookie(d, headers=None):
    return d.call("POST", "/api/login", {"password": PASSWORD}, headers, cookie=None).headers["set-cookie"]


@pytest.mark.parametrize(
    "env,headers,secure",
    [
        ({}, {"X-Forwarded-Proto": "https"}, False),
        ({"DASHBOARD_TRUST_PROXY": "1"}, {"X-Forwarded-Proto": "https"}, True),
        ({"DASHBOARD_COOKIE_SECURE": "always"}, {}, True),
        ({"DASHBOARD_COOKIE_SECURE": "ALWAYS", "DASHBOARD_TRUST_PROXY": "1"}, {}, True),
        ({"DASHBOARD_COOKIE_SECURE": "never", "DASHBOARD_TRUST_PROXY": "1"}, {"X-Forwarded-Proto": "https"}, False),
    ],
)
def test_cookie_secure_modes(make_dashboard, env, headers, secure):
    assert ("Secure" in _cookie(make_dashboard(env), headers).split("; ")) is secure


def test_cookie_secure_value_is_validated():
    with pytest.raises(server.ConfigError, match="DASHBOARD_COOKIE_SECURE"):
        server.Config.from_env({"DASHBOARD_PASSWORD": PASSWORD, "DASHBOARD_COOKIE_SECURE": "sometimes"}, "127.0.0.1")


@pytest.mark.parametrize(
    "env,host,warns",
    [
        ({}, "0.0.0.0", True),
        ({}, "127.0.0.1", False),
        ({"DASHBOARD_TRUST_PROXY": "1"}, "0.0.0.0", False),
        ({"DASHBOARD_COOKIE_SECURE": "always"}, "0.0.0.0", False),
        ({"DASHBOARD_COOKIE_SECURE": "never", "DASHBOARD_TRUST_PROXY": "1"}, "0.0.0.0", True),
    ],
)
def test_insecure_cookie_startup_warning(env, host, warns):
    config = server.Config.from_env({"DASHBOARD_PASSWORD": PASSWORD, **env}, host)
    message = server.insecure_cookie_warning(config, host)
    assert (message is not None) is warns
    if message:
        assert "DASHBOARD_COOKIE_SECURE=always" in message


def test_no_cookie_warning_without_auth():
    config = server.Config.from_env({"DASHBOARD_PASSWORD": PASSWORD}, "0.0.0.0")
    config.auth_required = False
    assert server.insecure_cookie_warning(config, "0.0.0.0") is None
