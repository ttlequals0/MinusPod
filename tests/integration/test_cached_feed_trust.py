"""A publisher's URLs inside a cached feed never decide the server's base address, key state or any re-keying."""
import re
from datetime import timedelta
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from utils.time import utc_now, utc_now_iso

bootstrap('cached_feed_trust_', secret_key='cached-feed-trust-secret', passphrase='cached-feed-trust-passphrase')

import culvert_urls  # noqa: E402
import database  # noqa: E402
import main_app.feeds as feeds_mod  # noqa: E402
import main_app.routes as routes_mod  # noqa: E402
from api import limiter  # noqa: E402
from config import PROCESSING_MODE_COLUMN_UPDATES  # noqa: E402
from main_app import app, db as app_db  # noqa: E402
from media_address import MediaLinks, move_file_links  # noqa: E402
from rss_parser import RSS_RENDER_VERSION, extract_cached_base_url  # noqa: E402

BASE = 'https://your-server.example.com:8000'
GLOBAL_KEY = 'e' * 64
FAKE_KEY = 'a' * 64
SLUG = 'example-podcast'
EP = 'a1b2c3d4e5f6'
NESTED_OWN = f'https://tracker.example.net/redirect?u={BASE}/episodes/{SLUG}/{EP}.mp3?key={FAKE_KEY}'
PATH_SHAPED = f'https://cdn.example.com/episodes/{SLUG}/{EP}.mp3?key={FAKE_KEY}'
URL = re.compile(r'https?://[^\s"\'<>\]]+')
RFC822 = '%a, %d %b %Y %H:%M:%S +0000'

pytestmark = pytest.mark.usefixtures('no_feed_fetch')


def _rss(enclosure, item_link='https://example.com/ep', description='plain'):
    when = (utc_now() - timedelta(hours=1)).strftime(RFC822)
    return (
        '<?xml version="1.0"?><rss version="2.0"><channel><title>Show</title><link>https://example.com/show</link>'
        '<description>d</description>'
        f'<item><title>Ep</title><guid>g1</guid><link>{item_link}</link><pubDate>{when}</pubDate>'
        f'<description><![CDATA[{description}]]></description>'
        f'<enclosure url="{enclosure.replace("&", "&amp;")}" length="5" type="audio/mpeg"/></item></channel></rss>')


@pytest.fixture
def db(preserve_setting):
    database.Database._instance = app_db
    for key in ('base_url', 'feed_auth_enabled', 'feed_auth_key', 'app_password'):
        preserve_setting(key)
    app_db.set_setting('base_url', BASE, is_default=False)
    app_db.set_setting('feed_auth_enabled', 'true', is_default=False)
    app_db.set_setting('feed_auth_key', GLOBAL_KEY, is_default=False)
    app_db.set_setting('app_password', '')
    conn = app_db.get_connection()
    conn.execute('DELETE FROM device_tokens')
    conn.execute('DELETE FROM auth_failures')
    conn.commit()
    if app_db.get_podcast_row(SLUG):
        app_db.delete_podcast(SLUG)
    app_db.create_podcast(SLUG, f'https://example.com/{SLUG}.xml', 'Show')
    app_db.upsert_episode(SLUG, EP, title='Ep', original_url='https://cdn.example.com/x.mp3', status='discovered')
    feeds_mod.invalidate_feed_cache()
    app.config['TESTING'] = True
    limiter.enabled = False
    yield app_db
    limiter.enabled = True
    limiter.reset()
    app_db.delete_podcast(SLUG)
    feeds_mod.invalidate_feed_cache()


def _render(db, body, *, direct):
    db.update_podcast(SLUG, **PROCESSING_MODE_COLUMN_UPDATES['direct' if direct else 'standard'],
                      last_checked_at=utc_now_iso())
    podcast = db.get_podcast_by_slug(SLUG)
    feeds_mod._render_and_save_served_rss(SLUG, body, feeds_mod.rss_parser.parse_feed(body, source=SLUG), podcast)
    db.update_podcast(SLUG, last_checked_at=utc_now_iso())
    feeds_mod.invalidate_feed_cache()
    return routes_mod.storage.get_rss(SLUG)


def _keys(db):
    return {
        'global': GLOBAL_KEY,
        'subscriber': db.create_feed_subscriber_key(SLUG, 'Phone')['token'],
        'device': issue_device(db, db.first_profile_id(), 'phone')['feed_key'],
    }


def _assert_no_key_leaves(body, key):
    for url in URL.findall(body.replace('&amp;', '&')):
        if key in url or GLOBAL_KEY in url:
            assert url.startswith(BASE + '/'), f'a key left the server in {url}'


def _serve_all(client, db):
    served = {}
    for kind, key in _keys(db).items():
        response = client.get(f'/{SLUG}?key={key}')
        assert response.status_code == 200, (kind, response.status_code)
        served[kind] = (key, response.get_data(as_text=True))
    return served


HOSTILE = [('path-shaped', PATH_SHAPED), ('nested-own-base', NESTED_OWN)]


@pytest.mark.parametrize('name,enclosure', HOSTILE, ids=[n for n, _ in HOSTILE])
def test_a_direct_feeds_publisher_enclosure_cannot_steer_the_base_or_collect_a_key(db, name, enclosure):
    with app.test_client() as client:
        cached = _render(db, _rss(enclosure), direct=True)
        for kind, (key, body) in _serve_all(client, db).items():
            _assert_no_key_leaves(body, key)
            assert enclosure.replace('&', '&amp;') in body or enclosure in body, kind
        assert extract_cached_base_url(cached) == BASE


@pytest.mark.parametrize('name,nested', HOSTILE, ids=[n for n, _ in HOSTILE])
def test_a_standard_feeds_links_and_description_cannot_collect_a_key(db, name, nested):
    body = _rss('https://cdn.example.com/audio/ep.mp3', item_link=nested,
                description=f'<a href="{nested}">listen</a> {nested}')
    with app.test_client() as client:
        cached = _render(db, body, direct=False)
        for kind, (key, served) in _serve_all(client, db).items():
            _assert_no_key_leaves(served, key)
            ours = [u for u in URL.findall(served.replace('&amp;', '&')) if u.startswith(f'{BASE}/episodes/{SLUG}/')]
            assert ours and all(f'key={key}' in u for u in ours), kind
        assert extract_cached_base_url(cached) == BASE


def test_a_hostile_link_cannot_move_the_served_address(db):
    body = _rss('https://cdn.example.com/audio/ep.mp3', item_link=NESTED_OWN)
    with app.test_client() as client, patch('main_app.routes.served_base_url', return_value='https://other.example.org'):
        _render(db, body, direct=False)
        served = client.get(f'/{SLUG}?key={GLOBAL_KEY}').get_data(as_text=True)
    assert 'tracker.example.net/redirect?u=' + BASE in served.replace('&amp;', '&')
    assert 'https://other.example.org/episodes/' in served


@pytest.mark.parametrize('name,nested', HOSTILE, ids=[n for n, _ in HOSTILE])
def test_the_media_address_move_leaves_nested_urls_alone(db, name, nested):
    rss = (f'<rss><channel><link>{nested}</link><item>'
           f'<enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3" type="audio/mpeg" />'
           f'<description><![CDATA[<a href="{nested}">x</a>]]></description></item></channel></rss>')
    moved = move_file_links(rss, BASE, MediaLinks('https://media.example.org', True), {})
    assert f'<link>{nested}</link>' in moved
    assert f'<a href="{nested}">' in moved
    assert f'url="https://media.example.org/episodes/{SLUG}/{EP}.mp3"' in moved


@pytest.mark.parametrize('name,nested', HOSTILE, ids=[n for n, _ in HOSTILE])
def test_the_culvert_rewrite_leaves_nested_urls_alone(db, name, nested):
    rss = (f'<rss><channel><link>{nested}</link><item>'
           f'<enclosure url="{BASE}/episodes/{SLUG}/{EP}.mp3?key={GLOBAL_KEY}" type="audio/mpeg" />'
           f'<description><![CDATA[<a href="{nested}">x</a>]]></description></item></channel></rss>')
    address = culvert_urls.RemoteAddress('https://relay.example.org', 't' * 16, 'abcdef')
    with app.app_context():
        out = culvert_urls.rewrite_feed_links(rss, BASE, address)
    assert f'<link>{nested}</link>' in out
    assert f'<a href="{nested}">' in out
    assert f'url="{BASE}/episodes' not in out


def test_the_marker_states_the_render_base_and_key_state(db):
    with_key = _render(db, _rss('https://cdn.example.com/a.mp3'), direct=False)
    assert f'minuspod-rss-render-version:{RSS_RENDER_VERSION}' in with_key
    assert extract_cached_base_url(with_key) == BASE
    assert GLOBAL_KEY not in re.search(r'<!-- minuspod-rss-render:[^>]*-->', with_key).group(0)


def test_a_relayed_copy_does_not_carry_the_local_address_marker(db):
    from rss_parser import strip_render_marker
    cached = _render(db, _rss('https://cdn.example.com/a.mp3'), direct=False)
    assert BASE in cached and BASE not in strip_render_marker(cached).split('<channel>')[0]


def test_a_cached_feed_without_the_marker_is_rendered_again(db):
    _render(db, _rss('https://cdn.example.com/a.mp3'), direct=False)
    cached = routes_mod.storage.get_rss(SLUG)
    stripped = re.sub(r'<!-- minuspod-rss-render:[^>]*-->\n?', '', cached)
    routes_mod.storage.save_rss(SLUG, stripped)
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
        client.get(f'/{SLUG}?key={GLOBAL_KEY}')
    refresh.assert_called_once()


# --- a mismatch that cannot heal never fetches once per request ---------------------------

def _stale_base_cache(db, direct):
    cached = _render(db, _rss('https://cdn.example.com/a.mp3'), direct=direct)
    routes_mod.storage.save_rss(SLUG, cached.replace(f'base={BASE.replace("-", "%2D")}', 'base=https://old.example.org'))
    feeds_mod.invalidate_feed_cache()


@pytest.mark.parametrize('direct', [True, False], ids=['direct', 'standard'])
def test_a_mismatch_that_cannot_heal_fetches_at_most_once_in_the_hold_window(db, direct):
    _stale_base_cache(db, direct)
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
        for _ in range(10):
            assert client.get(f'/{SLUG}?key={GLOBAL_KEY}').status_code == 200
            db.update_podcast(SLUG, last_refresh_attempt_at=utc_now_iso())
    assert refresh.call_count <= 1


def test_a_feed_in_step_with_its_marker_never_fetches(db):
    _render(db, _rss('https://cdn.example.com/a.mp3'), direct=True)
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
        for _ in range(10):
            assert client.get(f'/{SLUG}?key={GLOBAL_KEY}').status_code == 200
    refresh.assert_not_called()


def test_a_real_base_change_still_heals_on_the_first_request(db):
    _stale_base_cache(db, False)
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
        client.get(f'/{SLUG}?key={GLOBAL_KEY}')
    assert refresh.call_count == 1 and refresh.call_args.kwargs['force'] is True


def test_a_failing_refresh_under_a_hold_is_not_retried(db):
    _stale_base_cache(db, False)
    db.update_podcast(SLUG, retry_after_until=(utc_now() + timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ'))
    with app.test_client() as client, patch('main_app.feeds.refresh_rss_feed') as refresh:
        for _ in range(5):
            client.get(f'/{SLUG}?key={GLOBAL_KEY}')
    refresh.assert_not_called()
