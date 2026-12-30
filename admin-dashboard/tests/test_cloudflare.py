import datetime
import io
import json
import logging
import urllib.error

import pytest

import server

ACCOUNT = "0123456789abcdef0123456789abcdef"
NAMESPACE_A = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
NAMESPACE_B = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
CF_TOKEN = "CfTokenValue" + "q" * 30
NOW = datetime.datetime(2026, 12, 29, 15, 0, tzinfo=datetime.timezone.utc).timestamp()
DAYS = [f"2026-12-{d}" for d in range(23, 30)]


class Clock:
    def __init__(self, now=NOW):
        self.now = now

    def __call__(self):
        return self.now


class FakeResp:
    def __init__(self, status, payload):
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.status = status
        self.headers = {"Content-Length": str(len(raw))}
        self._body = io.BytesIO(raw)

    def read(self, n=-1):
        return self._body.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeOpener:
    def __init__(self):
        self.requests = []
        self.answer = lambda req: FakeResp(200, {"data": {"viewer": {"accounts": [sample_account()]}}})

    def open(self, req, timeout=None):
        self.requests.append(req)
        out = self.answer(req)
        if isinstance(out, BaseException):
            raise out
        return out


def sample_account():
    def p(date, ns, active, cpu=0, mem=0, peak=0):
        return {"dimensions": {"date": date, "namespaceId": ns},
                "sum": {"activeTime": active, "exceededCpuErrors": cpu, "exceededMemoryErrors": mem},
                "max": {"memoryUsageBytes": peak}}

    def i(date, ns, kind, requests, script="example-worker"):
        return {"dimensions": {"date": date, "namespaceId": ns, "scriptName": script, "type": kind},
                "sum": {"requests": requests}}

    def w(date, status, requests, script="example-worker"):
        return {"dimensions": {"date": date, "scriptName": script, "status": status}, "sum": {"requests": requests}}

    return {
        "p": [
            p("2026-12-29", NAMESPACE_A, 13_790_310_984, cpu=2, mem=1, peak=100 * 1024 * 1024),
            p("2026-12-29", NAMESPACE_B, 8_000_000, peak=64 * 1024 * 1024),
            p("2026-12-27", NAMESPACE_A, 120_000_000_000),
        ],
        "i": [
            i("2026-12-29", NAMESPACE_A, "http", 4094),
            i("2026-12-29", NAMESPACE_A, "alarm", 6),
            i("2026-12-29", NAMESPACE_A, "hibernation", 41),
            i("2026-12-28", NAMESPACE_A, "hibernation", 20),
            i("2026-12-27", NAMESPACE_A, "hibernation", 21),
        ],
        "w": [
            w("2026-12-29", "success", 5000),
            w("2026-12-29", "scriptThrewException", 3),
            w("2026-12-29", "exceededResources", 2),
            w("2026-12-29", "success", 10, "other-worker"),
            w("2026-12-26", "clientDisconnected", 7),
        ],
        "d": [{"dimensions": {"date": "2026-12-29"}, "sum": {"rowsRead": 2_024_584, "rowsWritten": 235}}],
    }


@pytest.fixture
def opener(monkeypatch):
    fake = FakeOpener()
    monkeypatch.setattr(server, "_opener", lambda: fake)
    return fake


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def cf(make_dashboard, opener, clock):
    d = make_dashboard({"CLOUDFLARE_ACCOUNT_ID": ACCOUNT, "CLOUDFLARE_API_TOKEN": CF_TOKEN}, clock)
    d.login()
    return d


def usage(d, refresh=False):
    return d.call("GET", "/api/cloudflare/usage" + ("?refresh=1" if refresh else ""))


# settings

def test_view_defaults_and_round_trip(dash):
    r = dash.call("PUT", "/api/settings/cloudflare", {"accountId": ACCOUNT, "token": CF_TOKEN})
    assert r.status == 200
    assert r.json == {"accountIdSet": True, "tokenSet": True, "accountIdFromEnv": False, "tokenFromEnv": False}
    assert dash.call("GET", "/api/settings").json["cloudflare"] == r.json
    assert json.loads((dash.config.data_dir / "config.json").read_text())["cloudflare"] == {"accountId": ACCOUNT, "token": CF_TOKEN}


def test_null_clears_and_absent_key_is_unchanged(dash):
    dash.call("PUT", "/api/settings/cloudflare", {"accountId": ACCOUNT, "token": CF_TOKEN})
    r = dash.call("PUT", "/api/settings/cloudflare", {"token": None})
    assert r.json["tokenSet"] is False and r.json["accountIdSet"] is True
    r = dash.call("PUT", "/api/settings/cloudflare", {"accountId": None})
    assert r.json == {"accountIdSet": False, "tokenSet": False, "accountIdFromEnv": False, "tokenFromEnv": False}


def test_settings_persist_across_restart(dash):
    dash.call("PUT", "/api/settings/cloudflare", {"accountId": ACCOUNT, "token": CF_TOKEN})
    assert server.SettingsStore(dash.config).cloudflare_effective() == (ACCOUNT, CF_TOKEN)


@pytest.mark.parametrize("value", ["short", "0123456789ABCDEF0123456789ABCDEF", "0123456789abcdef0123456789abcde", "g" * 32, "0" * 33, "", 5])
def test_invalid_account_id(dash, value):
    r = dash.call("PUT", "/api/settings/cloudflare", {"accountId": value})
    assert r.status == 422 and r.json["error"] == "invalid_account_id"
    assert r.headers["x-dashboard-error"] == "1"


@pytest.mark.parametrize("token", ["short", "x" * 513, "a" * 20 + " " + "b" * 20, "a" * 40 + "é", 7])
def test_invalid_token(dash, token):
    r = dash.call("PUT", "/api/settings/cloudflare", {"token": token})
    assert r.status == 422 and r.json["error"] == "invalid_token"


def test_bad_bodies(dash):
    assert dash.call("PUT", "/api/settings/cloudflare", {"bogus": 1}).status == 422
    assert dash.call("PUT", "/api/settings/cloudflare", {}).status == 422
    assert dash.call("PUT", "/api/settings/cloudflare", b"not json").status == 400
    assert dash.call("GET", "/api/settings/cloudflare").status == 405
    assert dash.call("DELETE", "/api/settings/cloudflare/test").status == 405


def test_env_overrides_file_and_blocks_writes(make_dashboard):
    d = make_dashboard({"CLOUDFLARE_ACCOUNT_ID": ACCOUNT, "CLOUDFLARE_API_TOKEN": CF_TOKEN})
    d.login()
    view = d.call("GET", "/api/settings").json["cloudflare"]
    assert view == {"accountIdSet": True, "tokenSet": True, "accountIdFromEnv": True, "tokenFromEnv": True}
    for body in ({"accountId": "f" * 32}, {"token": "N" * 40}, {"token": None}, {"accountId": None}):
        r = d.call("PUT", "/api/settings/cloudflare", body)
        assert r.status == 409 and r.json["error"] == "set_by_environment"


def test_partial_env_allows_the_other_field(make_dashboard):
    d = make_dashboard({"CLOUDFLARE_ACCOUNT_ID": ACCOUNT})
    d.login()
    r = d.call("PUT", "/api/settings/cloudflare", {"token": CF_TOKEN})
    assert r.status == 200 and r.json == {"accountIdSet": True, "tokenSet": True, "accountIdFromEnv": True, "tokenFromEnv": False}


def test_invalid_env_refuses_start():
    base = {"DASHBOARD_PASSWORD": "p" * 12}
    with pytest.raises(server.ConfigError, match="CLOUDFLARE"):
        server.Config.from_env({**base, "CLOUDFLARE_ACCOUNT_ID": "nope"}, "127.0.0.1")
    with pytest.raises(server.ConfigError, match="CLOUDFLARE"):
        server.Config.from_env({**base, "CLOUDFLARE_API_TOKEN": "short"}, "127.0.0.1")


def test_corrupt_settings_file_is_read_only(make_dashboard, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "config.json").write_text("{not json")
    d = make_dashboard()
    d.login()
    r = d.call("PUT", "/api/settings/cloudflare", {"accountId": ACCOUNT})
    assert r.status == 500 and r.json["error"] == "storage_error"
    assert (data / "config.json").read_text() == "{not json"


def test_unauthenticated_requests_are_refused(make_dashboard):
    d = make_dashboard()
    for method, path in (("GET", "/api/cloudflare/usage"), ("PUT", "/api/settings/cloudflare"), ("POST", "/api/settings/cloudflare/test")):
        assert d.call(method, path, {"token": None} if method == "PUT" else None, cookie=None).status == 401


def test_write_routes_need_csrf(dash):
    assert dash.call("PUT", "/api/settings/cloudflare", {"token": None}, csrf=False).status == 403
    assert dash.call("POST", "/api/settings/cloudflare/test", csrf=False).status == 403


# test connection

def test_connection_ok_uses_fixed_url_and_bearer(cf, opener):
    r = cf.call("POST", "/api/settings/cloudflare/test").json
    assert r == {"ok": True, "status": 200, "error": None}
    req = opener.requests[0]
    assert req.full_url == server.CLOUDFLARE_GRAPHQL_URL == "https://api.cloudflare.com/client/v4/graphql"
    assert req.get_header("Authorization") == f"Bearer {CF_TOKEN}"
    assert json.loads(req.data)["variables"] == {"a": ACCOUNT}


def test_connection_not_configured(dash, opener):
    assert dash.call("POST", "/api/settings/cloudflare/test").json["error"] == "no_account_id"
    dash.call("PUT", "/api/settings/cloudflare", {"accountId": ACCOUNT})
    assert dash.call("POST", "/api/settings/cloudflare/test").json["error"] == "no_token"
    assert opener.requests == []


@pytest.mark.parametrize(
    "answer,error",
    [
        (lambda req: FakeResp(403, {"errors": [{"message": "forbidden"}]}), "cloudflare_auth"),
        (lambda req: FakeResp(401, {}), "cloudflare_auth"),
        (lambda req: FakeResp(200, {"data": None, "errors": [{"message": "graphql: not authorized to access this account"}]}), "cloudflare_auth"),
        (lambda req: FakeResp(200, {"data": {"viewer": {"accounts": []}}}), "cloudflare_account"),
        (lambda req: FakeResp(200, {"errors": [{"message": "bad field"}]}), "cloudflare_error"),
        (lambda req: FakeResp(500, {}), "cloudflare_error"),
        (lambda req: urllib.error.URLError("down"), "upstream_unreachable"),
        (lambda req: TimeoutError(), "upstream_timeout"),
    ],
)
def test_connection_failures(cf, opener, answer, error):
    opener.answer = answer
    r = cf.call("POST", "/api/settings/cloudflare/test").json
    assert r["ok"] is False and r["error"] == error


# usage route

def test_not_configured(dash, opener):
    r = dash.call("GET", "/api/cloudflare/usage")
    assert r.status == 409 and r.json["error"] == "not_configured"
    assert opener.requests == []


def test_usage_normalization(cf, opener):
    r = usage(cf)
    assert r.status == 200
    out = r.json
    assert out["window"] == {"from": "2026-12-23", "to": "2026-12-29"}
    assert out["fetchedAt"] == "2026-12-29T15:00:00Z" and "today" not in out
    assert [d["date"] for d in out["days"]] == DAYS
    assert [d["partial"] for d in out["days"]] == [False] * 6 + [True]
    today = out["days"][-1]
    assert today["durableObjects"]["gbSeconds"] == 1724.789
    assert today["durableObjects"]["requests"] == 4094 + 6 + 3
    assert today["durableObjects"]["requestParts"] == {"http": 4094, "alarm": 6, "websocketMessages": 41, "websocketBilled": 3}
    assert today["workerRequests"] == 5015
    assert today["d1"] == {"rowsWritten": 235, "rowsRead": 2_024_584}
    assert today["problems"] == {"workerExceptions": 3, "workerResourceLimitErrors": 2, "cpuLimitErrors": 2, "memoryLimitErrors": 1}
    assert today["peakMemoryMb"] == 100.0 and out["memoryLimitMb"] == 128
    assert today["percents"]["d1_rows_read"] == 40.49
    by_name = {s["name"]: s for s in today["scripts"]}
    assert by_name["example-worker"] == {"name": "example-worker", "workerRequests": 5005, "durableObjectGbSeconds": 1723.789}
    assert by_name["other"]["durableObjectGbSeconds"] == 1.0
    assert by_name["other-worker"]["workerRequests"] == 10
    assert [s["name"] for s in out["scripts"]][0] == "example-worker"


def test_websocket_messages_bill_twenty_to_one_rounded_up_per_day(cf):
    days = {d["date"]: d["durableObjects"] for d in usage(cf).json["days"]}
    assert days["2026-12-28"]["requestParts"]["websocketBilled"] == 1 and days["2026-12-28"]["requests"] == 1
    assert days["2026-12-27"]["requestParts"]["websocketBilled"] == 2


def test_missing_days_are_zero_filled(cf):
    quiet = usage(cf).json["days"][0]
    assert quiet["date"] == "2026-12-23"
    assert quiet["workerRequests"] == 0 and quiet["scripts"] == [] and quiet["peakMemoryMb"] == 0
    assert quiet["durableObjects"]["gbSeconds"] == 0 and quiet["problems"] == {"workerExceptions": 0, "workerResourceLimitErrors": 0, "cpuLimitErrors": 0, "memoryLimitErrors": 0}
    assert set(quiet["percents"]) == {key for key, _ in server.CLOUDFLARE_CAPS}


def test_empty_account_still_answers(cf, opener):
    opener.answer = lambda req: FakeResp(200, {"data": {"viewer": {"accounts": [{"p": [], "i": [], "w": [], "d": []}]}}})
    out = usage(cf).json
    assert len(out["days"]) == 7 and out["scripts"] == []
    assert all(c["highest"] == {"date": None, "used": 0, "percent": 0} for c in out["caps"])


def test_caps_and_highest_day(cf):
    caps = {c["cap"]: c for c in usage(cf).json["caps"]}
    assert {k: c["limit"] for k, c in caps.items()} == {
        "worker_requests": 100_000, "durable_object_requests": 100_000, "durable_object_duration": 13_000,
        "d1_rows_written": 100_000, "d1_rows_read": 5_000_000,
    }
    duration = caps["durable_object_duration"]
    assert duration["today"] == {"used": 1724.789, "percent": 13.27}
    assert duration["highest"] == {"date": "2026-12-27", "used": 15000.0, "percent": 115.38}
    assert caps["worker_requests"]["highest"]["date"] == "2026-12-29"
    assert caps["d1_rows_written"]["today"]["percent"] == 0.24


def test_outbound_query_is_fixed_host_with_validated_dates(cf, opener):
    usage(cf)
    req = opener.requests[0]
    assert req.full_url == "https://api.cloudflare.com/client/v4/graphql" and req.get_method() == "POST"
    body = json.loads(req.data)
    assert body["variables"] == {"a": ACCOUNT}
    assert 'date_geq:"2026-12-23",date_leq:"2026-12-29"' in body["query"]
    assert "FROM" not in body["query"] and "exceededMemoryErrors" in body["query"] and "memoryUsageBytes" in body["query"]
    assert ACCOUNT not in body["query"]


@pytest.mark.parametrize(
    "answer,status,error",
    [
        (lambda req: FakeResp(401, {"errors": [{"message": "x"}]}), 502, "cloudflare_auth"),
        (lambda req: FakeResp(403, {}), 502, "cloudflare_auth"),
        (lambda req: FakeResp(200, {"data": None, "errors": [{"message": "no such field"}]}), 502, "cloudflare_error"),
        (lambda req: FakeResp(200, {"data": {"viewer": {"accounts": []}}}), 502, "cloudflare_account"),
        (lambda req: FakeResp(429, {}), 502, "cloudflare_rate_limited"),
        (lambda req: FakeResp(200, b"<html>"), 502, "bad_upstream_response"),
        (lambda req: urllib.error.URLError("down"), 502, "upstream_unreachable"),
        (lambda req: TimeoutError(), 504, "upstream_timeout"),
    ],
)
def test_usage_failures(cf, opener, answer, status, error):
    opener.answer = answer
    r = usage(cf)
    assert r.status == status and r.json["error"] == error
    assert r.headers["x-dashboard-error"] == "1"


def test_cache_and_refresh(cf, opener, clock):
    first = usage(cf).json
    assert usage(cf).json == first and len(opener.requests) == 1
    clock.now += server.CLOUDFLARE_CACHE_SECONDS - 1
    usage(cf)
    assert len(opener.requests) == 1
    usage(cf, refresh=True)
    assert len(opener.requests) == 2
    clock.now += server.CLOUDFLARE_CACHE_SECONDS
    refreshed = usage(cf).json
    assert len(opener.requests) == 3 and refreshed["fetchedAt"] != first["fetchedAt"]


def test_failures_are_not_cached(cf, opener):
    opener.answer = lambda req: FakeResp(403, {})
    assert usage(cf).status == 502
    opener.answer = FakeOpener().answer
    assert usage(cf).status == 200


def test_changing_settings_clears_the_cache(make_dashboard, opener, clock):
    d = make_dashboard({}, clock)
    d.login()
    d.call("PUT", "/api/settings/cloudflare", {"accountId": ACCOUNT, "token": CF_TOKEN})
    usage(d)
    d.call("PUT", "/api/settings/cloudflare", {"token": "N" * 40})
    usage(d)
    assert len(opener.requests) == 2 and opener.requests[1].get_header("Authorization") == "Bearer " + "N" * 40


@pytest.mark.parametrize("query", ["?refresh=2", "?refresh=", "?x=1", "?refresh=1&refresh=1", "?refresh=1&x=1", "?refresh=01", "?refresh=true"])
def test_unexpected_query_is_refused(cf, opener, query):
    assert cf.call("GET", "/api/cloudflare/usage" + query).status == 403
    assert opener.requests == []


def test_token_and_account_never_leave_the_dashboard(make_dashboard, opener, clock, caplog):
    d = make_dashboard({}, clock)
    d.login()
    caplog.set_level(logging.DEBUG, logger="dashboard")
    responses = [
        d.call("GET", "/api/settings"),
        d.call("PUT", "/api/settings/cloudflare", {"accountId": ACCOUNT, "token": CF_TOKEN}),
        d.call("GET", "/api/settings"),
        d.call("POST", "/api/settings/cloudflare/test"),
        usage(d),
        usage(d, refresh=True),
    ]
    for answer in (lambda req: FakeResp(403, {"errors": [{"message": ACCOUNT + CF_TOKEN}]}), lambda req: FakeResp(200, {"errors": [{"message": ACCOUNT}]}),
                   lambda req: urllib.error.URLError(ACCOUNT + CF_TOKEN)):
        opener.answer = answer
        responses += [usage(d, refresh=True), d.call("POST", "/api/settings/cloudflare/test")]
    for r in responses:
        text = r.body.decode() + json.dumps(r.headers)
        assert CF_TOKEN not in text and ACCOUNT not in text
    assert CF_TOKEN not in caplog.text and ACCOUNT not in caplog.text


def test_namespace_ids_are_not_exposed(cf):
    text = usage(cf).body.decode()
    assert NAMESPACE_A not in text and NAMESPACE_B not in text and "namespaceId" not in text
