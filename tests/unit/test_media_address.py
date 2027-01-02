"""The media address: file links on a second host, and feed keys that reach it only when the operator allows it."""
import io
import json
import re

import pytest
from PIL import Image

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from utils.episode_paths import episode_relative_path

_test_data_dir = bootstrap('media_address_test_', passphrase='media-address-pass')

import culvert_dispatch as cd  # noqa: E402
import recents_feed  # noqa: E402
from unittest.mock import patch  # noqa: E402
import culvert_slug  # noqa: E402
import culvert_urls  # noqa: E402
import local_feed_builder  # noqa: E402
import media_address  # noqa: E402
import secrets_crypto  # noqa: E402
from api import limiter  # noqa: E402
from client_api import playback  # noqa: E402
from culvert_identity import reset_identity  # noqa: E402
from main_app import app, db, storage  # noqa: E402
from main_app.feeds import invalidate_feed_cache  # noqa: E402

BASE = 'https://pods.example.com'
MEDIA = 'https://media.example.com'
KEY = 'c' * 64
EP = 'a1b2c3d4e5f6'
SLUG = 'example-podcast'
OTHER = 'other-podcast'
IP = '203.0.113.7'
HEX64 = re.compile(r'[0-9a-f]{64}')
LINK_RE = re.compile(r'(?:url|href)="([^"]+)"|<url>([^<]+)</url>')


def _image(color='red'):
    out = io.BytesIO()
    Image.new('RGB', (8, 8), color).save(out, 'JPEG')
    return out.getvalue()


def _make_feed(slug):
    db.create_podcast(slug, f'local://{slug}', title=f'Show {slug}', feed_type='local')
    db.upsert_episode(slug, EP, original_url=f'local://{EP}', status='discovered', title='Episode')
    db.upsert_episode(slug, EP, status='processed', processed_version=1,
                      processed_file=episode_relative_path(EP, 1), published_at='2026-01-01T00:00:00Z',
                      original_file='episodes/x-original.mp3', new_duration=90.0, original_duration=120.0)
    path = storage.get_episode_path(slug, EP, version=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b'audio' * 100)
    storage.save_transcript_vtt(slug, EP, 'WEBVTT\n\n00:00.000 --> 00:01.000\nhello\n')
    storage.save_artwork(slug, _image(), 'image/jpeg')
    storage.save_episode_artwork(slug, EP, _image('blue'), 'image/jpeg')
    image = storage.save_chapter_image(slug, EP, _image('green'))
    storage.save_chapters_json(slug, EP, {'version': '1.2.0', 'chapters': [{'startTime': 0, 'title': 'Intro', 'img': image}]})


def rebuild(slug=SLUG):
    assert local_feed_builder.rebuild_local_feed(slug, db.get_podcast_by_slug(slug))
    invalidate_feed_cache()


def set_auth(on):
    db.set_setting('feed_auth_enabled', 'true' if on else 'false', is_default=False)
    db.set_setting('feed_auth_key', KEY, is_default=False)
    rebuild()
    rebuild(OTHER)


def set_media(address=MEDIA, send_keys=None):
    db.set_setting('media_base_url', address or '', is_default=False)
    if send_keys is not None:
        media_address.record_keys_consent(db, send_keys, address or None)


@pytest.fixture(autouse=True)
def world(monkeypatch):
    secrets_crypto.reset_cache()
    monkeypatch.delenv('MEDIA_BASE_URL', raising=False)
    limiter.enabled = False
    app.config['TESTING'] = True
    db.set_setting('base_url', BASE, is_default=False)
    for key, value in (('feed_auth_enabled', 'false'), ('feed_auth_key', KEY), ('media_base_url', ''),
                       ('media_send_feed_keys', 'false'), ('allow_public_processing', 'true')):
        db.set_setting(key, value, is_default=False)
    owned = []
    try:
        for slug in (SLUG, OTHER):
            assert not db.get_podcast_by_slug(slug), f'a podcast with slug {slug} was left behind by an earlier test'
            owned.append(slug)
            _make_feed(slug)
            rebuild(slug)
        yield
    finally:
        for slug in (*owned, 'recents'):
            db.delete_podcast(slug)
        for key, value in (('feed_auth_enabled', 'false'), ('media_base_url', ''), ('media_send_feed_keys', 'false'),
                           ('base_url', '')):
            db.set_setting(key, value, is_default=False)
        invalidate_feed_cache()
        limiter.enabled = True
        secrets_crypto.reset_cache()


def served(slug=SLUG, key=None):
    path = f'/{slug}' + (f'?key={key}' if key else '')
    resp = app.test_client().get(path)
    assert resp.status_code == 200, resp.status_code
    return resp.get_data(as_text=True)


def links(xml):
    return [a or b for a, b in LINK_RE.findall(xml)]


def file_links(xml):
    """Every enclosure, transcript, chapters, artwork and cover link of a feed."""
    return [u for u in links(xml) if '/episodes/' in u or 'cover-minuspod' in u]


def on(host, urls):
    return [u for u in urls if u.startswith(host + '/')]


def device_of(db_, username='owner'):
    profile = next(p for p in db_.list_profiles() if p['username'] == username)
    issued = issue_device(db_, profile['id'], device_id=f'media-{len(db_.list_devices(profile["id"]))}')
    device = db_.verify_device_feed_key(issued['feed_key'])
    return device, issued['feed_key'], profile['id']


def playback_of(device=None, slug=SLUG, profile_id=None):
    row = db.get_client_episode(db.get_podcast_row(slug)['id'], EP)
    return playback.compute_playback(db, [row], profile_id=profile_id or db.first_profile_id(), device=device)[0]


def chapter_image(key=None, slug=SLUG):
    path = f'/episodes/{slug}/{EP}/chapters.json' + (f'?key={key}' if key else '')
    resp = app.test_client().get(path)
    assert resp.status_code == 200
    return json.loads(resp.get_data())['chapters'][0]['img']


# Tests: "With no media address, the feed and playback object match 2.x exactly."
def test_with_no_media_address_the_feed_and_playback_match_2x():
    cached = storage.get_rss(SLUG)
    xml = served()
    assert xml == cached
    cover = f'{BASE}/{SLUG}/cover-minuspod-{storage.artwork_version(SLUG, db.get_podcast_by_slug(SLUG))}.jpg'
    assert file_links(xml) == [
        cover, cover, f'{BASE}/episodes/{SLUG}/{EP}-v1.mp3', f'{BASE}/episodes/{SLUG}/{EP}/artwork',
        f'{BASE}/episodes/{SLUG}/{EP}.vtt', f'{BASE}/episodes/{SLUG}/{EP}/chapters.json']
    got = playback_of()
    assert {k: got[k] for k in ('audioUrl', 'transcriptUrl', 'chaptersUrl', 'originalUrl')} == {
        'audioUrl': f'{BASE}/episodes/{SLUG}/{EP}-v1.mp3', 'transcriptUrl': f'{BASE}/episodes/{SLUG}/{EP}.vtt',
        'chaptersUrl': f'{BASE}/episodes/{SLUG}/{EP}/chapters.json',
        'originalUrl': f'{BASE}/api/v1/client/feeds/{SLUG}/episodes/{EP}/original.mp3'}
    assert chapter_image().startswith(f'{BASE}/episodes/{SLUG}/{EP}/chapter-images/')
    # A saved address that is cleared again leaves the feed byte for byte as it was.
    set_media(MEDIA)
    assert served() != xml
    set_media('')
    assert served() == xml


def test_a_media_address_that_does_not_validate_is_ignored(monkeypatch):
    db.set_setting('media_base_url', 'http://media.example.com', is_default=False)  # plain http on a public host
    assert media_address.media_address_state(db) == {'value': None, 'source': 'none'}
    assert served() == storage.get_rss(SLUG)
    monkeypatch.setenv('MEDIA_BASE_URL', 'https://u:p@media.example.com')
    assert media_address.media_address_state(db) == {'value': None, 'source': 'env'}
    assert served() == storage.get_rss(SLUG)


# Tests: "With a media address, every link kind moves, and the feed URL, GUIDs, and episode IDs are unchanged."
def test_every_link_kind_moves_and_feed_identity_stays():
    before = served()
    set_media()
    after = served()
    moved = file_links(after)
    assert len(moved) == 6 and all(u.startswith(MEDIA + '/') for u in moved)
    kinds = {'.mp3': 0, '.vtt': 0, 'chapters.json': 0, '/artwork': 0, 'cover-minuspod': 0}
    for url in moved:
        for marker in kinds:
            kinds[marker] += marker in url
    assert all(kinds.values()), kinds
    assert after.replace(MEDIA + '/', BASE + '/') == before  # nothing but the host of file links changed
    assert f'<link>{BASE}/{SLUG}</link>' in after
    assert f'<guid isPermaLink="false">{EP}</guid>' in after
    assert re.search(r'<podcast:guid>[^<]+</podcast:guid>', after).group(0) == \
        re.search(r'<podcast:guid>[^<]+</podcast:guid>', before).group(0)
    assert chapter_image().startswith(f'{MEDIA}/episodes/{SLUG}/{EP}/chapter-images/')


def test_the_server_serves_every_moved_path_itself():
    set_media()
    client = app.test_client()
    for url in file_links(served()) + [chapter_image()]:
        assert client.get(url[len(MEDIA):]).status_code == 200, url


def test_a_path_prefix_on_the_media_address_is_kept(monkeypatch):
    monkeypatch.setattr('config.URL_PREFIX', '/pods')
    set_media(f'{MEDIA}/pods')
    assert all(u.startswith(f'{MEDIA}/pods/') for u in file_links(served()))


# Tests: "With feed authentication enabled, links remain on the server until the switch is enabled, and then move with their key."
def test_with_feed_auth_links_stay_on_the_server_until_the_switch_is_on():
    set_auth(True)
    set_media()
    off = served(key=KEY)
    assert not on(MEDIA, links(off)) and len(on(BASE, file_links(off))) == 6
    set_media(send_keys=True)
    enabled = served(key=KEY)
    moved = file_links(enabled)
    assert len(on(MEDIA, moved)) == 6
    assert enabled.replace(MEDIA + '/', BASE + '/') == off  # today's key forms, only the host differs
    assert any(f'.mp3?key={KEY}' in u for u in moved)
    assert any(re.search(rf'cover-minuspod-[0-9a-f]{{8}}-{KEY}\.jpg$', u) for u in moved)


def test_a_same_origin_media_address_with_auth_on_and_the_switch_off_serves_the_feed_unchanged():
    set_auth(True)
    plain = served(key=KEY)
    chapters = chapter_image(key=KEY)
    set_media(BASE)
    assert served(key=KEY) == plain
    assert chapter_image(key=KEY) == chapters


# Tests: "A per-feed override of disabled retains server links; enabled moves them."
def test_a_per_feed_override_of_disabled_keeps_server_links_and_enabled_moves_them():
    set_media()
    db.update_podcast(SLUG, media_address_override=0)
    assert not on(MEDIA, links(served()))
    assert len(on(MEDIA, file_links(served(OTHER)))) == 6  # another feed still follows the global address
    assert playback_of()['audioUrl'].startswith(BASE + '/')
    db.update_podcast(SLUG, media_address_override=1)
    assert len(on(MEDIA, file_links(served()))) == 6
    assert playback_of()['audioUrl'].startswith(MEDIA + '/')
    db.update_podcast(SLUG, media_address_override=None)
    assert len(on(MEDIA, file_links(served()))) == 6


def test_an_enabled_override_does_not_bypass_the_key_switch():
    set_auth(True)
    set_media()
    db.update_podcast(SLUG, media_address_override=1)
    assert not on(MEDIA, links(served(key=KEY)))


# Tests: "A Culvert-served feed lists the same links with and without the address."
def test_a_culvert_served_feed_lists_the_same_links_with_and_without_the_address():
    db.set_setting('culvert_enabled', 'true', is_default=False)
    set_auth(True)
    identity = reset_identity(db).identity

    def relayed():
        resp = cd.dispatch(app, db, identity.slug_key, 'GET', f'/{culvert_slug.slug_hash(identity.slug_key, SLUG)}',
                           f'key={KEY}', {}, IP)
        assert resp.status == 200
        return b''.join(resp).decode()

    try:
        without = relayed()
        set_media(MEDIA, send_keys=True)
        with_address = relayed()
        assert with_address == without
        assert MEDIA not in with_address and culvert_urls.remote_address(db).base in with_address
    finally:
        db.set_setting('culvert_enabled', 'false', is_default=False)


# Tests: "Clearing the address changes a cached feed on the next request."
def test_clearing_the_address_changes_a_cached_feed_on_the_next_request():
    cached = storage.get_rss(SLUG)
    set_media()
    with_address = served()
    assert len(on(MEDIA, file_links(with_address))) == 6
    set_media('')
    cleared = served()
    assert cleared == cached and not on(MEDIA, links(cleared))
    assert storage.get_rss(SLUG) == cached  # never re-rendered


def test_a_changed_address_changes_the_etag():
    client = app.test_client()
    first = client.get(f'/{SLUG}')
    set_media()
    assert client.get(f'/{SLUG}', headers={'If-None-Match': first.headers['ETag']}).status_code == 200


# Tests: "The playback object follows the same rules, including a device key."
def test_the_playback_object_follows_the_same_rules_including_a_device_key():
    set_media()
    got = playback_of()
    assert got['audioUrl'] == f'{MEDIA}/episodes/{SLUG}/{EP}-v1.mp3'
    assert got['transcriptUrl'] == f'{MEDIA}/episodes/{SLUG}/{EP}.vtt'
    assert got['chaptersUrl'] == f'{MEDIA}/episodes/{SLUG}/{EP}/chapters.json'
    set_auth(True)
    device, feed_key, profile_id = device_of(db)
    off = playback_of(device, profile_id=profile_id)
    assert all(off[k].startswith(BASE + '/') and feed_key in off[k] for k in ('audioUrl', 'transcriptUrl', 'chaptersUrl'))
    set_media(send_keys=True)
    enabled = playback_of(device, profile_id=profile_id)
    for name in ('audioUrl', 'transcriptUrl', 'chaptersUrl'):
        assert enabled[name] == off[name].replace(BASE + '/', MEDIA + '/')
        assert enabled[name].endswith(f'?key={feed_key}')
    assert enabled['originalUrl'].startswith(BASE + '/api/v1/client/')  # an API route stays on the server


# Every key type, switch off: no file link on the media address carries a feed key.
@pytest.mark.parametrize('kind', ['global', 'subscriber', 'device'])
def test_with_the_switch_off_no_media_link_carries_any_kind_of_feed_key(kind):
    set_auth(True)
    set_media(send_keys=False)
    device, device_key, profile_id = device_of(db)
    key = {'global': KEY, 'subscriber': db.create_feed_subscriber_key(SLUG, 'Phone')['token'],
           'device': device_key}[kind]
    xml = served(key=key)
    assert not on(MEDIA, links(xml)) and MEDIA not in xml
    assert key in xml or kind == 'global'
    assert MEDIA not in chapter_image(key=key)
    assert not any(MEDIA in str(v) for v in playback_of(device, profile_id=profile_id).values())
    # With the switch on, every link that moved carries the key exactly as on the server address.
    set_media(send_keys=True)
    enabled = served(key=key)
    assert enabled.replace(MEDIA + '/', BASE + '/') == xml
    assert chapter_image(key=key).startswith(MEDIA + '/') and chapter_image(key=key).endswith(f'key={key}')


def test_the_links_of_a_feed_without_a_key_never_hold_one_on_the_media_address():
    set_media(send_keys=True)  # the switch alone moves nothing extra when no link carries a key
    xml = served()
    assert len(on(MEDIA, file_links(xml))) == 6
    assert not [u for u in on(MEDIA, links(xml)) if 'key=' in u or HEX64.search(u)]


def test_the_media_address_is_not_applied_inside_a_culvert_chapters_file():
    db.set_setting('culvert_enabled', 'true', is_default=False)
    set_auth(True)
    identity = reset_identity(db).identity
    set_media(MEDIA, send_keys=True)
    hashed = culvert_slug.slug_hash(identity.slug_key, SLUG)
    try:
        resp = cd.dispatch(app, db, identity.slug_key, 'GET', f'/episodes/{hashed}/{EP}/chapters.json', f'key={KEY}', {}, IP)
        assert resp.status == 200
        image = json.loads(b''.join(resp))['chapters'][0]['img']
        assert image.startswith(culvert_urls.remote_address(db).base + '/')
    finally:
        db.set_setting('culvert_enabled', 'false', is_default=False)


def test_feed_urls_and_pages_stay_on_the_server_address():
    set_media()
    xml = served()
    left_on_server = [u for u in links(xml) if u.startswith(BASE)]
    assert not [u for u in left_on_server if '/episodes/' in u or 'cover-minuspod' in u]
    assert f'<link>{BASE}/{SLUG}</link>' in xml


@pytest.mark.parametrize('value,ok', [
    ('https://media.example.com', True), ('https://media.example.com/', True), ('https://media.example.com/cdn', True),
    ('http://192.168.1.20:8080', True), ('http://media.local', True), ('http://localhost:9000', True),
    ('http://media.example.com', False), ('ftp://media.example.com', False), ('media.example.com', False),
    ('https://user:pw@media.example.com', False), ('https://media.example.com?a=1', False),
    ('https://media.example.com#x', False), ('https://media.example.com/../x', False),
    ('https://media.example.com/a/%2e%2e/b', False), ('https://media.example.com//x', False),
    ('https://media.example.com/a%2Fb', False), ('https://media.example.com\\x', False),
    ('', False), (None, False), (5, False), ('https://media.exa mple.com', False)])
def test_media_address_validation(value, ok):
    address, problem = media_address.normalize_media_address(value)
    assert (problem is None) is ok
    if ok:
        assert address == value.rstrip('/')


def test_media_address_must_end_with_the_url_prefix(monkeypatch):
    monkeypatch.setattr('config.URL_PREFIX', '/pods')
    assert media_address.normalize_media_address('https://media.example.com')[1]
    assert media_address.normalize_media_address('https://media.example.com/pods')[1] is None


def test_the_key_switch_is_enforced_in_one_place():
    off = media_address.MediaLinks(MEDIA, send_keys=False)
    assert off.base(None, has_key=True) is None and off.base(1, has_key=True) is None
    assert off.base(None, has_key=False) == MEDIA and off.base(1, has_key=False) == MEDIA
    assert off.base(0, has_key=False) is None
    on_ = media_address.MediaLinks(MEDIA, send_keys=True)
    assert on_.base(None, has_key=True) == MEDIA and on_.base(0, has_key=True) is None
    assert media_address.MediaLinks(None, True).base(1, has_key=False) is None


@pytest.mark.parametrize('url,keyed', [
    (f'{BASE}/episodes/s/e.mp3?key={KEY}', True), (f'{BASE}/episodes/s/e.mp3?a=1&amp;key={KEY}', True),
    (f'{BASE}/s/cover-minuspod-deadbeef-{KEY}.jpg', True), (f'{BASE}/s/cover-minuspod-{KEY}.jpg', True),
    (f'{BASE}/s/cover-minuspod-deadbeef.jpg', False), (f'{BASE}/episodes/s/e.mp3', False)])
def test_a_feed_key_is_recognized_in_any_link_form(url, keyed):
    assert media_address.has_feed_key(url) is keyed


def test_the_upstream_feed_renderer_output_moves_with_the_same_rewrite():
    from rss_parser import RSSParser
    xml = RSSParser(base_url=BASE).modify_feed(
        '<?xml version="1.0"?><rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">'
        '<channel><title>S</title><link>https://example.com</link><description>D</description>'
        '<item><title>E</title><enclosure url="https://example.com/e.mp3" type="audio/mpeg"/><guid>g1</guid>'
        '<itunes:image href="https://example.com/e.jpg"/></item></channel></rss>',
        SLUG, storage=storage, watermark_artwork=True, feed_auth_key=None, extra_episodes=[])
    moved = media_address.move_file_links(xml, BASE, media_address.MediaLinks(MEDIA, False), {}, SLUG)
    assert f'{MEDIA}/episodes/{SLUG}/' in moved and f'{MEDIA}/{SLUG}/cover-minuspod' in moved
    assert 'https://example.com/e.jpg' in moved  # the publisher's artwork is untouched
    assert f'{BASE}/episodes/' not in moved and f'{BASE}/{SLUG}/cover-minuspod' not in moved


# ---- stale cached bytes: a cache keyed before authentication changed is corrected locally before anything moves ----

def _stale_keyed_cache():
    """Authentication was on when the feed was cached and is off now; the refresh that would heal the cache does not run."""
    set_auth(True)
    cached = storage.get_rss(SLUG)
    assert KEY in cached
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    return cached


def _no_key_on_media(xml):
    assert not [u for u in on(MEDIA, links(xml)) if media_address.has_feed_key(u)]


@pytest.mark.parametrize('who', ['none', 'subscriber', 'device'])
def test_a_stale_keyed_cache_is_unkeyed_locally_and_no_key_reaches_the_media_address(who):
    cached = _stale_keyed_cache()
    set_media(send_keys=False)
    key = {'none': None, 'subscriber': db.create_feed_subscriber_key(SLUG, 'Phone')['token'],
           'device': device_of(db)[1]}[who]
    with patch('main_app.feeds.refresh_rss_feed') as refresh:
        xml = served(key=key)
    _no_key_on_media(xml)
    assert KEY not in xml and (key is None or key not in xml)  # the stale global key is gone and nothing replaces it
    assert len(on(MEDIA, file_links(xml))) == 6  # unkeyed links move
    assert KEY not in storage.get_rss(SLUG) and storage.get_rss(SLUG) != cached
    refresh.assert_not_called()


@pytest.mark.parametrize('send_keys', [True, False])
def test_a_keyed_cache_moves_keyed_links_only_when_the_switch_is_on(send_keys):
    set_auth(True)
    set_media(send_keys=send_keys)
    with patch('main_app.feeds.refresh_rss_feed'):
        xml = served(key=KEY)
    keyed = [u for u in file_links(xml) if media_address.has_feed_key(u)]
    assert len(file_links(xml)) == 6 and len(keyed) == 6
    assert (len(on(MEDIA, file_links(xml))) == 6) is send_keys
    if not send_keys:
        _no_key_on_media(xml)


def test_a_serve_that_would_put_a_key_on_the_media_address_is_refused():
    set_auth(True)
    set_media(send_keys=False)
    with patch('main_app.feeds.refresh_rss_feed'), \
         patch.object(media_address.MediaLinks, 'base', lambda self, feed_override, has_key: self.address):
        resp = app.test_client().get(f'/{SLUG}?key={KEY}')
    assert resp.status_code == 503 and KEY not in resp.get_data(as_text=True)


def test_a_relayed_feed_from_a_stale_keyed_cache_holds_no_media_link():
    db.set_setting('culvert_enabled', 'true', is_default=False)
    try:
        _stale_keyed_cache()
        identity = reset_identity(db).identity
        set_media(send_keys=True)
        with patch('main_app.feeds.refresh_rss_feed'):
            resp = cd.dispatch(app, db, identity.slug_key, 'GET', f'/{culvert_slug.slug_hash(identity.slug_key, SLUG)}',
                               f'key={KEY}', {}, IP)
            xml = b''.join(resp).decode()
        assert resp.status == 200 and MEDIA not in xml and KEY not in xml
    finally:
        db.set_setting('culvert_enabled', 'false', is_default=False)


# ---- the override of the feed a link belongs to ----

def _recents():
    db.create_podcast('recents', 'local://recents', title='Recents', feed_type='recents')
    for slug in (SLUG, OTHER):
        db.upsert_episode(slug, EP, published_at='2099-01-01T00:00:00Z')
    assert recents_feed.rebuild_recents_feed(db.get_podcast_by_slug('recents'))
    invalidate_feed_cache()


def test_a_recents_feed_uses_the_override_of_each_source_feed():
    _recents()
    set_media()
    db.update_podcast(OTHER, media_address_override=0)
    xml = served('recents')
    mine = [u for u in file_links(xml) if f'/episodes/{SLUG}/' in u]
    theirs = [u for u in file_links(xml) if f'/episodes/{OTHER}/' in u]
    assert mine and theirs
    assert all(u.startswith(MEDIA + '/') for u in mine)
    assert all(u.startswith(BASE + '/') for u in theirs)
    db.update_podcast(OTHER, media_address_override=None)
    db.update_podcast(SLUG, media_address_override=0)
    xml = served('recents')
    assert not [u for u in file_links(xml) if f'/episodes/{SLUG}/' in u and u.startswith(MEDIA)]
    assert [u for u in file_links(xml) if f'/episodes/{OTHER}/' in u and u.startswith(MEDIA + '/')]


def test_a_recents_feed_through_culvert_has_no_media_links_whatever_the_overrides():
    db.set_setting('culvert_enabled', 'true', is_default=False)
    try:
        set_auth(True)
        _recents()
        identity = reset_identity(db).identity
        set_media(send_keys=True)
        db.update_podcast(OTHER, media_address_override=0)
        resp = cd.dispatch(app, db, identity.slug_key, 'GET', '/recents', f'key={KEY}', {}, IP)
        xml = b''.join(resp).decode()
        assert resp.status == 200 and MEDIA not in xml and culvert_urls.remote_address(db).base in xml
    finally:
        db.set_setting('culvert_enabled', 'false', is_default=False)


def test_the_playback_answer_of_an_opted_out_feed_stays_on_the_server():
    set_media()
    db.update_podcast(OTHER, media_address_override=0)
    assert playback_of(slug=SLUG)['audioUrl'].startswith(MEDIA + '/')
    opted_out = playback_of(slug=OTHER)
    assert all(opted_out[k].startswith(BASE + '/') for k in ('audioUrl', 'transcriptUrl', 'chaptersUrl'))


def test_a_chapters_file_uses_the_override_of_its_feed():
    set_media()
    db.update_podcast(OTHER, media_address_override=0)
    assert chapter_image(slug=SLUG).startswith(MEDIA + '/')
    assert chapter_image(slug=OTHER).startswith(BASE + '/')


def test_overrides_are_read_in_one_query_for_any_number_of_links():
    _recents()
    set_media()
    calls = []
    original = db.get_media_address_overrides
    with patch.object(type(db), 'get_media_address_overrides', lambda self: (calls.append(1), original())[1]):
        served('recents')
    assert len(calls) == 1


# ---- one pass: the move and the key guard agree with the two-pass rule they replace, on real link slots ----

_FILE = r'/(?:episodes/([A-Za-z0-9_-]+)/|([A-Za-z0-9_-]+)/cover-minuspod)[^"\'<> ]*'


def _keys_on(rss, media):
    return any(media_address.has_feed_key(u) for u in re.findall(re.escape(media.rstrip('/')) + r'/[^"\'<> ]*', rss))


def _two_pass(rss, server, links, overrides):
    """The rule before the guard joined the move: move each link, then refuse any keyed link on the media address."""
    media = links.address
    server = server.rstrip('/')
    if media and server != media:
        pattern = re.compile(re.escape(server) + _FILE)

        def move(match):
            url = match.group(0)
            target = links.base(overrides.get(match.group(1) or match.group(2)), media_address.has_feed_key(url))
            return url if target is None else target.rstrip('/') + url[len(server):]

        rss = pattern.sub(move, rss)
    if media and media_address.origin_of(server) != media_address.origin_of(media) and not links.send_keys and _keys_on(rss, media):
        return None
    return rss


def _single_pass(rss, server, links, overrides):
    try:
        return media_address.move_file_links(rss, server, links, overrides, SLUG)
    except media_address.KeyWouldReachMedia:
        return None


def _slot(url):
    return f'<enclosure url="{url}" type="audio/mpeg"/>'


def _sample(server, media):
    plain, keyed = f'{server}/episodes/{SLUG}/{EP}.mp3', f'{server}/episodes/{SLUG}/{EP}.vtt?key={KEY}'
    return {
        'plain server links': _slot(plain) + f'<itunes:image href="{server}/{SLUG}/cover-minuspod-abcd1234.jpg"/>',
        'keyed server link': _slot(plain) + _slot(keyed),
        'plain media link': _slot(f'{media}/episodes/{SLUG}/{EP}.mp3'),
        'keyed media link': _slot(f'{media}/episodes/{SLUG}/{EP}.vtt?key={KEY}'),
        'keyed cover on media': _slot(f'{media}/{SLUG}/cover-minuspod-abcd1234-{KEY}.jpg'),
        'other hosts': _slot(f'https://example.com/e.mp3?key={KEY}') + _slot(plain),
        'override off': _slot(plain),
    }


@pytest.mark.parametrize('send_keys', [False, True])
@pytest.mark.parametrize('server,media', [
    (BASE, MEDIA), (BASE, f'{BASE}/cdn'), (f'{MEDIA}/pods', MEDIA), (MEDIA, MEDIA), (BASE + '/', MEDIA)])
def test_the_single_pass_matches_the_two_pass_rule_it_replaces(server, media, send_keys):
    links = media_address.MediaLinks(media, send_keys)
    for name, xml in _sample(server.rstrip('/'), media).items():
        for overrides in ({}, {SLUG: 0}, {SLUG: 1}):
            assert _single_pass(xml, server, links, overrides) == _two_pass(xml, server, links, overrides), (name, overrides)


def test_a_link_already_on_the_media_address_with_a_key_is_refused_while_the_switch_is_off():
    xml = _slot(f'{MEDIA}/episodes/{SLUG}/{EP}.vtt?key={KEY}')
    with pytest.raises(media_address.KeyWouldReachMedia):
        media_address.move_file_links(xml, BASE, media_address.MediaLinks(MEDIA, False), {}, SLUG)
    assert media_address.move_file_links(xml, BASE, media_address.MediaLinks(MEDIA, True), {}, SLUG) == xml


@pytest.mark.parametrize('same', [BASE, BASE + '/', 'HTTPS://PODS.EXAMPLE.COM', 'https://pods.example.com:443'])
def test_a_media_address_equal_to_the_server_moves_nothing_and_is_not_refused(same):
    xml = (_slot(f'{BASE}/episodes/{SLUG}/{EP}.mp3?key={KEY}') + _slot(f'{BASE}/{SLUG}/cover-minuspod')
           + _slot(f'{same.rstrip("/")}/episodes/{SLUG}/{EP}.vtt?key={KEY}'))
    for send in (False, True):
        assert media_address.move_file_links(xml, BASE, media_address.MediaLinks(same, send), {SLUG: 1}, SLUG) == xml


def test_a_different_origin_still_refuses_a_stale_keyed_link():
    xml = _slot(f'{MEDIA}/episodes/{SLUG}/{EP}.vtt?key={KEY}')
    with pytest.raises(media_address.KeyWouldReachMedia):
        media_address.move_file_links(xml, BASE, media_address.MediaLinks(MEDIA, False), {}, SLUG)


def test_a_keyed_link_on_the_server_address_stays_there_and_is_not_refused():
    xml = _slot(f'{BASE}/episodes/{SLUG}/{EP}.vtt?key={KEY}')
    assert media_address.move_file_links(xml, BASE, media_address.MediaLinks(MEDIA, False), {}, SLUG) == xml


def test_no_media_address_returns_the_feed_untouched():
    xml = _slot(f'{BASE}/episodes/{SLUG}/{EP}.mp3?key={KEY}')
    assert media_address.move_file_links(xml, BASE, media_address.MediaLinks(None, False), {}, SLUG) is xml


@pytest.mark.parametrize('server,media', [(f'{MEDIA}/pod', MEDIA), (BASE, f'{BASE}/cdn')])
def test_a_server_address_sharing_the_media_origin_is_never_refused_with_the_switch_off(server, media):
    plain, keyed = f'{server}/episodes/{SLUG}/{EP}.mp3', f'{server}/episodes/{SLUG}/{EP}.vtt?key={KEY}'
    xml = _slot(plain) + _slot(keyed) + _slot(f'{server}/{SLUG}/cover-minuspod-abcd1234-{KEY}.jpg')
    out = media_address.move_file_links(xml, server, media_address.MediaLinks(media, False), {}, SLUG)
    assert _slot(keyed) in out and _slot(plain) not in out  # the keyed links stay, the plain one moves
    assert media_address.has_feed_key(f'{server}/{SLUG}/cover-minuspod-abcd1234-{KEY}.jpg') and f'cover-minuspod-abcd1234-{KEY}.jpg' in out


def test_a_keyed_link_on_another_origin_than_the_server_is_still_refused_with_the_switch_off():
    xml = _slot(f'{MEDIA}/episodes/{SLUG}/{EP}.vtt?key={KEY}')
    with pytest.raises(media_address.KeyWouldReachMedia):
        media_address.move_file_links(xml, f'{BASE}/pod', media_address.MediaLinks(MEDIA, False), {}, SLUG)
