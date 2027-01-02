"""In-process Culvert dispatch: path translation, request isolation, streaming, access log and key rules."""
import gzip
import logging
import threading
from unittest.mock import patch

import pytest
from flask import Response, request

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from utils.episode_paths import episode_relative_path

_test_data_dir = bootstrap('culvert_dispatch_test_', passphrase='culvert-dispatch-pass')

import config  # noqa: E402
import culvert_dispatch as cd  # noqa: E402
from api import limiter  # noqa: E402
from culvert_slug import slug_hash  # noqa: E402
import secrets_crypto  # noqa: E402
from culvert_identity import IDENTITY_KEYS  # noqa: E402
from main_app import app, db, storage  # noqa: E402
from main_app.routes import FEED_LISTENER_ENDPOINTS  # noqa: E402
from base_url import get_base_url  # noqa: E402
from main_app.feed_auth import active_feed_key  # noqa: E402
from rss_parser import RSS_RENDER_VERSION, render_marker  # noqa: E402
from utils.feed_listener import is_culvert_request, is_feed_listener_request  # noqa: E402

SLUG_KEY = 'ab' * 32
KEY = 'c' * 64
IP = '203.0.113.7'
SLUG = 'example-podcast'
OTHER = 'another-show'
EP = 'a1b2c3d4e5f6'
SLUGS = (SLUG, OTHER, 'recents')
RSS = '<?xml version="1.0"?><rss version="2.0"><channel><title>Example</title>' + (
    '<item><title>Episode</title></item>' * 40) + '</channel></rss>'
AUDIO = bytes(range(256)) * 4096  # 1 MiB


def h(slug):
    return slug_hash(SLUG_KEY, slug)


def feed_map():
    return {slug: {'in': f'local://{slug}', 'out': f'/{slug}'} for slug in SLUGS}


def call(path, *, method='GET', query=f'key={KEY}', headers=None, ip=IP, **kwargs):
    return cd.dispatch(app, db, SLUG_KEY, method, path, query, headers or {}, ip, **kwargs)


def body(resp):
    return b''.join(resp)


def assert_bare_404(resp):
    assert resp.status == 404 and body(resp) == b'' and resp.headers == {}


@pytest.fixture(autouse=True)
def world(tmp_path):
    secrets_crypto.reset_cache()
    # The served documents are rewritten from the stored address, so it carries the slug key the calls use.
    db.set_secret(IDENTITY_KEYS[0], 'ee' * 32)
    db.set_secret(IDENTITY_KEYS[1], 'dd' * 32)
    db.set_secret(IDENTITY_KEYS[2], SLUG_KEY)
    db.set_setting('culvert_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', KEY, is_default=False)
    db.set_setting('allow_public_processing', 'true', is_default=False)
    for slug in (SLUG, OTHER):
        db.create_podcast(slug, f'local://{slug}', feed_type='local')
    db.upsert_episode(SLUG, EP, original_url=f'local://{EP}', status='discovered', title='Ep1')
    db.upsert_episode(SLUG, EP, status='processed', processed_version=1,
                      processed_file=episode_relative_path(EP, 1))
    path = storage.get_episode_path(SLUG, EP, version=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(AUDIO)

    def refresh(slug, url, force=False, lock_timeout=None):
        prologue = (f'\n<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->\n'
                    f'{render_marker(get_base_url(), active_feed_key(db))}\n')
        storage.save_rss(slug, RSS.replace('<rss', prologue + '<rss', 1))

    with patch('main_app.routes.get_feed_map', side_effect=feed_map), \
         patch('main_app.feeds.refresh_rss_feed', side_effect=refresh), \
         patch.object(config, 'URL_PREFIX', ''):
        yield
    for slug in (SLUG, OTHER):
        db.delete_podcast(slug)
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    db.set_setting('allow_public_processing', 'true', is_default=False)
    db.set_setting('culvert_enabled', 'false', is_default=False)
    for key in IDENTITY_KEYS:
        db.clear_setting(key)
    secrets_crypto.reset_cache()


# ---- path translation -------------------------------------------------------

EXPECTED_SHAPES = {
    'serve_rss': ['/<slug>'],
    'serve_episode': ['/episodes/<slug>/<episode_id>.mp3', '/episodes/<slug>/<episode_id>-v<int:requested_version>.mp3'],
    'serve_transcript_vtt': ['/episodes/<slug>/<episode_id>.vtt'],
    'serve_chapters_json': ['/episodes/<slug>/<episode_id>/chapters.json'],
    'serve_chapter_image': ['/episodes/<slug>/<episode_id>/chapter-images/<filename>'],
    'serve_episode_artwork': ['/episodes/<slug>/<episode_id>/artwork'],
    'serve_minuspod_cover': [
        '/<slug>/cover-minuspod.jpg', '/<slug>/cover-minuspod-<token>.jpg',
        '/episodes/<slug>/cover-minuspod.jpg', '/episodes/<slug>/cover-minuspod-<token>.jpg'],
    'api.get_artwork': ['/api/v1/feeds/<slug>/artwork'],
}


def test_route_shapes_are_exactly_the_known_ones():
    shapes = {}
    for rule in app.url_map.iter_rules():
        if rule.endpoint in FEED_LISTENER_ENDPOINTS:
            shapes.setdefault(rule.endpoint, []).append(rule.rule)
    assert {k: sorted(v) for k, v in shapes.items()} == {k: sorted(v) for k, v in EXPECTED_SHAPES.items()}
    cd.check_route_shapes(app)


def test_new_allowlisted_endpoint_without_a_slug_fails_loudly():
    with pytest.raises(cd.RouteShapeError, match='serve_ui'):
        cd.check_route_shapes(app, FEED_LISTENER_ENDPOINTS | {'serve_ui'})
    with pytest.raises(cd.RouteShapeError, match='no route'):
        cd.check_route_shapes(app, FEED_LISTENER_ENDPOINTS | {'brand_new_feed_route'})


@pytest.mark.parametrize('remote,local', [
    (f'/{h(SLUG)}', f'/{SLUG}'),
    (f'/episodes/{h(SLUG)}/{EP}.mp3', f'/episodes/{SLUG}/{EP}.mp3'),
    (f'/episodes/{h(SLUG)}/{EP}-v3.mp3', f'/episodes/{SLUG}/{EP}-v3.mp3'),
    (f'/episodes/{h(SLUG)}/{EP}.vtt', f'/episodes/{SLUG}/{EP}.vtt'),
    (f'/episodes/{h(SLUG)}/{EP}/chapters.json', f'/episodes/{SLUG}/{EP}/chapters.json'),
    (f'/episodes/{h(SLUG)}/{EP}/chapter-images/img0.jpg', f'/episodes/{SLUG}/{EP}/chapter-images/img0.jpg'),
    (f'/episodes/{h(SLUG)}/{EP}/artwork', f'/episodes/{SLUG}/{EP}/artwork'),
    (f'/{h(SLUG)}/cover-minuspod.jpg', f'/{SLUG}/cover-minuspod.jpg'),
    (f'/{h(SLUG)}/cover-minuspod-{"d" * 8}-{KEY}.jpg', f'/{SLUG}/cover-minuspod-{"d" * 8}-{KEY}.jpg'),
    (f'/episodes/{h(SLUG)}/cover-minuspod.jpg', f'/episodes/{SLUG}/cover-minuspod.jpg'),
    (f'/episodes/{h(SLUG)}/cover-minuspod-{"d" * 8}.jpg', f'/episodes/{SLUG}/cover-minuspod-{"d" * 8}.jpg'),
    (f'/api/v1/feeds/{h(SLUG)}/artwork', f'/api/v1/feeds/{SLUG}/artwork'),
    ('/recents', '/recents'),
    ('/recents/cover-minuspod.jpg', '/recents/cover-minuspod.jpg'),
    ('/episodes/recents/cover-minuspod-' + 'e' * 8 + '.jpg', '/episodes/recents/cover-minuspod-' + 'e' * 8 + '.jpg'),
])
def test_translation_of_every_route_shape(remote, local):
    assert cd.translate_path(app, db, SLUG_KEY, remote) == local


@pytest.mark.parametrize('remote', [
    f'/{SLUG}', f'/episodes/{SLUG}/{EP}.mp3', f'/api/v1/feeds/{SLUG}/artwork', f'/{SLUG}/cover-minuspod.jpg',
    '/' + '0' * 16, f'/episodes/{"0" * 16}/{EP}.mp3',
    f'/{h("recents")}', '/episodes/recents/' + EP + '.mp3', '/api/v1/feeds/recents/artwork', '/recents/other',
    '/api/v1/feeds', '/api/v1/auth/login', '/api/v1/client/ping', '/api/v1/client/me', '/api/v1/client/events',
    '/api/v1/client/pair/claim', f'/api/v1/client/feeds/{SLUG}/episodes/{EP}/original.mp3', '/ui/', '/health', '/favicon.ico', '/', f'/{h(SLUG)}/',
    f'/{h(SLUG)}/../health', f'/episodes/{h(SLUG)}/{EP}.mp3%0a', 'no-leading-slash', f'/{h(SLUG)}\x00',
])
def test_remote_namespace_serves_hashes_only(remote):
    assert cd.translate_path(app, db, SLUG_KEY, remote) is None
    assert_bare_404(call(remote))


def test_percent_encoded_path_is_decoded_like_a_real_server():
    encoded = f'/episodes/{h(SLUG)}/{EP}%2Emp3'
    assert cd.translate_path(app, db, SLUG_KEY, encoded) == f'/episodes/{SLUG}/{EP}.mp3'


# ---- serving ----------------------------------------------------------------

def test_hashed_feed_and_recents_feed_are_served():
    for path in (f'/{h(SLUG)}', '/recents'):
        resp = call(path)
        assert resp.status == 200 and resp.headers['content-type'].startswith('application/rss+xml')
        assert body(resp).startswith(b'<?xml')


def test_audio_200_range_206_head_and_headers():
    full = call(f'/episodes/{h(SLUG)}/{EP}.mp3', chunk_bytes=65536)
    assert full.status == 200 and body(full) == AUDIO
    assert full.headers['content-type'] == 'audio/mpeg' and full.headers['content-length'] == str(len(AUDIO))
    part = call(f'/episodes/{h(SLUG)}/{EP}.mp3', headers={'Range': 'bytes=10-19'})
    assert part.status == 206 and body(part) == AUDIO[10:20]
    assert part.headers['content-range'] == f'bytes 10-19/{len(AUDIO)}'
    head = call(f'/episodes/{h(SLUG)}/{EP}.mp3', method='HEAD')
    assert head.status == 200 and body(head) == b'' and head.headers['content-length'] == str(len(AUDIO))


def test_conditional_request_gets_304_without_a_body():
    url = f'/episodes/{h(SLUG)}/{EP}.mp3'
    etag = call(url).headers['etag']
    resp = call(url, headers={'If-None-Match': etag})
    assert resp.status == 304 and body(resp) == b''


def test_transcript_chapters_artwork_and_opml():
    storage.save_transcript_vtt(SLUG, EP, 'WEBVTT\n\n')
    storage.save_chapters_json(SLUG, EP, {'version': '1.2.0', 'chapters': [{'startTime': 0, 'title': 'One'}]})
    storage.save_artwork(SLUG, b'\xff\xd8\xff\xe0' + b'0' * 64, 'image/jpeg')
    assert body(call(f'/episodes/{h(SLUG)}/{EP}.vtt')) == b'WEBVTT\n\n'
    assert b'One' in body(call(f'/episodes/{h(SLUG)}/{EP}/chapters.json'))
    art = call(f'/api/v1/feeds/{h(SLUG)}/artwork')
    assert art.status == 200 and art.headers['content-type'] == 'image/jpeg'
    cover = call(f'/{h(SLUG)}/cover-minuspod.jpg')
    assert cover.status == 200 and cover.headers['content-type'] == 'image/jpeg'


def test_gzip_passes_through_once():
    resp = call(f'/{h(SLUG)}', headers={'Accept-Encoding': 'gzip'})
    assert resp.headers['content-encoding'] == 'gzip'
    assert gzip.decompress(body(resp)).startswith(b'<?xml')
    plain = call(f'/{h(SLUG)}')
    assert 'content-encoding' not in plain.headers and body(plain).startswith(b'<?xml')


@pytest.mark.parametrize('method', ['POST', 'PUT', 'DELETE', 'PATCH', 'OPTIONS', 'get', ''])
def test_only_get_and_head(method):
    resp = call(f'/{h(SLUG)}', method=method)
    assert resp.status == 405 and body(resp) == b''


def test_response_headers_are_allowlisted_and_never_set_cookies():
    storage.save_transcript_vtt(SLUG, EP, 'WEBVTT\n\n')
    for path in (f'/{h(SLUG)}', f'/episodes/{h(SLUG)}/{EP}.mp3', f'/episodes/{h(SLUG)}/{EP}.vtt',):
        resp = call(path)
        assert set(resp.headers) <= cd.RESPONSE_HEADERS
        assert 'set-cookie' not in resp.headers and 'vary' not in resp.headers
        body(resp)


# ---- request isolation ------------------------------------------------------

@pytest.fixture
def probe():
    seen = []
    original = app.view_functions['serve_rss']

    def serve_rss(slug):
        seen.append({
            'slug': slug, 'culvert': is_culvert_request(), 'listener': is_feed_listener_request(),
            'remote': request.remote_addr, 'host': request.host, 'scheme': request.scheme,
            'cookie': request.cookies, 'auth': request.headers.get('Authorization'),
            'forwarded': [k for k in request.headers.keys() if 'forward' in k.lower()],
            'ua': request.headers.get('User-Agent'), 'scoped': request.environ.get('minuspod.direct_peer'),
        })
        return Response('ok')

    app.view_functions['serve_rss'] = serve_rss
    yield seen
    app.view_functions['serve_rss'] = original


def test_request_is_flagged_and_relay_supplied_values_are_ignored(probe):
    hostile = {
        'Host': 'evil.example', 'X-Forwarded-For': '198.51.100.9', 'X-Forwarded-Host': 'evil.example',
        'X-Forwarded-Proto': 'http', 'Forwarded': 'for=198.51.100.9', 'Cookie': 'session=abc',
        'Authorization': 'Bearer mp_secret000', 'X-Real-Ip': '198.51.100.9', 'User-Agent': 'ExampleApp/1.0',
    }
    assert call(f'/{h(SLUG)}', headers=hostile).status == 200
    seen = probe[0]
    assert seen['slug'] == SLUG and seen['culvert'] and seen['listener']
    assert seen['remote'] == IP
    assert seen['host'] == 'culvert.invalid' and seen['scheme'] == 'https'
    assert not seen['cookie'] and seen['auth'] is None and seen['forwarded'] == []
    assert seen['ua'] == 'ExampleApp/1.0'


@pytest.mark.parametrize('ip', ['203.0.113.7', '2001:db8::7'])
def test_limiter_key_and_recorded_download_ip_equal_the_given_address(ip):
    hostile = {'X-Forwarded-For': '198.51.100.9'}
    assert call(f'/episodes/{h(SLUG)}/{EP}.mp3', ip=ip, headers=hostile).status == 200
    keys = [str(k) for k in limiter.storage.storage]
    assert any(ip in k for k in keys) and not any('198.51.100.9' in k for k in keys)
    rows = db.list_downloads(page=1, limit=20, sort_by='last_seen_at', sort_dir='desc')['downloads']
    assert ip in {r['clientIp'] for r in rows} and '198.51.100.9' not in {r['clientIp'] for r in rows}


@pytest.mark.parametrize('ip', ['', 'not-an-ip', '203.0.113.7, 198.51.100.9', 'fe80::1%eth0', '203.0.113.7\n', None, 5])
def test_bad_client_ip_is_400(ip):
    resp = call(f'/{h(SLUG)}', ip=ip)
    assert resp.status == 400 and body(resp) == b''


def test_exception_in_app_becomes_500_and_does_not_propagate(caplog):
    with patch.object(app, 'wsgi_app', side_effect=RuntimeError('boom ' + KEY)):
        resp = call(f'/{h(SLUG)}')
    assert resp.status == 500 and body(resp) == b''
    assert KEY not in caplog.text


def test_concurrent_dispatches_do_not_leak_state(probe):
    ips = [f'203.0.113.{n}' for n in range(10, 26)]
    results = {}

    def work(ip):
        for _ in range(3):
            audio = call(f'/episodes/{h(SLUG)}/{EP}.mp3', ip=ip, headers={'Range': 'bytes=0-7'})
            feed = call(f'/{h(SLUG)}', ip=ip)
            results.setdefault(ip, []).append((audio.status, body(audio), feed.status, body(feed)))

    threads = [threading.Thread(target=work, args=(ip,)) for ip in ips]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert all(r == (206, AUDIO[:8], 200, b'ok') for ip in ips for r in results[ip])
    assert sorted(s['remote'] for s in probe) == sorted(ip for ip in ips for _ in range(3))
    rows = db.list_downloads(page=1, limit=100, sort_by='last_seen_at', sort_dir='desc')['downloads']
    assert set(ips) <= {r['clientIp'] for r in rows}


# ---- URL prefix -------------------------------------------------------------

def test_url_prefix_is_applied_like_a_local_request():
    with patch.object(config, 'URL_PREFIX', '/pods'):
        resp = call(f'/episodes/{h(SLUG)}/{EP}.mp3', headers={'Range': 'bytes=0-3'})
        feed = call(f'/{h(SLUG)}')
        assert call('/ui/').status == 404
    assert resp.status == 206 and body(resp) == AUDIO[:4]
    assert feed.status == 200


def test_url_prefix_equal_to_a_slug_still_routes():
    with patch.object(config, 'URL_PREFIX', f'/{SLUG}'):
        assert call(f'/{h(SLUG)}').status == 200


# ---- streaming --------------------------------------------------------------

def test_large_file_streams_in_capped_chunks_without_buffering():
    resp = call(f'/episodes/{h(SLUG)}/{EP}.mp3', chunk_bytes=50000)
    sizes = [len(c) for c in resp]
    assert max(sizes) <= 50000 and sum(sizes) == len(AUDIO) and len(sizes) >= len(AUDIO) // 50000


def test_oversized_pieces_are_split_to_the_cap():
    class Piece:
        def __call__(self, environ, start_response):
            start_response('200 OK', [('Content-Type', 'application/octet-stream')])
            return [b'x' * 1000, b'', b'y' * 10]

    with patch.object(app, 'wsgi_app', Piece()):
        sizes = [len(c) for c in call(f'/{h(SLUG)}', chunk_bytes=300)]
    assert sizes == [300, 300, 300, 100, 10]


def test_close_mid_stream_releases_the_underlying_iterable():
    closed = []
    real = app.wsgi_app

    class Spy:
        def __init__(self, inner):
            self.inner = inner

        def __iter__(self):
            return iter(self.inner)

        def close(self):
            closed.append(1)
            self.inner.close()

    with patch.object(app, 'wsgi_app', lambda e, s: Spy(real(e, s))):
        resp = call(f'/episodes/{h(SLUG)}/{EP}.mp3', chunk_bytes=1024)
        stream = iter(resp)
        assert len(next(stream)) == 1024
        resp.close()
        resp.close()
        assert closed == [1] and list(stream) == []


def test_exhausting_and_never_iterating_both_release():
    closed = []

    class App:
        def __call__(self, environ, start_response):
            start_response('200 OK', [])
            return Closing()

    class Closing:
        def __iter__(self):
            return iter([b'abc'])

        def close(self):
            closed.append(1)

    with patch.object(app, 'wsgi_app', App()):
        assert body(call(f'/{h(SLUG)}')) == b'abc'
        call(f'/{h(SLUG)}').close()
    assert closed == [1, 1]


def test_generator_app_that_starts_its_response_lazily():
    def lazy(environ, start_response):
        start_response('200 OK', [('Content-Type', 'text/plain')])
        yield b'late'

    with patch.object(app, 'wsgi_app', lazy):
        resp = call(f'/{h(SLUG)}')
    assert resp.status == 200 and body(resp) == b'late'


# ---- access log -------------------------------------------------------------

def test_access_line_redacts_credentials_before_truncation(caplog):
    caplog.set_level(logging.INFO, logger='gunicorn.access')
    body(call('/' + 'x' * 480 + KEY, headers={'user-agent': 'x' * 170 + KEY}))
    lines = [r.getMessage() for r in caplog.records if r.name == 'gunicorn.access']
    assert len(lines) == 1
    assert KEY[:20] not in lines[0]
    assert lines[0].count('[redacted-feed-key]') == 2


def test_one_access_line_per_request_with_ip_and_no_key(caplog):
    caplog.set_level(logging.INFO, logger='gunicorn.access')
    cover = f'/{h(SLUG)}/cover-minuspod-{"d" * 8}-{KEY}.jpg'
    for path in (f'/episodes/{h(SLUG)}/{EP}.mp3', cover, '/api/v1/feeds'):
        body(call(path, headers={'User-Agent': 'ExampleApp/1.0'}))
    lines = [r.getMessage() for r in caplog.records if r.name == 'gunicorn.access']
    assert len(lines) == 3
    assert lines[0].startswith(f'{IP} - - [') and f'"GET /episodes/{SLUG}/{EP}.mp3 HTTP/1.1" 200 {len(AUDIO)} "-" ' \
                                                  '"ExampleApp/1.0" culvert' in lines[0]
    assert KEY not in caplog.text and 'key=' not in caplog.text and h(SLUG) not in lines[0]
    assert '[redacted-feed-key]' in lines[1] and f'/{SLUG}/cover-minuspod-' in lines[1]


def test_access_line_neutralises_log_injection(caplog):
    caplog.set_level(logging.INFO, logger='gunicorn.access')
    body(call(f'/{h(SLUG)}', headers={'User-Agent': 'x"\r\nFORGED 200'}))
    (line,) = [r.getMessage() for r in caplog.records if r.name == 'gunicorn.access']
    assert '\n' not in line and '\r' not in line and line.count('"') == 6


# ---- feed keys through Culvert ---------------------------------------------

ROUTE_URLS = {
    'feed': lambda: f'/{h(SLUG)}',
    'audio': lambda: f'/episodes/{h(SLUG)}/{EP}.mp3',
    'vtt': lambda: f'/episodes/{h(SLUG)}/{EP}.vtt',
    'chapters': lambda: f'/episodes/{h(SLUG)}/{EP}/chapters.json',
    'episode_art': lambda: f'/episodes/{h(SLUG)}/{EP}/artwork',
    'cover': lambda: f'/{h(SLUG)}/cover-minuspod.jpg',
    'artwork': lambda: f'/api/v1/feeds/{h(SLUG)}/artwork',
}


def _keys():
    return {'none': '', 'bad': 'f' * 64, 'global': KEY, 'scoped': db.create_feed_subscriber_key(SLUG, 'Phone')['token']}


def _set_settings(auth, public):
    db.set_setting('feed_auth_enabled', 'true' if auth else 'false', is_default=False)
    db.set_setting('allow_public_processing', 'true' if public else 'false', is_default=False)


@pytest.mark.parametrize('route', sorted(ROUTE_URLS))
@pytest.mark.parametrize('auth', [True, False])
@pytest.mark.parametrize('public', [True, False])
def test_culvert_request_without_a_valid_key_is_refused(route, auth, public):
    _set_settings(auth, public)
    for name in ('none', 'bad'):
        query = f'key={_keys()[name]}' if name == 'bad' else ''
        resp = call(ROUTE_URLS[route](), query=query)
        assert resp.status == 401
        body(resp)


@pytest.mark.parametrize('public', [True, False])
@pytest.mark.parametrize('auth', [True, False])
def test_keyless_culvert_audio_never_starts_processing(auth, public):
    _set_settings(auth, public)
    db.upsert_episode(OTHER, EP, original_url=f'local://{EP}', status='discovered', title='Ep2')
    with patch('main_app.processing.start_background_processing', return_value=(True, 'started')) as start, \
         patch('main_app.routes.db.upsert_episode_for_processing') as queue:
        resp = call(f'/episodes/{h(OTHER)}/{EP}.mp3', query='')
        body(resp)
    assert resp.status == 401
    start.assert_not_called()
    queue.assert_not_called()


@pytest.mark.parametrize('public', [True, False])
def test_valid_global_and_scoped_keys_work_through_culvert(public):
    _set_settings(True, public)
    scoped = _keys()['scoped']
    for token in (KEY, scoped):
        assert call(f'/{h(SLUG)}', query=f'key={token}').status == 200
        assert call(f'/episodes/{h(SLUG)}/{EP}.mp3', query=f'key={token}', headers={'Range': 'bytes=0-1'}).status == 206
    assert call(f'/{h(OTHER)}', query=f'key={scoped}').status == 401


def _device_key():
    db.get_connection().execute("DELETE FROM device_tokens")
    db.get_connection().commit()
    return issue_device(db, db.list_profiles()[0]['id'], 'phone-1')


@pytest.mark.parametrize('auth', [True, False])
def test_device_key_works_through_culvert_and_is_personalised(auth):
    _set_settings(auth, True)
    issued = _device_key()
    key = issued['feed_key']
    assert call(f'/{h(SLUG)}', query=f'key={key}').status == 200
    assert call(f'/{h(OTHER)}', query=f'key={key}').status == 200
    assert call(f'/episodes/{h(SLUG)}/{EP}.mp3', query=f'key={key}', headers={'Range': 'bytes=0-1'}).status == 206
    db.revoke_device(issued['profile_id'], 'phone-1')
    assert call(f'/{h(SLUG)}', query=f'key={key}').status == 401


def test_culvert_device_key_rejected_when_wrong():
    _set_settings(True, True)
    key_id = _device_key()['feed_key'].split('.')[0]
    assert call(f'/{h(SLUG)}', query=f'key={key_id}.{"0" * 64}').status == 401


def test_culvert_with_feed_auth_off_still_needs_a_stored_valid_key():
    _set_settings(False, True)
    db.set_setting('feed_auth_key', '', is_default=False)
    assert call(f'/{h(SLUG)}', query=f'key={KEY}').status == 401
    db.set_setting('feed_auth_key', KEY, is_default=False)
    assert call(f'/{h(SLUG)}', query=f'key={KEY}').status == 200
    assert call(f'/{h(SLUG)}', query='').status == 401


@pytest.mark.parametrize('public', [True, False])
@pytest.mark.parametrize('auth', [True, False])
@pytest.mark.parametrize('name', ['none', 'bad', 'global', 'scoped'])
def test_local_requests_are_unchanged(auth, public, name):
    _set_settings(auth, public)
    token = _keys()[name]
    query = f'?key={token}' if token else ''
    with app.test_client() as client:
        feed = client.get(f'/{SLUG}{query}')
        audio = client.get(f'/episodes/{SLUG}/{EP}.mp3{query}')
    valid = name in ('global', 'scoped')
    expected = 200 if (not auth or valid) else 401
    assert feed.status_code == expected
    assert audio.status_code == expected


def test_close_during_a_blocked_generator_body_closes_it_once_without_errors(caplog):
    release, entered, closed = threading.Event(), threading.Event(), []

    def body():
        try:
            entered.set()
            release.wait(5)
            yield b'late'
        finally:
            closed.append(1)

    caplog.set_level(logging.DEBUG, logger='podcast.culvert')
    resp = cd.DispatchResponse(200, source=(it := body()), iterable=it)
    out = []
    reader = threading.Thread(target=lambda: out.extend(resp))
    reader.start()
    assert entered.wait(5)
    closer = threading.Thread(target=resp.close)
    closer.start()
    release.set()
    closer.join(5)
    reader.join(5)
    assert not reader.is_alive() and not closer.is_alive()
    assert closed == [1]
    assert 'failed' not in caplog.text
