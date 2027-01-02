"""Feed-only listener: port parsing, outermost middleware, route gate and cookie Secure flag."""
import re

import pytest
from werkzeug.middleware.proxy_fix import ProxyFix

from tests.app_bootstrap import bootstrap
from tests.socket_helpers import FakeSocket

bootstrap('feed_listener_test_')

from api.auth_state import session_cookie_secure  # noqa: E402
from main_app import app  # noqa: E402
from main_app.routes import FEED_LISTENER_ENDPOINTS, PUBLIC_FEED_ENDPOINTS  # noqa: E402
from utils.feed_listener import CLIENT_PORT_KEY, CULVERT_KEY, FEED_LISTENER_KEY, FeedListenerMiddleware  # noqa: E402
from utils.feed_port import parse_client_port, parse_feed_port  # noqa: E402
from utils.session_defaults import _default_session_cookie_secure  # noqa: E402

FEED_PORT = 8010
CLIENT_PORT = 8020
MAIN_PORT = 8000


def _probe(environ):
    seen = {}

    def inner(env, start_response):
        seen.update(env)
        return []

    FeedListenerMiddleware(inner, FEED_PORT)(environ, lambda *a: None)
    return seen[FEED_LISTENER_KEY]


@pytest.mark.parametrize('raw,expected', [(None, None), ('', None), ('  ', None), ('8010', 8010), (' 65535 ', 65535)])
def test_parse_valid(raw, expected):
    assert parse_feed_port(raw) == expected


@pytest.mark.parametrize('raw', ['abc', '0', '65536', '-1', '80.5'])
def test_parse_invalid(raw):
    with pytest.raises(ValueError, match='MINUSPOD_FEED_PORT'):
        parse_feed_port(raw)


def test_parse_rejects_main_port():
    with pytest.raises(ValueError, match='differ'):
        parse_feed_port('8000', main_port=8000)


@pytest.mark.parametrize('environ,expected', [
    ({'gunicorn.socket': FakeSocket(('0.0.0.0', FEED_PORT)), 'SERVER_PORT': str(MAIN_PORT)}, True),
    ({'gunicorn.socket': FakeSocket(('::', MAIN_PORT, 0, 0)), 'SERVER_PORT': str(FEED_PORT)}, False),
    ({'gunicorn.socket': FakeSocket('/run/app.sock'), 'SERVER_PORT': str(FEED_PORT)}, False),
    ({'SERVER_PORT': str(FEED_PORT)}, True),
    ({'SERVER_PORT': 'bad'}, False),
    ({}, False),
    ({FEED_LISTENER_KEY: True, 'SERVER_PORT': str(MAIN_PORT)}, False),
    ({FEED_LISTENER_KEY: False, 'SERVER_PORT': str(FEED_PORT)}, True),
    ({CULVERT_KEY: True, 'SERVER_PORT': str(MAIN_PORT)}, True),
    ({CULVERT_KEY: 'yes', 'SERVER_PORT': str(MAIN_PORT)}, False),
])
def test_feed_listener_flag_from_port_source(environ, expected):
    assert _probe(environ) is expected


def test_host_header_and_forwarded_host_cannot_change_the_port():
    seen = {}

    def inner(env, start_response):
        seen['port'] = env['SERVER_PORT']
        seen['flag'] = env[FEED_LISTENER_KEY]
        return []

    wrapped = FeedListenerMiddleware(ProxyFix(inner, x_host=1), FEED_PORT)
    environ = {
        'gunicorn.socket': FakeSocket(('0.0.0.0', FEED_PORT)), 'SERVER_PORT': str(FEED_PORT),
        'HTTP_HOST': f'x:{MAIN_PORT}', 'HTTP_X_FORWARDED_HOST': f'x:{MAIN_PORT}',
    }
    wrapped(environ, lambda *a: None)
    assert seen == {'port': str(MAIN_PORT), 'flag': True}


@pytest.fixture
def feed_client(monkeypatch):
    monkeypatch.setattr(app, 'wsgi_app', FeedListenerMiddleware(app.wsgi_app, FEED_PORT))
    return app.test_client()


def _base(port):
    return {'gunicorn.socket': FakeSocket(('0.0.0.0', port)), 'SERVER_PORT': str(port)}


def _url(rule):
    return re.sub(r'<[^>]+>', 'x', rule.rule)


def _assert_bare_404(resp):
    assert resp.status_code == 404
    assert resp.get_data() == b''
    assert resp.headers.getlist('Set-Cookie') == []


def test_allowlist_is_exactly_the_feed_endpoints():
    assert FEED_LISTENER_ENDPOINTS == {
        'serve_rss', 'serve_episode', 'serve_transcript_vtt', 'serve_chapters_json',
        'serve_chapter_image', 'serve_episode_artwork', 'serve_minuspod_cover',
        'api.get_artwork',
    }
    assert FEED_LISTENER_ENDPOINTS <= set(app.view_functions)
    assert FEED_LISTENER_ENDPOINTS - {'api.get_artwork'} <= PUBLIC_FEED_ENDPOINTS


def test_client_endpoints_are_never_allowlisted():
    client_endpoints = {rule.endpoint for rule in app.url_map.iter_rules() if rule.endpoint.startswith('client.')}
    assert client_endpoints >= {'client.ping', 'client.pair_claim', 'client.me'}
    assert not client_endpoints & FEED_LISTENER_ENDPOINTS


def test_every_rule_is_blocked_unless_allowlisted_get_head(feed_client):
    checked = 0
    for rule in app.url_map.iter_rules():
        url = _url(rule)
        for method in ('GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE'):
            allowed = method in ('GET', 'HEAD') and rule.endpoint in FEED_LISTENER_ENDPOINTS
            if method not in rule.methods and not allowed:
                continue
            if not allowed:
                _assert_bare_404(feed_client.open(url, method=method, environ_base=_base(FEED_PORT)))
                checked += 1
    assert checked > 50


@pytest.mark.parametrize('method,path', [
    ('GET', '/ui/'), ('GET', '/ui'), ('GET', '/'), ('POST', '/api/v1/auth/login'),
    ('GET', '/api/v1/health'), ('GET', '/health'), ('GET', '/api/v1/client/ping'), ('GET', '/api/v1/client/me'),
    ('POST', '/api/v1/client/pair/claim'), ('GET', '/api/v1/client/capabilities'), ('POST', '/api/v1/feeds/x/artwork'),
    ('GET', '/api/v1/client/feeds/x/episodes/a1b2c3d4e5f6/original.mp3'), ('GET', '/api/v1/client/events'),
    ('GET', '/opml/modified.opml'), ('GET', '/opml/original.opml?key=' + 'e' * 64),
    ('GET', '/static/ui/index.html'), ('GET', '/no/such/path'), ('GET', '/favicon.ico'),
    ('GET', '/api/v1/feeds/x/episodes/not-a-valid-id'),
    ('GET', '/api/v1/feeds/BAD SLUG!/episodes'),
])
def test_blocked_paths_are_bare_404_on_feed_port(feed_client, method, path):
    _assert_bare_404(feed_client.open(path, method=method, environ_base=_base(FEED_PORT)))


def test_normal_port_is_unaffected(feed_client):
    assert feed_client.get('/api/v1/health', environ_base=_base(MAIN_PORT)).status_code == 200
    assert feed_client.get('/health', environ_base=_base(MAIN_PORT)).status_code == 200
    assert feed_client.get('/ui', environ_base=_base(MAIN_PORT)).status_code in (301, 302, 308)


def test_feed_endpoint_reaches_the_view(feed_client):
    resp = feed_client.get('/api/v1/feeds/no-such-feed/artwork', environ_base=_base(FEED_PORT))
    assert resp.status_code == 404
    assert resp.is_json


def _secure(monkeypatch, feed_port, explicit, base_url, https):
    for name, value in (('MINUSPOD_FEED_PORT', feed_port), ('SESSION_COOKIE_SECURE', explicit), ('BASE_URL', base_url)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    configured = _default_session_cookie_secure()
    scheme = 'https' if https else 'http'
    with app.test_request_context('/api/v1/auth/login', base_url=f'{scheme}://example.com'):
        return session_cookie_secure(configured)


@pytest.mark.parametrize('explicit', [None, 'auto'])
@pytest.mark.parametrize('base_url', [None, 'https://feeds.example.com', 'http://your-server:8000'])
@pytest.mark.parametrize('https', [True, False])
def test_feed_port_makes_secure_follow_the_request(monkeypatch, explicit, base_url, https):
    assert _secure(monkeypatch, '8010', explicit, base_url, https) is https


@pytest.mark.parametrize('base_url', [None, 'https://feeds.example.com', 'http://your-server:8000'])
@pytest.mark.parametrize('https', [True, False])
@pytest.mark.parametrize('feed_port', [None, '8010'])
def test_explicit_value_always_wins(monkeypatch, feed_port, base_url, https):
    assert _secure(monkeypatch, feed_port, 'true', base_url, https) is True
    assert _secure(monkeypatch, feed_port, 'false', base_url, https) is False


@pytest.mark.parametrize('base_url,https,expected', [
    ('https://example.com', False, True),
    ('http://your-server:8000', False, False),
    ('http://your-server:8000', True, False),
])
def test_without_feed_port_env_base_url_still_decides(monkeypatch, base_url, https, expected):
    assert _secure(monkeypatch, None, None, base_url, https) is expected


def test_empty_feed_port_counts_as_off(monkeypatch):
    assert _secure(monkeypatch, '', None, 'http://your-server:8000', True) is False


# ---- client port ----

def _flags(environ, feed=FEED_PORT, client=CLIENT_PORT):
    seen = {}

    def inner(env, start_response):
        seen.update(env)
        return []

    FeedListenerMiddleware(inner, feed, client)(environ, lambda *a: None)
    return seen[FEED_LISTENER_KEY], seen[CLIENT_PORT_KEY]


@pytest.mark.parametrize('environ,expected', [
    (_base(CLIENT_PORT), (False, True)),
    (_base(FEED_PORT), (True, False)),
    (_base(MAIN_PORT), (False, False)),
    ({CULVERT_KEY: True, 'SERVER_PORT': str(CLIENT_PORT)}, (True, False)),
    ({}, (False, False)),
])
def test_the_client_port_sets_its_own_tag(environ, expected):
    assert _flags(environ) == expected


def test_an_unset_client_port_never_tags_a_request_of_unknown_port():
    assert _flags({}, feed=FEED_PORT, client=None) == (False, False)
    assert _flags({}, feed=None, client=CLIENT_PORT) == (False, False)


@pytest.mark.parametrize('raw,expected', [(None, None), ('', None), (' 8020 ', 8020)])
def test_parse_client_port_valid(raw, expected):
    assert parse_client_port(raw) == expected


@pytest.mark.parametrize('raw', ['abc', '0', '65536', '-1'])
def test_parse_client_port_invalid(raw):
    with pytest.raises(ValueError, match='MINUSPOD_CLIENT_PORT'):
        parse_client_port(raw)


def test_parse_client_port_rejects_the_other_ports():
    with pytest.raises(ValueError, match='MINUSPOD_PORT'):
        parse_client_port('8000', main_port=8000)
    with pytest.raises(ValueError, match='MINUSPOD_FEED_PORT'):
        parse_client_port('8010', main_port=8000, feed_port=8010)


@pytest.fixture
def both_client(monkeypatch):
    monkeypatch.setattr(app, 'wsgi_app', FeedListenerMiddleware(app.wsgi_app, FEED_PORT, CLIENT_PORT))
    return app.test_client()


def _client_rules():
    return [rule for rule in app.url_map.iter_rules() if rule.endpoint.startswith('client.')]


def test_a_client_route_responds_on_the_client_port_for_every_method(both_client):
    rules = _client_rules()
    assert len(rules) >= 7
    for rule in rules:
        for method in rule.methods - {'HEAD', 'OPTIONS'}:
            resp = both_client.open(_url(rule), method=method, environ_base=_base(CLIENT_PORT))
            assert resp.is_json, (rule.rule, method)  # a client answer, never the bare gate 404
            assert resp.headers.getlist('Set-Cookie') == []


def test_ping_works_on_the_client_port(both_client):
    resp = both_client.get('/api/v1/client/ping', environ_base=_base(CLIENT_PORT))
    assert resp.status_code == 200 and set(resp.get_json()) == {'serverId', 'contractVersion', 'pairingAvailable'}


def test_a_feed_route_responds_to_get_on_the_client_port_and_sets_no_cookie(both_client):
    resp = both_client.get('/api/v1/feeds/no-such-feed/artwork', environ_base=_base(CLIENT_PORT))
    assert resp.status_code == 404 and resp.is_json
    assert resp.headers.getlist('Set-Cookie') == []
    assert both_client.get('/no-such-feed', environ_base=_base(CLIENT_PORT)).status_code != 405


@pytest.mark.parametrize('method,path', [
    ('POST', '/api/v1/feeds/x/artwork'), ('PUT', '/api/v1/feeds/x/artwork'), ('DELETE', '/api/v1/feeds/x/artwork'),
    ('POST', '/x/episodes/a1b2c3d4e5f6.mp3'),
])
def test_a_write_to_a_feed_route_is_a_bare_404_on_the_client_port(both_client, method, path):
    _assert_bare_404(both_client.open(path, method=method, environ_base=_base(CLIENT_PORT)))


@pytest.mark.parametrize('method,path', [
    ('GET', '/api/v1/profiles'), ('GET', '/api/v1/settings/client'), ('PUT', '/api/v1/settings/client'),
    ('POST', '/api/v1/auth/login'), ('GET', '/api/v1/auth/status'), ('GET', '/api/v1/feeds'),
    ('GET', '/api/v1/health'), ('GET', '/health'), ('GET', '/ui/'), ('GET', '/ui'), ('GET', '/'),
    ('GET', '/opml/modified.opml'), ('GET', '/static/ui/index.html'), ('GET', '/no/such/path'),
])
def test_the_admin_api_and_the_ui_are_a_bare_404_on_the_client_port(both_client, method, path):
    _assert_bare_404(both_client.open(path, method=method, environ_base=_base(CLIENT_PORT)))


def test_every_non_client_rule_is_blocked_on_the_client_port_unless_an_allowlisted_get_head(both_client):
    checked = 0
    for rule in app.url_map.iter_rules():
        if rule.endpoint.startswith('client.'):
            continue
        for method in rule.methods - {'OPTIONS'}:
            if method in ('GET', 'HEAD') and rule.endpoint in FEED_LISTENER_ENDPOINTS:
                continue
            _assert_bare_404(both_client.open(_url(rule), method=method, environ_base=_base(CLIENT_PORT)))
            checked += 1
    assert checked > 50


def test_the_main_port_serves_client_routes_and_the_admin_api_when_a_client_port_is_on(both_client):
    assert both_client.get('/api/v1/client/ping', environ_base=_base(MAIN_PORT)).status_code == 200
    assert both_client.get('/api/v1/health', environ_base=_base(MAIN_PORT)).status_code == 200


def test_every_client_route_is_a_bare_404_on_the_feed_only_port(both_client):
    for rule in _client_rules():
        for method in rule.methods - {'HEAD', 'OPTIONS'}:
            _assert_bare_404(both_client.open(_url(rule), method=method, environ_base=_base(FEED_PORT)))


def test_every_client_route_is_a_bare_404_through_a_culvert_dispatch(both_client):
    for rule in _client_rules():
        for method in rule.methods - {'HEAD', 'OPTIONS'}:
            environ = {**_base(CLIENT_PORT), CULVERT_KEY: True}
            _assert_bare_404(both_client.open(_url(rule), method=method, environ_base=environ))
