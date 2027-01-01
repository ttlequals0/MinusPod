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
from utils.feed_listener import CULVERT_KEY, FEED_LISTENER_KEY, FeedListenerMiddleware  # noqa: E402
from utils.feed_port import parse_feed_port  # noqa: E402
from utils.session_defaults import _default_session_cookie_secure  # noqa: E402

FEED_PORT = 8010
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
