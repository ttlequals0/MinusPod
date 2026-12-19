"""served_base_url: links follow the address the request used, only when the Mac app vouches for it."""
import re
from datetime import timedelta
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap
from tests.socket_helpers import FakeSocket

_test_data_dir = bootstrap('served_base_url_test_', secret_key='served-base-url-secret')

import base_url
import database
from api.feeds import _public_feed_url
from main_app import app, db as app_db
import main_app.feeds as feeds_mod
import main_app.routes as routes_mod
from rss_parser import RSS_RENDER_VERSION
from utils.time import ISO_FORMAT, utc_now

LOCAL_NAME = 'example-mac.local'
CANONICAL = f'http://{LOCAL_NAME}:8000'
IP_BASE = 'http://192.0.2.10:8000'
KEY = 'c' * 64
SLUG = 'example-podcast'


def _sock(addr='192.0.2.10', port=8000):
    return {'gunicorn.socket': FakeSocket((addr, port))}


@pytest.fixture(autouse=True)
def _app_env(monkeypatch):
    monkeypatch.delenv('BASE_URL', raising=False)
    monkeypatch.setenv('MINUSPOD_APP_BASE_URL', CANONICAL)
    monkeypatch.setenv('MINUSPOD_APP_LOCAL_NAME', LOCAL_NAME)
    base_url._warned_app_values.clear()
    prev = database.Database._instance
    database.Database._instance = app_db
    app_db.set_setting('base_url', '')
    yield
    app_db.set_setting('base_url', '')
    app_db.set_setting('feed_auth_enabled', 'false', is_default=False)
    app_db.set_setting('feed_auth_key', '', is_default=False)
    database.Database._instance = prev


def _served(host, environ=None, db=None):
    with app.test_request_context('/', headers={'Host': host}, environ_overrides=environ or {}):
        return base_url.served_base_url(db or app_db)


def test_no_request_context_is_canonical():
    assert base_url.served_base_url(app_db) == CANONICAL


@pytest.mark.parametrize('host,environ,expected', [
    ('192.0.2.10:8000', _sock(), IP_BASE),
    ('192.0.2.10:8000', _sock('::ffff:192.0.2.10'), IP_BASE),
    ('[2001:db8::1]:8000', _sock('2001:db8::1'), 'http://[2001:db8::1]:8000'),
    ('Example-Mac.Local:8000', {}, CANONICAL),
    ('localhost:8000', {}, 'http://localhost:8000'),
    ('127.0.0.1:8000', {}, 'http://127.0.0.1:8000'),
    ('evil.example:8000', _sock(), CANONICAL),
    ('192.0.2.99:8000', _sock(), CANONICAL),
    ('192.0.2.10:8000', {}, CANONICAL),
    ('192.0.2.10:8000', {'gunicorn.socket': FakeSocket('/run/app.sock')}, CANONICAL),
    ('192.0.2.10:9000', _sock(), CANONICAL),
    ('192.0.2.10', _sock(), CANONICAL),
    (f'{LOCAL_NAME}:9000', {}, CANONICAL),
    (f'{LOCAL_NAME}:bad', {}, CANONICAL),
])
def test_host_is_accepted_only_when_vouched(host, environ, expected):
    assert _served(host, environ) == expected


def test_local_name_unset_or_blank_vouches_for_nothing(monkeypatch):
    monkeypatch.setenv('MINUSPOD_APP_LOCAL_NAME', '  ')
    assert _served(f'{LOCAL_NAME}:8000') == CANONICAL
    monkeypatch.delenv('MINUSPOD_APP_LOCAL_NAME')
    assert _served(f'{LOCAL_NAME}:8000') == CANONICAL


def test_default_port_matches_when_app_url_has_none(monkeypatch):
    monkeypatch.setenv('MINUSPOD_APP_BASE_URL', f'http://{LOCAL_NAME}')
    assert _served('192.0.2.10', _sock('192.0.2.10', 80)) == 'http://192.0.2.10:80'


def test_url_prefix_is_kept(monkeypatch):
    monkeypatch.setattr(base_url.config, 'URL_PREFIX', '/minuspod')
    monkeypatch.setenv('MINUSPOD_APP_BASE_URL', f'{CANONICAL}/minuspod')
    assert _served('192.0.2.10:8000', _sock()) == f'{IP_BASE}/minuspod'


def test_env_base_url_ignores_the_host(monkeypatch):
    monkeypatch.setenv('BASE_URL', 'https://pods.example.com')
    assert _served('192.0.2.10:8000', _sock()) == 'https://pods.example.com'


def test_saved_address_ignores_the_host():
    app_db.set_setting('base_url', 'http://saved.example:8000')
    assert _served('192.0.2.10:8000', _sock()) == 'http://saved.example:8000'


# ---- route level ----

def _cached_rss(base, key=None):
    q = f'?key={key}' if key else ''
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->
<rss version="2.0"><channel><title>T</title>
<image><url>{base}/{SLUG}/cover-minuspod.jpg{q}</url></image>
<item><enclosure url="{base}/episodes/{SLUG}/abcdefabcdef.mp3{q}" type="audio/mpeg" /></item>
</channel></rss>"""


@pytest.fixture
def client():
    app_db.set_setting('app_password', '')
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def feed():
    if not app_db.get_podcast_by_slug(SLUG):
        app_db.create_podcast(SLUG, 'https://example.com/feed.xml', 'Example Podcast')
    app_db.update_podcast(SLUG, last_checked_at=(utc_now() - timedelta(minutes=1)).strftime(ISO_FORMAT))
    routes_mod.storage.save_rss(SLUG, _cached_rss(CANONICAL))
    feeds_mod.invalidate_feed_cache()
    yield
    app_db.delete_podcast(SLUG)
    feeds_mod.invalidate_feed_cache()


def _get(client, path, host, environ=None):
    with patch.object(routes_mod, '_kick_background_refresh') as kick, \
         patch.object(feeds_mod, 'refresh_rss_feed') as refresh:
        response = client.get(path, headers={'Host': host}, environ_overrides=environ or {})
    refresh.assert_not_called()
    kick.assert_not_called()
    return response


def _prefixes(response):
    return set(re.findall(r'(http://[^/"<]+)/', response.get_data(as_text=True)))


def test_feed_by_ip_has_every_link_on_the_ip(client, feed):
    response = _get(client, f'/{SLUG}', '192.0.2.10:8000', _sock())
    assert response.status_code == 200
    assert _prefixes(response) == {IP_BASE}


def test_feed_without_episodes_has_its_cover_link_on_the_ip(client, feed):
    no_items = re.sub(r'<item>.*</item>\n', '', _cached_rss(CANONICAL))
    assert 'enclosure' not in no_items
    routes_mod.storage.save_rss(SLUG, no_items)
    response = _get(client, f'/{SLUG}', '192.0.2.10:8000', _sock())
    assert response.status_code == 200
    assert _prefixes(response) == {IP_BASE}


def test_feed_by_name_then_ip_then_name_never_refreshes_or_rewrites_the_cache(client, feed):
    by_name = _get(client, f'/{SLUG}', f'{LOCAL_NAME}:8000')
    by_ip = _get(client, f'/{SLUG}', '192.0.2.10:8000', _sock())
    again = _get(client, f'/{SLUG}', f'{LOCAL_NAME}:8000')
    assert _prefixes(by_name) == {CANONICAL}
    assert _prefixes(by_ip) == {IP_BASE}
    assert by_name.headers['ETag'] != by_ip.headers['ETag']
    assert by_name.headers['ETag'] == again.headers['ETag']
    assert routes_mod.storage.get_rss(SLUG) == _cached_rss(CANONICAL)


@pytest.mark.parametrize('host,environ', [
    ('evil.example:8000', _sock()),
    ('192.0.2.99:8000', _sock()),
    ('192.0.2.10:9000', _sock()),
])
def test_unvouched_host_gets_the_canonical_feed(client, feed, host, environ):
    assert _prefixes(_get(client, f'/{SLUG}', host, environ)) == {CANONICAL}


def test_saved_address_feed_ignores_the_host(client, feed):
    app_db.set_setting('base_url', CANONICAL)
    assert _prefixes(_get(client, f'/{SLUG}', '192.0.2.10:8000', _sock())) == {CANONICAL}


def test_scoped_subscriber_key_is_swapped_into_a_mirrored_feed(client, feed):
    app_db.set_setting('feed_auth_enabled', 'true', is_default=False)
    app_db.set_setting('feed_auth_key', KEY, is_default=False)
    routes_mod.storage.save_rss(SLUG, _cached_rss(CANONICAL, KEY))
    scoped = app_db.create_feed_subscriber_key(SLUG, 'Phone')['token']
    response = _get(client, f'/{SLUG}?key={scoped}', '192.0.2.10:8000', _sock())
    xml = response.get_data(as_text=True)
    assert response.status_code == 200
    assert _prefixes(response) == {IP_BASE}
    assert f'/episodes/{SLUG}/abcdefabcdef.mp3?key={scoped}' in xml
    assert KEY not in xml


def test_chapters_json_images_follow_the_served_address(client, feed):
    episode_id = 'a1b2c3d4e5f6'
    app_db.upsert_episode(SLUG, episode_id, status='processed', processed_file='processed.mp3')
    image = f'/episodes/{SLUG}/{episode_id}/chapter-images/' + 'a' * 64 + '.png'
    routes_mod.storage.save_chapters_json(SLUG, episode_id, {
        'version': '1.2.0', 'chapters': [{'startTime': 0, 'title': 'Topic', 'img': image}]})
    try:
        by_ip = client.get(f'/episodes/{SLUG}/{episode_id}/chapters.json',
                           headers={'Host': '192.0.2.10:8000'}, environ_overrides=_sock())
        evil = client.get(f'/episodes/{SLUG}/{episode_id}/chapters.json',
                          headers={'Host': 'evil.example:8000'}, environ_overrides=_sock())
    finally:
        app_db.delete_episode_rows(SLUG, [episode_id], routes_mod.storage)
    assert by_ip.get_json(force=True)['chapters'][0]['img'] == f'{IP_BASE}{image}'
    assert evil.get_json(force=True)['chapters'][0]['img'] == f'{CANONICAL}{image}'


def test_opml_url_route_follows_the_served_address(client, feed):
    app_db.set_setting('feed_auth_enabled', 'true', is_default=False)
    app_db.set_setting('feed_auth_key', KEY, is_default=False)
    by_ip = client.get(f'/opml/modified.opml?key={KEY}',
                       headers={'Host': '192.0.2.10:8000'}, environ_overrides=_sock())
    evil = client.get(f'/opml/modified.opml?key={KEY}',
                      headers={'Host': 'evil.example:8000'}, environ_overrides=_sock())
    assert f'{IP_BASE}/{SLUG}?key={KEY}' in by_ip.get_data(as_text=True)
    assert f'{CANONICAL}/{SLUG}?key={KEY}' in evil.get_data(as_text=True)


def test_opml_export_and_settings_links_follow_the_served_address(client, feed):
    app_db.set_setting('feed_auth_enabled', 'true', is_default=False)
    app_db.set_setting('feed_auth_key', KEY, is_default=False)
    kwargs = {'headers': {'Host': '192.0.2.10:8000'}, 'environ_overrides': _sock()}
    export = client.get('/api/v1/feeds/export-opml?mode=modified', **kwargs)
    settings = client.get('/api/v1/settings', **kwargs).get_json()
    assert f'{IP_BASE}/{SLUG}' in export.get_data(as_text=True)
    assert settings['opmlModifiedUrl'].startswith(f'{IP_BASE}/opml/modified.opml')
    assert settings['opmlOriginalUrl'].startswith(f'{IP_BASE}/opml/original.opml')
    evil = client.get('/api/v1/settings', headers={'Host': 'evil.example:8000'}, environ_overrides=_sock()).get_json()
    assert evil['opmlModifiedUrl'].startswith(f'{CANONICAL}/opml/modified.opml')


def test_public_feed_url_follows_the_served_address():
    with app.test_request_context('/', headers={'Host': '192.0.2.10:8000'}, environ_overrides=_sock()):
        assert _public_feed_url(SLUG, None) == f'{IP_BASE}/{SLUG}'
    with app.test_request_context('/', headers={'Host': 'evil.example:8000'}, environ_overrides=_sock()):
        assert _public_feed_url(SLUG, None) == f'{CANONICAL}/{SLUG}'


@pytest.mark.parametrize('host', ['localhost:8000', '127.0.0.1:8000'])
def test_allow_loopback_false_refuses_loopback_hosts(host):
    with app.test_request_context('/', headers={'Host': host}, environ_overrides=_sock()):
        assert base_url.served_base_url(app_db) == f'http://{host}'
        assert base_url.served_base_url(app_db, allow_loopback=False) == CANONICAL


def test_allow_loopback_false_still_accepts_the_ip_and_name():
    for host, expected in (('192.0.2.10:8000', IP_BASE), (f'{LOCAL_NAME}:8000', CANONICAL)):
        with app.test_request_context('/', headers={'Host': host}, environ_overrides=_sock()):
            assert base_url.served_base_url(app_db, allow_loopback=False) == expected


def test_ui_feed_links_stay_off_loopback(client, feed):
    app_db.set_setting('feed_auth_enabled', 'true', is_default=False)
    app_db.set_setting('feed_auth_key', KEY, is_default=False)
    settings = client.get('/api/v1/settings', headers={'Host': 'localhost:8000'}, environ_overrides=_sock()).get_json()
    assert settings['opmlModifiedUrl'].startswith(f'{CANONICAL}/opml/modified.opml')
    with app.test_request_context('/', headers={'Host': 'localhost:8000'}, environ_overrides=_sock()):
        assert _public_feed_url(SLUG, None) == f'{CANONICAL}/{SLUG}'
