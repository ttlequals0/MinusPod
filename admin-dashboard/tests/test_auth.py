import stat

import pytest

import server
from conftest import PASSWORD, FakeClock


def test_healthz_and_session_need_no_auth(make_dashboard):
    d = make_dashboard()
    assert d.call("GET", "/healthz", cookie=None).json == {"status": "ok"}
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


def test_csrf_origin_must_match_host(dash):
    ok = {"Origin": f"http://127.0.0.1:{dash.port}"}
    assert dash.call("PUT", "/api/settings/culvert", {"url": None}, ok).status == 200
    for origin in ("http://evil.example", "null", f"http://127.0.0.1:{dash.port + 1}"):
        r = dash.call("PUT", "/api/settings/culvert", {"url": None}, {"Origin": origin})
        assert r.status == 403 and r.json["error"] == "csrf"
    assert dash.call("POST", "/api/login", {"password": PASSWORD}, {"Origin": "http://evil.example"}).status == 403


def test_settings_file_is_private(make_dashboard):
    d = make_dashboard()
    d.login()
    d.configure("culvert", "https://relay.example.com")
    path = d.config.data_dir / "config.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
