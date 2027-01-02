"""Device feed keys: accepted on every feed route, personalised into the feed, revoked with the device."""
import io
import json
import logging
import re

import pytest
from PIL import Image
from werkzeug.security import generate_password_hash

from tests.app_bootstrap import bootstrap
from tests.integration.openapi_conformance import assert_response_conforms
from tests.client_helpers import issue_device, profile_by_username
from tests.socket_helpers import FakeSocket
from utils.episode_paths import episode_relative_path

_test_data_dir = bootstrap('device_feed_keys_test_', secret_key='device-feed-keys-test-secret')

import config_transfer
import database
import database.device_tokens as device_tokens
import secrets_crypto
from api import limiter
from main_app import app, db as app_db
import main_app.feeds as feeds_mod
import main_app.routes as routes_mod
from rss_parser import RSS_RENDER_VERSION, render_marker
from utils.feed_listener import FeedListenerMiddleware

GLOBAL_KEY = 'e' * 64
OTHER_KEY = 'f' * 64
BASE = 'http://localhost:8000'
FEEDS = {'device-feed-a': 'abcdefabcdef', 'device-feed-b': 'fedcbafedcba'}
AUDIO = b'ID3' + bytes(range(256)) * 16
FEED_PORT = 8010
CLIENT_PORT = 8020

pytestmark = pytest.mark.usefixtures('no_feed_fetch')


def _png(color=(255, 255, 255)) -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (300, 300), color).save(buf, 'PNG')
    return buf.getvalue()


def _cached_rss(slug, episode_id):
    k = f'?key={GLOBAL_KEY}'
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->
{render_marker(BASE, GLOBAL_KEY)}
<rss version="2.0"><channel><title>T</title>
<image><url>{BASE}/{slug}/cover-minuspod-deadbeef-{GLOBAL_KEY}.jpg</url></image>
<item><enclosure url="{BASE}/episodes/{slug}/{episode_id}.mp3{k}" type="audio/mpeg" />
<podcast:transcript url="{BASE}/episodes/{slug}/{episode_id}.vtt{k}" type="text/vtt" />
<podcast:chapters url="{BASE}/episodes/{slug}/{episode_id}/chapters.json{k}" type="application/json+chapters" />
<itunes:image href="{BASE}/episodes/{slug}/{episode_id}/artwork{k}" /></item>
</channel></rss>"""


def _set_auth(db, enabled):
    db.set_setting('feed_auth_enabled', 'true' if enabled else 'false', is_default=False)
    db.set_setting('feed_auth_key', GLOBAL_KEY, is_default=False)


@pytest.fixture(autouse=True)
def _bind_db_singleton():
    prev = database.Database._instance
    database.Database._instance = app_db
    limiter.enabled = False
    yield
    limiter.enabled = True
    _set_auth(app_db, False)
    app_db.set_setting('app_password', '')
    database.Database._instance = prev


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def db():
    conn = app_db.get_connection()
    conn.execute("DELETE FROM device_tokens")
    conn.execute("DELETE FROM pairing_codes")
    conn.execute("DELETE FROM auth_failures")
    conn.commit()
    return app_db


@pytest.fixture
def feeds(db):
    """Two feeds, each with a processed episode and every asset a key can fetch."""
    for slug, episode_id in FEEDS.items():
        if not db.get_podcast_by_slug(slug):
            db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
        db.upsert_episode(slug, episode_id, original_url=f'local://{episode_id}', status='discovered', title='Ep')
        db.upsert_episode(slug, episode_id, status='processed', processed_version=1,
                          processed_file=episode_relative_path(episode_id, 1))
        path = routes_mod.storage.get_episode_path(slug, episode_id, version=1)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(AUDIO)
        routes_mod.storage.save_transcript_vtt(slug, episode_id, 'WEBVTT\n\n')
        image = routes_mod.storage.save_chapter_image(slug, episode_id, _png((1, 2, 3)))
        routes_mod.storage.save_chapters_json(slug, episode_id, {
            'version': '1.2.0', 'chapters': [{'startTime': 0, 'title': 'One', 'img': image}]})
        routes_mod.storage.save_episode_artwork(slug, episode_id, _png(), 'image/png')
        routes_mod.storage.save_artwork(slug, _png(), 'image/png', 'https://example.com/a.png')
        routes_mod.storage.save_rss(slug, _cached_rss(slug, episode_id))
    feeds_mod.invalidate_feed_cache()
    yield
    for slug in FEEDS:
        db.delete_podcast(slug)
    feeds_mod.invalidate_feed_cache()


@pytest.fixture
def owner(db):
    return profile_by_username(db, 'owner')


@pytest.fixture
def device(db, owner):
    return issue_device(db, owner['id'], 'phone-1', name='Example Phone')


def _asset_paths(slug, episode_id, image):
    return [
        f'/{slug}',
        f'/episodes/{slug}/{episode_id}.mp3',
        f'/episodes/{slug}/{episode_id}.vtt',
        f'/episodes/{slug}/{episode_id}/chapters.json',
        f'/episodes/{slug}/{episode_id}/chapter-images/{image}',
        f'/episodes/{slug}/{episode_id}/artwork',
        f'/{slug}/cover-minuspod.jpg',
    ]


def _chapter_image_name(slug, episode_id):
    chapters = routes_mod.storage.get_chapters_json(slug, episode_id)
    return chapters['chapters'][0]['img'].rsplit('/', 1)[1]


# --- accepted on every route and every feed ---------------------------------

def test_device_key_fetches_every_asset_of_two_feeds(client, db, feeds, device):
    _set_auth(db, True)
    key = device['feed_key']
    for slug, episode_id in FEEDS.items():
        for path in _asset_paths(slug, episode_id, _chapter_image_name(slug, episode_id)):
            resp = client.get(f'{path}?key={key}')
            assert resp.status_code == 200, path
            assert client.head(f'{path}?key={key}').status_code == 200, path
    audio = client.get(f'/episodes/device-feed-a/{FEEDS["device-feed-a"]}.mp3?key={key}')
    assert audio.get_data() == AUDIO


def test_device_key_works_on_recents_and_local_feeds(client, db, feeds, device):
    _set_auth(db, True)
    db.create_podcast('recents', 'recents://', 'Recents', feed_type='recents')
    routes_mod.storage.save_rss('recents', _cached_rss('recents', 'abcdefabcdef'))
    feeds_mod.invalidate_feed_cache()
    try:
        assert client.get(f'/recents?key={device["feed_key"]}').status_code == 200
        db.create_podcast('device-local', 'local://device-local', feed_type='local')
        routes_mod.storage.save_rss('device-local', _cached_rss('device-local', 'abcdefabcdef'))
        feeds_mod.invalidate_feed_cache()
        assert client.get(f'/device-local?key={device["feed_key"]}').status_code == 200
    finally:
        db.delete_podcast('recents')
        db.delete_podcast('device-local')
        feeds_mod.invalidate_feed_cache()


def test_wrong_and_missing_keys_are_still_refused(client, db, feeds, device):
    _set_auth(db, True)
    key_id = device['feed_key'].split('.')[0]
    for key in (None, OTHER_KEY, f'{key_id}.{"0" * 64}', f'{"0" * 16}.{"0" * 64}'):
        suffix = f'?key={key}' if key else ''
        assert client.get(f'/device-feed-a{suffix}').status_code == 401


def test_global_and_subscriber_keys_behave_as_before(client, db, feeds):
    _set_auth(db, True)
    subscriber = db.create_feed_subscriber_key('device-feed-a', 'Phone')['token']
    assert client.get(f'/device-feed-a?key={GLOBAL_KEY}').status_code == 200
    assert client.get(f'/device-feed-a?key={subscriber}').status_code == 200
    assert client.get(f'/device-feed-b?key={subscriber}').status_code == 401
    assert 'feed_device' not in _g_after(client, f'/device-feed-a?key={subscriber}')


def _g_after(client, path):
    seen = {}

    def grab(response):
        from flask import g
        seen.update({k: getattr(g, k) for k in ('feed_device', 'feed_profile_id', 'subscriber_key_id') if hasattr(g, k)})
        return response

    app.after_request_funcs.setdefault(None, []).append(grab)
    try:
        client.get(path)
    finally:
        app.after_request_funcs[None].remove(grab)
    return seen


def test_a_device_match_sets_the_device_and_profile_on_g(client, db, feeds, device, owner):
    _set_auth(db, True)
    seen = _g_after(client, f'/device-feed-a?key={device["feed_key"]}')
    assert seen['feed_device']['id'] == device['id']
    assert seen['feed_profile_id'] == owner['id']
    assert 'subscriber_key_id' not in seen


def test_a_device_key_stamps_last_seen(client, db, feeds, device):
    _set_auth(db, True)
    assert db.get_connection().execute("SELECT last_seen_at FROM device_tokens").fetchone()[0] is None
    client.get(f'/device-feed-a?key={device["feed_key"]}')
    assert db.get_connection().execute("SELECT last_seen_at FROM device_tokens").fetchone()[0] is not None


# --- personalisation ---------------------------------------------------------

def test_feed_xml_carries_the_device_key_in_every_link_and_never_the_global_key(client, db, feeds, device):
    _set_auth(db, True)
    key = device['feed_key']
    for slug, episode_id in FEEDS.items():
        xml = client.get(f'/{slug}?key={key}').get_data(as_text=True)
        assert GLOBAL_KEY not in xml
        links = re.findall(rf'{re.escape(BASE)}/[^"\s<]*', xml)
        assert len(links) == 5
        for link in links:
            assert link.endswith(f'?key={key}'), link
        assert f'{BASE}/{slug}/cover-minuspod-deadbeef.jpg?key={key}' in xml
        assert f'/episodes/{slug}/{episode_id}/artwork?key={key}' in xml


def test_recents_xml_carries_the_device_key(client, db, feeds, device):
    _set_auth(db, True)
    db.create_podcast('recents', 'recents://', 'Recents', feed_type='recents')
    routes_mod.storage.save_rss('recents', _cached_rss('device-feed-a', 'abcdefabcdef').replace(
        f'{BASE}/device-feed-a/cover', f'{BASE}/recents/cover'))
    feeds_mod.invalidate_feed_cache()
    try:
        xml = client.get(f'/recents?key={device["feed_key"]}').get_data(as_text=True)
        assert GLOBAL_KEY not in xml
        assert xml.count(f'?key={device["feed_key"]}') == 5
    finally:
        db.delete_podcast('recents')
        feeds_mod.invalidate_feed_cache()


def test_chapter_image_links_carry_the_device_key(client, db, feeds, device):
    _set_auth(db, True)
    slug, episode_id = 'device-feed-a', FEEDS['device-feed-a']
    body = client.get(f'/episodes/{slug}/{episode_id}/chapters.json?key={device["feed_key"]}').get_data(as_text=True)
    assert f'/chapter-images/{_chapter_image_name(slug, episode_id)}?key={device["feed_key"]}' in body


def test_a_leftover_global_key_aborts_with_503(client, db, feeds, device):
    _set_auth(db, True)
    slug = 'device-feed-a'
    routes_mod.storage.save_rss(slug, _cached_rss(slug, FEEDS[slug]).replace(
        '</channel>', f'<link>{BASE}/other-path?key={GLOBAL_KEY}</link></channel>'))
    feeds_mod.invalidate_feed_cache()
    assert client.get(f'/{slug}?key={device["feed_key"]}').status_code == 503


# --- revocation --------------------------------------------------------------

def test_a_revoked_device_key_is_refused_like_a_wrong_key(client, db, feeds, device, owner):
    _set_auth(db, True)
    path = '/device-feed-a'
    assert client.get(f'{path}?key={device["feed_key"]}').status_code == 200
    wrong = client.get(f'{path}?key={OTHER_KEY}')
    assert db.revoke_device(owner['id'], 'phone-1')['removed'] == 1
    revoked = client.get(f'{path}?key={device["feed_key"]}')
    assert (revoked.status_code, revoked.get_data()) == (wrong.status_code, wrong.get_data()) == (401, wrong.get_data())
    assert client.get(f'/episodes/device-feed-b/{FEEDS["device-feed-b"]}.mp3?key={device["feed_key"]}').status_code == 401


def test_failed_feed_keys_never_count_toward_a_lockout(client, db, feeds, device, owner):
    _set_auth(db, True)
    subscriber = db.create_feed_subscriber_key('device-feed-a', 'Phone')['token']
    db.revoke_feed_subscriber_key('device-feed-a', subscriber.split('.')[0])
    db.revoke_device(owner['id'], 'phone-1')
    for key in (device['feed_key'], subscriber, OTHER_KEY) * 15:
        assert client.get(f'/device-feed-a?key={key}').status_code == 401
    assert db.get_connection().execute("SELECT COUNT(*) FROM auth_failures").fetchone()[0] == 0
    assert client.get(f'/device-feed-a?key={GLOBAL_KEY}').status_code == 200


def test_removing_a_device_with_its_paired_devices_revokes_all_their_keys(client, db, feeds, owner):
    _set_auth(db, True)
    root = issue_device(db, owner['id'], 'root', name='Root')
    child = issue_device(db, owner['id'], 'child', name='Child', paired_by='root')
    other = issue_device(db, owner['id'], 'other', name='Other')
    db.revoke_device(owner['id'], 'root', with_paired=True)
    assert client.get(f'/device-feed-a?key={root["feed_key"]}').status_code == 401
    assert client.get(f'/device-feed-a?key={child["feed_key"]}').status_code == 401
    assert client.get(f'/device-feed-a?key={other["feed_key"]}').status_code == 200


def test_removing_one_device_leaves_another_key_working(client, db, feeds, device, owner):
    _set_auth(db, True)
    other = issue_device(db, owner['id'], 'phone-2', name='Other Phone')
    db.revoke_device(owner['id'], 'phone-1')
    assert client.get(f'/device-feed-a?key={other["feed_key"]}').status_code == 200


def test_repairing_the_same_device_id_invalidates_the_old_key(client, db, feeds, device, owner):
    _set_auth(db, True)
    again = issue_device(db, owner['id'], 'phone-1', name='Example Phone')
    assert again['feed_key'] != device['feed_key']
    assert client.get(f'/device-feed-a?key={device["feed_key"]}').status_code == 401
    assert client.get(f'/device-feed-a?key={again["feed_key"]}').status_code == 200


# --- feed authentication disabled --------------------------------------------

def test_with_auth_off_no_key_is_needed_and_a_valid_key_attributes(client, db, feeds, device, owner):
    _set_auth(db, False)
    assert client.get('/device-feed-a').status_code == 200
    assert _g_after(client, '/device-feed-a') == {}
    seen = _g_after(client, f'/device-feed-a?key={device["feed_key"]}')
    assert seen['feed_device']['id'] == device['id'] and seen['feed_profile_id'] == owner['id']


def test_with_auth_off_a_bad_or_revoked_key_is_ignored(client, db, feeds, device, owner):
    _set_auth(db, False)
    db.revoke_device(owner['id'], 'phone-1')
    for key in (device['feed_key'], OTHER_KEY, f'{"0" * 16}.{"0" * 64}', 'garbage'):
        assert client.get(f'/device-feed-a?key={key}').status_code == 200
        assert _g_after(client, f'/device-feed-a?key={key}') == {}


# --- ports -------------------------------------------------------------------

def _base(port):
    return {'gunicorn.socket': FakeSocket(('0.0.0.0', port)), 'SERVER_PORT': str(port)}


@pytest.mark.parametrize('port,wrap', [
    (FEED_PORT, lambda a: FeedListenerMiddleware(a, FEED_PORT)),
    (CLIENT_PORT, lambda a: FeedListenerMiddleware(a, None, CLIENT_PORT)),
])
def test_device_key_on_the_feed_and_client_ports(monkeypatch, client, db, feeds, device, port, wrap):
    _set_auth(db, True)
    monkeypatch.setattr(app, 'wsgi_app', wrap(app.wsgi_app))
    c = app.test_client()
    key = device['feed_key']
    resp = c.get(f'/device-feed-a?key={key}', environ_base=_base(port))
    assert resp.status_code == 200 and key in resp.get_data(as_text=True)
    path = f'/episodes/device-feed-a/{FEEDS["device-feed-a"]}.mp3?key={key}'
    assert c.get(path, environ_base=_base(port)).status_code == 200
    assert c.get(f'/device-feed-a?key={OTHER_KEY}', environ_base=_base(port)).status_code == 401


# --- a device key is not an API credential -----------------------------------

def test_a_device_key_cannot_authenticate_to_the_admin_or_client_api(client, db, feeds, device):
    db.set_setting('app_password', generate_password_hash('correct-password-123456', method='scrypt'))
    key = device['feed_key']
    for headers in ({'Authorization': f'Bearer {key}'}, {}):
        assert client.get(f'/api/v1/feeds?key={key}', headers=headers).status_code == 401
    assert client.get('/api/v1/client/me', headers={'Authorization': f'Bearer {key}'}).status_code == 401
    assert client.get(f'/api/v1/client/me?key={key}').status_code == 401


# --- downloads ---------------------------------------------------------------

def test_a_device_download_is_recorded_against_the_device(client, db, feeds, device):
    _set_auth(db, True)
    slug, episode_id = 'device-feed-a', FEEDS['device-feed-a']
    assert client.get(f'/episodes/{slug}/{episode_id}.mp3?key={device["feed_key"]}').status_code == 200
    row = db.get_connection().execute(
        "SELECT device_id, subscriber_key_id FROM episode_downloads WHERE episode_id = ?", (episode_id,)).fetchone()
    assert (row['device_id'], row['subscriber_key_id']) == (device['id'], None)
    shown = db.list_downloads(1, 10, 'last_seen_at', 'desc', podcast_slug=slug)['downloads'][0]
    assert shown['device'] == {'id': device['id'], 'name': 'Example Phone', 'profileUsername': 'owner'}
    response = client.get('/api/v1/history/downloads')
    assert_response_conforms('get', '/history/downloads', response)
    assert response.get_json()['downloads'][0]['device']['name'] == 'Example Phone'


def test_global_and_subscriber_downloads_have_no_device(client, db, feeds):
    _set_auth(db, True)
    slug, episode_id = 'device-feed-b', FEEDS['device-feed-b']
    assert client.get(f'/episodes/{slug}/{episode_id}.mp3?key={GLOBAL_KEY}').status_code == 200
    shown = db.list_downloads(1, 10, 'last_seen_at', 'desc', podcast_slug=slug)['downloads'][0]
    assert shown['device'] is None


# --- logs --------------------------------------------------------------------

def test_the_device_key_never_reaches_the_logs(client, db, feeds, device, owner, caplog):
    _set_auth(db, True)
    key = device['feed_key']
    secret = key.split('.')[1]
    slug, episode_id = 'device-feed-a', FEEDS['device-feed-a']
    with caplog.at_level(logging.DEBUG):
        client.get(f'/{slug}?key={key}')
        client.get(f'/episodes/{slug}/{episode_id}.mp3?key={key}')
        client.get(f'/{slug}?key={key.split(".")[0]}.{"0" * 64}')
        db.revoke_device(owner['id'], 'phone-1')
        client.get(f'/{slug}?key={key}')
    assert caplog.text
    assert secret not in caplog.text and key not in caplog.text


# --- keyed links in the client answers ---------------------------------------

CLIENT_BASE = '/api/v1/client'


@pytest.fixture
def keyed(monkeypatch, db):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'device-link-passphrase')
    secrets_crypto.reset_cache()
    yield
    secrets_crypto.reset_cache()


def _playback(client, device, slug='device-feed-a'):
    response = client.get(f'{CLIENT_BASE}/feeds/{slug}/episodes/{FEEDS[slug]}/playback',
                          headers={'Authorization': f'Bearer {device["token"]}'})
    assert response.status_code == 200
    return response.get_json()['playback']


def _path(url):
    return '/' + url.split('//', 1)[1].split('/', 1)[1]


def test_client_links_are_fetchable_as_given_and_each_device_has_its_own_key(client, db, feeds, keyed, owner):
    _set_auth(db, True)
    phone = issue_device(db, owner['id'], 'phone-1')
    tablet = issue_device(db, owner['id'], 'tablet-1')
    answers = {}
    for name, device in (('phone', phone), ('tablet', tablet)):
        playback = _playback(client, device)
        answers[name] = playback
        for field in ('audioUrl', 'transcriptUrl', 'chaptersUrl'):
            assert playback[field].endswith(f'?key={device["feed_key"]}'), field
            assert client.get(_path(playback[field])).status_code == 200, field
    assert answers['phone']['audioUrl'] != answers['tablet']['audioUrl']
    db.revoke_device(owner['id'], 'phone-1')
    for field in ('audioUrl', 'transcriptUrl', 'chaptersUrl'):
        assert client.get(_path(answers['phone'][field])).status_code == 401
        assert client.get(_path(answers['tablet'][field])).status_code == 200


def test_client_links_have_no_key_with_feed_authentication_off(client, db, feeds, keyed, owner):
    _set_auth(db, False)
    playback = _playback(client, issue_device(db, owner['id'], 'phone-1'))
    assert 'key=' not in playback['audioUrl'] + playback['transcriptUrl'] + playback['chaptersUrl']
    assert client.get(_path(playback['audioUrl'])).status_code == 200


def test_a_device_paired_without_a_stored_secret_gets_keyless_links(client, db, feeds, keyed, owner):
    _set_auth(db, True)
    device = issue_device(db, owner['id'], 'phone-1')
    assert db.get_connection().execute("SELECT feed_key_secret_enc FROM device_tokens").fetchone()[0].startswith('enc:v1:')
    db.get_connection().execute("UPDATE device_tokens SET feed_key_secret_enc = NULL")
    db.get_connection().commit()
    playback = _playback(client, device)
    assert 'key=' not in playback['audioUrl']
    assert client.get(f'{CLIENT_BASE}/me', headers={'Authorization': f'Bearer {device["token"]}'}).status_code == 200
    assert client.get(f'/device-feed-a?key={device["feed_key"]}').status_code == 200


def test_links_are_keyless_and_warn_once_when_the_master_key_is_wrong(client, db, feeds, keyed, owner, caplog,
                                                                     monkeypatch):
    _set_auth(db, True)
    device = issue_device(db, owner['id'], 'phone-1')
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'another-passphrase')
    secrets_crypto.reset_cache()
    monkeypatch.setattr(device_tokens, '_undecryptable_warned', False)
    with caplog.at_level(logging.WARNING):
        first = _playback(client, device)
        second = _playback(client, device)
    assert 'key=' not in first['audioUrl'] + second['audioUrl']
    assert caplog.text.count('cannot be decrypted') == 1
    secret = device['feed_key'].split('.')[1]
    assert secret not in caplog.text


def test_the_encrypted_secret_is_never_in_a_device_answer_or_config_export(client, db, feeds, keyed, owner):
    issue_device(db, owner['id'], 'phone-1')
    stored = db.get_connection().execute("SELECT feed_key_secret_enc FROM device_tokens").fetchone()[0]
    device = db.list_devices(owner['id'])[0]
    assert 'feed_key_secret_enc' not in device
    exported = json.dumps(config_transfer.export_config(db, '0.0.0'), default=str)
    assert stored not in exported and 'feed_key' not in exported
