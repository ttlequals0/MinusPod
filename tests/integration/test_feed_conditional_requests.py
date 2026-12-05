"""Served RSS and OPML send a strong ETag over the returned bytes and answer If-None-Match with 304."""
import re
from datetime import timedelta
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('feed_conditional_test_', secret_key='feed-conditional-secret')

import database
from main_app import app, db as app_db
import main_app.feeds as feeds_mod
import main_app.routes as routes_mod
from rss_parser import RSS_RENDER_VERSION
from utils.time import ISO_FORMAT, utc_now

BASE = 'http://localhost:8000'
KEY = 'c' * 64
SUB_A = 'a' * 64
SUB_B = 'b' * 64
SLUG = 'cond-feed'
ETAG_RE = re.compile(r'^"[0-9a-f]{64}"$')


def _ago(minutes):
    return (utc_now() - timedelta(minutes=minutes)).strftime(ISO_FORMAT)


def _rss(title='Cached Title', key=None):
    q = f'?key={key}' if key else ''
    pad = ' '.join(['filler'] * 200)  # above COMPRESS_MIN_SIZE
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->
<rss version="2.0"><channel><title>{title}</title><description>{pad}</description>
<item><enclosure url="{BASE}/episodes/{SLUG}/abcdefabcdef.mp3{q}" type="audio/mpeg" /></item>
</channel></rss>"""


def _set_auth(enabled):
    app_db.set_setting('feed_auth_enabled', 'true' if enabled else 'false', is_default=False)
    app_db.set_setting('feed_auth_key', KEY if enabled else '', is_default=False)


@pytest.fixture(autouse=True)
def _setup():
    prev = database.Database._instance
    database.Database._instance = app_db
    if not app_db.get_podcast_by_slug(SLUG):
        app_db.create_podcast(SLUG, 'https://example.com/feed.xml', 'Cond Feed')
    app_db.update_podcast(SLUG, last_checked_at=None)
    routes_mod.storage.save_rss(SLUG, _rss())
    feeds_mod.invalidate_feed_cache()
    _set_auth(False)
    yield
    _set_auth(False)
    database.Database._instance = prev


@pytest.fixture
def client():
    app_db.set_setting('app_password', '')
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _get(client, path, **headers):
    with patch.object(routes_mod, '_kick_background_refresh'), \
         patch.object(feeds_mod, 'refresh_rss_feed'):
        return client.get(path, headers=headers)


def test_rss_sends_strong_sha256_etag(client):
    r = _get(client, f'/{SLUG}')
    assert r.status_code == 200
    assert ETAG_RE.match(r.headers['ETag'])
    assert r.headers['Cache-Control'] == 'private, no-cache'
    assert 'Last-Modified' not in r.headers


@pytest.mark.parametrize('gzip', [False, True])
def test_echoed_etag_gets_304(client, gzip):
    enc = {'Accept-Encoding': 'gzip'} if gzip else {}
    first = _get(client, f'/{SLUG}', **enc)
    assert first.headers.get('Content-Encoding') == ('gzip' if gzip else None)
    etag = first.headers['ETag']
    again = _get(client, f'/{SLUG}', **{'If-None-Match': etag}, **enc)
    assert again.status_code == 304
    assert again.get_data() == b''
    assert again.headers['Cache-Control'] == 'private, no-cache'
    assert again.headers['Referrer-Policy'] == 'no-referrer'


def test_compression_suffixes_the_tag_per_representation(client):
    gz = _get(client, f'/{SLUG}', **{'Accept-Encoding': 'gzip'}).headers['ETag']
    plain = _get(client, f'/{SLUG}').headers['ETag']
    assert gz == plain[:-1] + ':gzip"'
    # a gzip tag does not validate the identity representation
    assert _get(client, f'/{SLUG}', **{'If-None-Match': gz}).status_code == 200


def test_stale_etag_gets_full_body(client):
    r = _get(client, f'/{SLUG}', **{'If-None-Match': '"0"'})
    assert r.status_code == 200
    assert 'Cached Title' in r.get_data(as_text=True)


def test_head_has_same_etag_and_no_body(client):
    get = _get(client, f'/{SLUG}')
    with patch.object(routes_mod, '_kick_background_refresh'):
        head = client.head(f'/{SLUG}')
    assert head.status_code == 200
    assert head.headers['ETag'] == get.headers['ETag']
    assert head.get_data() == b''


def test_body_change_changes_etag(client):
    before = _get(client, f'/{SLUG}').headers['ETag']
    routes_mod.storage.save_rss(SLUG, _rss(title='New Title'))
    after = _get(client, f'/{SLUG}', **{'If-None-Match': before})
    assert after.status_code == 200
    assert after.headers['ETag'] != before


def test_personalized_body_gets_its_own_tag(client):
    plain = _get(client, f'/{SLUG}')
    with patch.object(routes_mod, '_personalize_rss_for_subscriber',
                      side_effect=lambda rss: rss.replace('Cached Title', f'{request_key()}')):
        a = _get(client, f'/{SLUG}?key={SUB_A}')
        b = _get(client, f'/{SLUG}?key={SUB_B}')
        a304 = _get(client, f'/{SLUG}?key={SUB_A}', **{'If-None-Match': a.headers['ETag']})
        cross = _get(client, f'/{SLUG}?key={SUB_B}', **{'If-None-Match': a.headers['ETag']})
    assert len({plain.headers['ETag'], a.headers['ETag'], b.headers['ETag']}) == 3
    assert a304.status_code == 304
    assert cross.status_code == 200


def request_key():
    return routes_mod.request.args.get('key')


def test_unauthenticated_request_never_gets_304(client):
    _set_auth(True)
    routes_mod.storage.save_rss(SLUG, _rss(key=KEY))
    ok = _get(client, f'/{SLUG}?key={KEY}')
    etag = ok.headers['ETag']
    for path in (f'/{SLUG}', f'/{SLUG}?key={"d" * 64}'):
        r = _get(client, path, **{'If-None-Match': etag})
        assert r.status_code == 401
        assert 'ETag' not in r.headers


def test_304_still_notes_request_and_kicks_refresh(client):
    etag = _get(client, f'/{SLUG}').headers['ETag']
    app_db.update_podcast(SLUG, last_checked_at=_ago(40))
    with patch.object(routes_mod, '_kick_background_refresh') as kick, \
         patch.object(routes_mod, '_note_feed_request') as note:
        r = client.get(f'/{SLUG}', headers={'If-None-Match': etag})
    assert r.status_code == 304
    note.assert_called_once_with(SLUG)
    kick.assert_called_once()


def test_errors_carry_no_etag(client):
    missing = _get(client, '/no-such-feed')
    assert missing.status_code == 404
    assert 'ETag' not in missing.headers
    routes_mod.storage.save_rss(SLUG, '')
    with patch.object(routes_mod.storage, 'get_rss', return_value=None), \
         patch.object(feeds_mod, 'refresh_rss_feed'):
        r = client.get(f'/{SLUG}')
    assert r.status_code == 503
    assert 'ETag' not in r.headers


def test_opml_etag_and_304(client):
    _set_auth(True)
    for gzip in (False, True):
        enc = {'Accept-Encoding': 'gzip'} if gzip else {}
        r = client.get(f'/opml/modified.opml?key={KEY}', headers=enc)
        assert r.status_code == 200
        etag = r.headers['ETag']
        assert re.match(r'^"[0-9a-f]{64}(:gzip)?"$', etag)
        again = client.get(f'/opml/modified.opml?key={KEY}',
                           headers={'If-None-Match': etag, **enc})
        assert again.status_code == 304
        assert again.get_data() == b''
        assert again.headers['Cache-Control'] == 'private, no-cache'


def test_opml_errors_carry_no_etag(client):
    _set_auth(True)
    r = client.get('/opml/modified.opml', headers={'If-None-Match': '"x"'})
    assert r.status_code == 401
    assert 'ETag' not in r.headers
    _set_auth(False)
    assert client.get('/opml/modified.opml').status_code == 404
