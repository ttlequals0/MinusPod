"""Feeds and documents served through Culvert: every link to this instance is the remote form and works."""
import io
import json
import re
import time
from unittest.mock import patch

import pytest
from PIL import Image

from tests.app_bootstrap import bootstrap
from utils.episode_paths import episode_relative_path

_test_data_dir = bootstrap('culvert_rewrite_test_', reset_storage=True, passphrase='culvert-rewrite-pass')

import config  # noqa: E402
import culvert_dispatch as cd  # noqa: E402
import culvert_urls  # noqa: E402
import local_feed_builder  # noqa: E402
import recents_feed  # noqa: E402
import secrets_crypto  # noqa: E402
from api import limiter  # noqa: E402
from culvert_identity import reset_identity  # noqa: E402
from culvert_slug import slug_hash  # noqa: E402
from main_app import app, db, storage  # noqa: E402
from main_app.feeds import invalidate_feed_cache  # noqa: E402
from rss_parser import RSS_RENDER_VERSION  # noqa: E402
from utils.time import utc_now_iso  # noqa: E402

BASE = 'https://pods.example.com'
IP = '203.0.113.7'
KEY = 'c' * 64
EP = 'a1b2c3d4e5f6'
EP2 = 'f6e5d4c3b2a1'
SLUG = 'example-podcast'
SHORT = 'a'  # a slug that is a substring of nearly everything
PREFIXED = 'example'  # a prefix of SLUG
TITLE_SLUG = 'a1'  # a prefix of the episode ids
SLUGS = (SLUG, SHORT, PREFIXED, TITLE_SLUG)


def _image(color='red'):
    out = io.BytesIO()
    Image.new('RGB', (8, 8), color).save(out, 'JPEG')
    return out.getvalue()


@pytest.fixture(autouse=True)
def world():
    secrets_crypto.reset_cache()
    limiter.enabled = False
    app.config['TESTING'] = True
    db.set_setting('base_url', BASE, is_default=False)
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', KEY, is_default=False)
    db.set_setting('allow_public_processing', 'true', is_default=False)
    db.set_setting('culvert_enabled', 'true', is_default=False)
    identity = reset_identity(db).identity
    for slug in SLUGS:
        _make_feed(slug)
    yield identity
    for slug in (*SLUGS, 'recents'):
        db.delete_podcast(slug)
    invalidate_feed_cache()
    db.set_setting('culvert_enabled', 'false', is_default=False)
    db.set_setting('feed_auth_enabled', 'false', is_default=False)
    db.set_setting('base_url', '', is_default=False)
    limiter.enabled = True
    secrets_crypto.reset_cache()


def _make_feed(slug):
    db.create_podcast(slug, f'local://{slug}', title=f'Show {slug}', feed_type='local')
    # The description and an episode title mention other slugs and the local address as plain text.
    db.update_podcast(slug, description=f'Visit {BASE}/{SLUG} or {BASE}/episodes/{SHORT}/{EP}.mp3 and {SLUG}.')
    for episode_id, title in ((EP, f'{slug} talks about {SLUG} and {SHORT}'), (EP2, f'Another {slug}')):
        db.upsert_episode(slug, episode_id, original_url=f'local://{episode_id}', status='discovered', title=title)
        db.upsert_episode(slug, episode_id, status='processed', processed_version=1,
                          processed_file=episode_relative_path(episode_id, 1),
                          published_at='2026-01-01T00:00:00Z')
        path = storage.get_episode_path(slug, episode_id, version=1)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f'audio-{slug}-{episode_id}'.encode() * 100)
    storage.save_transcript_vtt(slug, EP, 'WEBVTT\n\n00:00.000 --> 00:01.000\nhello\n')
    storage.save_artwork(slug, _image(), 'image/jpeg')
    storage.save_episode_artwork(slug, EP, _image('blue'), 'image/jpeg')
    image = storage.save_chapter_image(slug, EP, _image('green'))
    storage.save_chapters_json(slug, EP, {'version': '1.2.0', 'chapters': [
        {'startTime': 0, 'title': 'Intro', 'img': image}]})
    assert local_feed_builder.rebuild_local_feed(slug, db.get_podcast_by_slug(slug))


def _identity():
    return culvert_urls.remote_address(db)


def remote_get(path, key=KEY, headers=None):
    query = f'key={key}' if key else ''
    return cd.dispatch(app, db, _identity().slug_key, 'GET', path, query, headers or {}, IP)


def body(resp):
    return b''.join(resp)


def local_get(path, key=KEY, headers=None):
    client = app.test_client()
    if key and '?' not in path and '-' + KEY not in path:
        path += f'?key={key}'
    return client.get(path, headers=headers or {})


def remote_path(url):
    """The path (with query) a remote URL asks the relay for."""
    prefix = _identity().base
    assert url.startswith(prefix + '/'), url
    return url[len(prefix):]


def split(path):
    path, _, query = path.partition('?')
    return path, query


def fetch_remote(url):
    path, query = split(remote_path(url))
    return cd.dispatch(app, db, _identity().slug_key, 'GET', path, query, {}, IP)


LINK_RE = re.compile(r'(?:url|href)="([^"]+)"|<url>([^<]+)</url>')


def feed_links(xml):
    """Every URL carried by an enclosure, image, transcript or chapters element (not text)."""
    return [a or b for a, b in LINK_RE.findall(xml)]


def instance_links(xml):
    return [u for u in feed_links(xml) if u.startswith(BASE) or u.startswith(_identity().base)]


def h(slug):
    return slug_hash(_identity().slug_key, slug)


def feed_xml(slug, key=KEY):
    resp = remote_get(f'/{h(slug)}', key=key)
    assert resp.status == 200
    return body(resp).decode()


def test_remote_feed_holds_only_remote_links_and_each_one_works(world):
    xml = feed_xml(SLUG)
    links = instance_links(xml)
    assert links
    remote_base = _identity().base
    assert not [u for u in links if u.startswith(BASE)]
    assert all(u.startswith(remote_base + '/') for u in links)
    assert SLUG not in ' '.join(links)  # the show name never appears in a remote link
    kinds = {'.mp3': 0, '.vtt': 0, 'chapters.json': 0, '/artwork': 0, 'cover-minuspod': 0}
    for url in links:
        for marker in kinds:
            if marker in url:
                kinds[marker] += 1
        resp = fetch_remote(url)
        assert resp.status == 200, url
        data = body(resp)
        local = local_get(local_path_for(url))
        assert local.status_code == 200
        if 'chapters.json' not in url:
            assert data == local.get_data(), url
    assert all(kinds.values()), kinds


def test_relayed_feed_has_remote_links_when_the_app_address_is_loopback(world, monkeypatch):
    # Allow Other Devices off: the app supplies a loopback address and no .local name.
    monkeypatch.setenv('MINUSPOD_APP_BASE_URL', 'http://localhost:8000')
    monkeypatch.delenv('MINUSPOD_APP_LOCAL_NAME', raising=False)
    monkeypatch.delenv('BASE_URL', raising=False)
    db.set_setting('base_url', '', is_default=False)
    xml = feed_xml(SLUG)
    links = instance_links(xml)
    assert links and links == feed_links(xml)
    assert all(u.startswith(_identity().base + '/') for u in links)
    assert 'localhost' not in xml and '127.0.0.1' not in xml


def local_path_for(remote_url):
    """The local path (with key) a remote URL stands for."""
    path, query = split(remote_path(remote_url))
    real = cd.translate_path(app, db, _identity().slug_key, path)
    return real + (f'?{query}' if query else '')


def test_chapters_json_points_its_images_at_working_remote_urls(world):
    xml = feed_xml(SLUG)
    chapters_url = next(u for u in instance_links(xml) if u.endswith('/chapters.json') or 'chapters.json?' in u)
    doc = json.loads(body(fetch_remote(chapters_url)))
    image = doc['chapters'][0]['img']
    assert image.startswith(_identity().base + '/episodes/' + h(SLUG) + '/')
    assert 'key=' + KEY in image and SLUG not in image
    resp = fetch_remote(image)
    assert resp.status == 200 and body(resp) == _image('green')


def test_chapters_json_stays_local_for_a_local_request(world):
    doc = json.loads(local_get(f'/episodes/{SLUG}/{EP}/chapters.json').get_data())
    assert doc['chapters'][0]['img'].startswith(BASE + f'/episodes/{SLUG}/{EP}/chapter-images/')


def test_scoped_subscriber_key_round_trip(world):
    created = db.create_feed_subscriber_key(SLUG, 'Phone')
    scoped = created['token']
    xml = feed_xml(SLUG, key=scoped)
    assert KEY not in xml
    links = instance_links(xml)
    assert links and all(('key=' + scoped) in u or scoped.split('.')[1] in u for u in links)
    for url in links:
        assert fetch_remote(url).status == 200, url


def test_a_scoped_key_cannot_read_another_feed(world):
    scoped = db.create_feed_subscriber_key(SLUG, 'Phone')['token']
    assert remote_get(f'/{h(SHORT)}', key=scoped).status == 401


def test_local_response_is_the_cached_copy_byte_for_byte(world):
    cached = storage.get_rss(SLUG)
    with patch.object(culvert_urls, 'rewrite_feed_links', side_effect=AssertionError('culvert path ran')):
        resp = local_get(f'/{SLUG}')
    assert resp.status_code == 200
    assert resp.get_data(as_text=True) == cached
    assert cached.count(BASE) > 0 and '/r/' not in cached


def test_remote_serving_never_rewrites_the_cache(world):
    before = storage.get_rss(SLUG)
    feed_xml(SLUG)
    assert storage.get_rss(SLUG) == before


def test_etags_differ_between_local_and_remote_and_remote_gets_304(world):
    local = local_get(f'/{SLUG}')
    remote = remote_get(f'/{h(SLUG)}')
    body(remote)
    assert local.headers['ETag'] != remote.headers['etag']
    again = remote_get(f'/{h(SLUG)}', headers={'If-None-Match': remote.headers['etag']})
    assert again.status == 304
    assert local_get(f'/{SLUG}', headers={'If-None-Match': remote.headers['etag']}).status_code == 200


def test_a_feed_with_nothing_to_rewrite_still_has_its_own_etag(world):
    # With no link to change the bytes match, so only the salt keeps the validators apart.
    plain = f'<?xml version="1.0"?><rss><channel><title>x</title><!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} --></channel></rss>'
    storage.save_rss(PREFIXED, plain)
    local = local_get(f'/{PREFIXED}')
    remote = remote_get(f'/{h(PREFIXED)}')
    assert local.get_data(as_text=True) == body(remote).decode() == plain
    assert local.headers['ETag'] != remote.headers['etag']


def test_adversarial_slugs_and_text_are_not_rewritten_wrongly(world):
    xml = feed_xml(SLUG)
    # Text that only mentions the local address or a slug is left alone.
    assert f'{BASE}/{SLUG}' in xml and f'{BASE}/episodes/{SHORT}/{EP}.mp3' in xml
    assert f'{SLUG} talks about {SLUG} and {SHORT}' in xml
    # Each link names the hash of exactly its own feed.
    for url in instance_links(xml):
        assert h(SLUG) in url
        for other in (SHORT, PREFIXED, TITLE_SLUG):
            assert h(other) not in url


def test_short_slug_feed_links_only_hash_that_slug(world):
    xml = feed_xml(SHORT)
    for url in instance_links(xml):
        assert h(SHORT) in url and h(SLUG) not in url
        assert fetch_remote(url).status == 200


def test_recents_feed_and_its_episodes(world):
    for slug in (SLUG, SHORT):
        db.upsert_episode(slug, EP, published_at=utc_now_iso())
    db.create_podcast('recents', 'local://recents', title='Recents', feed_type='recents')
    assert recents_feed.rebuild_recents_feed(db.get_podcast_by_slug('recents'))
    invalidate_feed_cache()
    resp = remote_get('/recents')
    assert resp.status == 200
    xml = body(resp).decode()
    links = instance_links(xml)
    assert links
    assert all('/recents/' in u or '/episodes/' in u for u in links)
    assert not [u for u in links if u.startswith(BASE)]
    for url in links:
        if '/episodes/' in url:
            assert re.search(r'/episodes/[0-9a-f]{16}/', url), url
        assert fetch_remote(url).status == 200, url


def test_recents_scoped_key_round_trip(world):
    for slug in (SLUG, SHORT):
        db.upsert_episode(slug, EP, published_at=utc_now_iso())
    db.create_podcast('recents', 'local://recents', title='Recents', feed_type='recents')
    assert recents_feed.rebuild_recents_feed(db.get_podcast_by_slug('recents'))
    invalidate_feed_cache()
    scoped = db.create_feed_subscriber_key('recents', 'Car')['token']
    xml = body(remote_get('/recents', key=scoped)).decode()
    assert KEY not in xml
    links = instance_links(xml)
    assert links
    for url in links:
        assert fetch_remote(url).status == 200, url


def test_a_feed_with_no_episodes(world):
    db.create_podcast('empty-show', 'local://empty-show', title='Empty', feed_type='local')
    storage.save_artwork('empty-show', _image(), 'image/jpeg')
    try:
        assert local_feed_builder.rebuild_local_feed('empty-show', db.get_podcast_by_slug('empty-show'))
        invalidate_feed_cache()
        resp = remote_get(f'/{h("empty-show")}')
        assert resp.status == 200
        links = instance_links(body(resp).decode())
        assert links and all(u.startswith(_identity().base + '/') for u in links)
        assert all(fetch_remote(u).status == 200 for u in links)
    finally:
        db.delete_podcast('empty-show')
        invalidate_feed_cache()


def test_remote_serving_answers_503_when_culvert_is_off(world):
    address, path = _identity(), f'/{h(SLUG)}'
    db.set_setting('culvert_enabled', 'false', is_default=False)
    resp = cd.dispatch(app, db, address.slug_key, 'GET', path, f'key={KEY}', {}, IP)
    assert resp.status == 503


def test_opml_through_culvert_has_remote_hashed_feed_urls(world):
    resp = remote_get('/opml/modified.opml')
    assert resp.status == 200
    xml = body(resp).decode()
    urls = re.findall(r'xmlUrl="([^"]+)"', xml)
    assert len(urls) >= len(SLUGS)
    assert all(u.startswith(_identity().base + '/') and BASE not in u for u in urls)
    assert f'{_identity().base}/{h(SLUG)}?key={KEY}' in urls
    for slug in SLUGS:
        assert SLUG not in ''.join(u for u in urls if h(slug) in u)
    original = remote_get('/opml/original.opml')
    assert original.status == 200
    assert BASE not in body(original).decode()


def test_local_opml_is_unchanged(world):
    resp = local_get('/opml/modified.opml')
    assert resp.status_code == 200
    assert f'xmlUrl="{BASE}/{SLUG}?key={KEY}"' in resp.get_data(as_text=True)


def test_non_empty_url_prefix(world):
    pfx = '/pods'
    db.set_setting('base_url', BASE + pfx, is_default=False)
    with patch.object(config, 'URL_PREFIX', pfx):
        for slug in SLUGS:
            local_feed_builder.rebuild_local_feed(slug, db.get_podcast_by_slug(slug))
        resp = remote_get(f'/{h(SLUG)}')
        assert resp.status == 200
        links = instance_links(body(resp).decode())
        assert links and all(pfx not in u and u.startswith(_identity().base + '/') for u in links)
        for url in links:
            assert fetch_remote(url).status == 200, url
        assert local_get(pfx + f'/{SLUG}').status_code == 200


def test_a_reset_address_changes_every_remote_link(world):
    old = set(instance_links(feed_xml(SLUG)))
    culvert_urls.forget_remote_address()
    reset_identity(db)
    new = set(instance_links(feed_xml(SLUG)))
    assert old and new and not old & new


@pytest.mark.parametrize('rss', [
    '', 'plain', '<![CDATA[a]]>', 'x<!--c-->y<![CDATA[d]]>z', '<![CDATA[open<!--c-->', '<!--open<![CDATA[d]]>',
    '<![CDATA[<!--]]>-->', ']]><![CDATA[a]]>-->',
])
def test_inert_sections_split_like_a_lazy_match(rss):
    lazy = re.compile(r'(<!\[CDATA\[.*?\]\]>|<!--.*?-->)', re.DOTALL)
    assert culvert_urls._split_inert(rss) == lazy.split(rss)


@pytest.mark.parametrize('rss, pieces', [
    ('<![CDATA[' * 200000, 1),
    ('<!--c-->' * 200000 + '<![CDATA[', 400001),
    ('<![CDATA[d]]>' * 200000 + '<!--', 400001),
])
def test_hostile_feeds_are_scanned_once(rss, pieces):
    started = time.monotonic()
    assert len(culvert_urls._split_inert(rss)) == pieces
    assert time.monotonic() - started < 2
