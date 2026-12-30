import json

import pytest

import server
from conftest import TOKEN


def test_defaults_and_round_trip(dash):
    empty = {"url": None, "tokenSet": False, "urlFromEnv": False, "tokenFromEnv": False}
    cf_empty = {"accountIdSet": False, "tokenSet": False, "accountIdFromEnv": False, "tokenFromEnv": False}
    assert dash.call("GET", "/api/settings").json == {"services": {"culvert": empty, "adsieve": empty}, "cloudflare": cf_empty}
    r = dash.call("PUT", "/api/settings/adsieve", {"url": "https://sieve.example.com/", "token": TOKEN})
    assert r.json == {**empty, "url": "https://sieve.example.com", "tokenSet": True, "tokenCleared": False}
    assert dash.call("GET", "/api/settings").json["services"]["adsieve"]["url"] == "https://sieve.example.com"
    assert dash.call("GET", "/api/settings").json["services"]["culvert"] == empty


def test_absent_key_unchanged_and_null_clears(dash):
    dash.configure("culvert", "https://relay.example.com")
    r = dash.call("PUT", "/api/settings/culvert", {"url": "https://relay.example.com/sub"})
    assert r.json["tokenSet"] is True and r.json["tokenCleared"] is False
    r = dash.call("PUT", "/api/settings/culvert", {"token": None})
    assert r.json["tokenSet"] is False and r.json["tokenCleared"] is False
    r = dash.call("PUT", "/api/settings/culvert", {"url": None})
    assert r.json["url"] is None


def test_settings_persist_across_restart(make_dashboard):
    d = make_dashboard()
    d.login()
    d.configure("culvert", "https://relay.example.com")
    store = server.SettingsStore(d.config)
    assert store.effective("culvert") == ("https://relay.example.com", TOKEN)


@pytest.mark.parametrize(
    "url",
    [
        "http://relay.example.com",
        "ftp://relay.example.com",
        "https://user:pw@relay.example.com",
        "https://relay.example.com?x=1",
        "https://relay.example.com#frag",
        "https://relay.example.com/a b",
        "https://",
        "relay.example.com",
        "https://relay.example.com/%2e%2e",
        "https://relay.example.com/../x",
        "",
        5,
    ],
)
def test_invalid_url(dash, url):
    r = dash.call("PUT", "/api/settings/culvert", {"url": url})
    assert r.status == 422 and r.json["error"] == "invalid_url"
    assert r.headers["x-dashboard-error"] == "1"


@pytest.mark.parametrize("url", ["http://localhost:8080", "http://127.0.0.1:9", "http://[::1]:9", "https://a.example.com/culvert/"])
def test_valid_url(dash, url):
    assert dash.call("PUT", "/api/settings/culvert", {"url": url}).status == 200


def test_http_upstream_env_opt_in(make_dashboard):
    d = make_dashboard({"DASHBOARD_ALLOW_HTTP_UPSTREAM": "1"})
    d.login()
    assert d.call("PUT", "/api/settings/culvert", {"url": "http://relay.internal:8000"}).status == 200


@pytest.mark.parametrize("token", ["short", "x" * 513, "a" * 31 + " ", "a" * 20 + " " + "b" * 20, "a" * 40 + "é", 7])
def test_invalid_token(dash, token):
    r = dash.call("PUT", "/api/settings/culvert", {"token": token})
    assert r.status == 422 and r.json["error"] == "invalid_token"


def test_bad_bodies(dash):
    assert dash.call("PUT", "/api/settings/culvert", {"bogus": 1}).status == 422
    assert dash.call("PUT", "/api/settings/culvert", b"not json").status == 400
    assert dash.call("PUT", "/api/settings/other", {"url": None}).status == 404


def test_env_overrides_file_and_blocks_writes(make_dashboard):
    env = {"CULVERT_URL": "https://env.example.com/", "CULVERT_ADMIN_TOKEN": "E" * 40}
    d = make_dashboard(env)
    d.login()
    view = d.call("GET", "/api/settings").json["services"]["culvert"]
    assert view == {"url": "https://env.example.com", "tokenSet": True, "urlFromEnv": True, "tokenFromEnv": True}
    for body in ({"url": "https://x.example.com"}, {"token": TOKEN}, {"url": None}):
        r = d.call("PUT", "/api/settings/culvert", body)
        assert r.status == 409 and r.json["error"] == "set_by_environment"
    assert d.call("GET", "/api/settings").json["services"]["adsieve"]["urlFromEnv"] is False


def test_partial_env_allows_other_field(make_dashboard):
    d = make_dashboard({"ADSIEVE_URL": "https://env.example.com"})
    d.login()
    r = d.call("PUT", "/api/settings/adsieve", {"token": TOKEN})
    assert r.status == 200 and r.json["urlFromEnv"] is True and r.json["tokenSet"] is True


def test_invalid_env_refuses_start():
    with pytest.raises(server.ConfigError):
        server.Config.from_env({"DASHBOARD_PASSWORD": "p" * 12, "CULVERT_URL": "http://relay.example.com"}, "127.0.0.1")
    with pytest.raises(server.ConfigError):
        server.Config.from_env({"DASHBOARD_PASSWORD": "p" * 12, "ADSIEVE_ADMIN_TOKEN": "short"}, "127.0.0.1")


def test_token_never_in_any_response(make_dashboard, upstream):
    secret = "S3cretTokenValue" + "z" * 30
    d = make_dashboard({"CULVERT_ADMIN_TOKEN": secret, "CULVERT_URL": upstream.url})
    d.login()
    d.configure("adsieve", upstream.url, secret + "2")
    responses = [
        d.call("GET", "/api/settings"),
        d.call("PUT", "/api/settings/adsieve", {"token": secret + "3"}),
        d.call("POST", "/api/settings/adsieve/test"),
        d.call("POST", "/api/settings/culvert/test"),
        d.call("GET", "/api/proxy/adsieve/admin/submitters"),
    ]
    for r in responses:
        assert "S3cretTokenValue" not in r.body.decode() + json.dumps(r.headers)


def test_connection_test(dash, upstream):
    dash.configure("culvert", upstream.url)
    r = dash.call("POST", "/api/settings/culvert/test").json
    assert r["public"] == {"ok": True, "status": 200, "version": "9.9.9", "error": None}
    assert r["admin"] == {"ok": True, "status": 200, "error": None}
    paths = [(q["path"], "authorization" in q["headers"]) for q in upstream.requests]
    assert paths == [("/v1/health", False), ("/admin/v1/health", True)]


def test_connection_test_adsieve_paths(dash, upstream):
    dash.configure("adsieve", upstream.url)
    dash.call("POST", "/api/settings/adsieve/test")
    assert [q["path"] for q in upstream.requests] == ["/health", "/admin/submitters?limit=1"]


def test_connection_test_failures(dash, upstream):
    upstream.respond = lambda req: (401, {}, b'{"error": "unauthorized"}') if "authorization" in req["headers"] else (
        200,
        {},
        b"{}",
    )
    dash.configure("culvert", upstream.url)
    r = dash.call("POST", "/api/settings/culvert/test").json
    assert r["public"]["ok"] is True and r["public"]["version"] is None
    assert r["admin"] == {"ok": False, "status": 401, "error": "http_401"}
    dash.call("PUT", "/api/settings/culvert", {"token": None})
    assert dash.call("POST", "/api/settings/culvert/test").json["admin"]["error"] == "no_token"


def test_connection_test_unconfigured_and_unreachable(dash):
    r = dash.call("POST", "/api/settings/adsieve/test").json
    assert r["public"]["error"] == "not_configured" and r["admin"]["ok"] is False
    dash.configure("adsieve", "http://127.0.0.1:1")
    r = dash.call("POST", "/api/settings/adsieve/test").json
    assert r["public"]["error"] == "upstream_unreachable"


def test_url_origin_change_clears_token(dash, upstream):
    dash.configure("culvert", upstream.url)
    r = dash.call("PUT", "/api/settings/culvert", {"url": "https://other.example.com"})
    assert r.json["tokenSet"] is False and r.json["tokenCleared"] is True
    assert dash.call("GET", "/api/settings").json["services"]["culvert"]["tokenSet"] is False
    assert "token" not in json.loads((dash.config.data_dir / "config.json").read_text())["culvert"]


def test_url_change_with_new_token_keeps_it(dash):
    dash.configure("culvert", "https://a.example.com")
    r = dash.call("PUT", "/api/settings/culvert", {"url": "https://b.example.com", "token": "N" * 40})
    assert r.json["tokenSet"] is True and r.json["tokenCleared"] is False


def test_clearing_url_clears_token(dash):
    dash.configure("culvert", "https://a.example.com")
    r = dash.call("PUT", "/api/settings/culvert", {"url": None})
    assert r.json["tokenSet"] is False and r.json["tokenCleared"] is True


def test_same_origin_path_change_keeps_token(dash):
    dash.configure("culvert", "https://a.example.com")
    r = dash.call("PUT", "/api/settings/culvert", {"url": "https://a.example.com/x"})
    assert r.json["tokenSet"] is True and r.json["tokenCleared"] is False


def test_token_needs_a_url(dash):
    r = dash.call("PUT", "/api/settings/culvert", {"token": TOKEN})
    assert r.status == 422 and r.json["error"] == "invalid_token"


def test_token_not_sent_to_another_origin_at_send_time(dash, upstream):
    dash.configure("culvert", upstream.url)
    path = dash.config.data_dir / "config.json"
    data = json.loads(path.read_text())
    data["culvert"]["url"] = upstream.url.replace("127.0.0.1", "localhost")
    path.write_text(json.dumps(data))
    store = server.SettingsStore(dash.config)
    assert store.effective("culvert") == (data["culvert"]["url"], None)
    dash.srv.settings = store
    r = dash.call("GET", "/api/proxy/culvert/admin/v1/health")
    assert r.status == 409 and upstream.requests == []


def test_env_token_requires_env_url():
    with pytest.raises(server.ConfigError, match="CULVERT_URL"):
        server.Config.from_env({"DASHBOARD_PASSWORD": "p" * 12, "CULVERT_ADMIN_TOKEN": "E" * 40}, "127.0.0.1")


def test_corrupt_settings_file_is_read_only_and_untouched(make_dashboard, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text("{not json")
    d = make_dashboard()
    d.login()
    assert d.call("GET", "/api/settings").status == 200
    r = d.call("PUT", "/api/settings/culvert", {"url": "https://a.example.com"})
    assert r.status == 500 and r.json["error"] == "storage_error"
    assert (data / "config.json").read_text() == "{not json"
    assert [p.name for p in data.iterdir()] == ["config.json"]


def test_non_object_settings_file_is_read_only(make_dashboard, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text("[1]")
    d = make_dashboard()
    d.login()
    assert d.call("PUT", "/api/settings/culvert", {"url": None}).status == 500
