"""Authenticated feeds end-to-end (2.33.0): 401 enforcement on the public feed surface, admin/API
exemption, serve_rss self-heal, and the settings/feeds API lifecycle (enable, key exposure,
rotation, keyed URLs, OPML)."""
import io
import re
from unittest.mock import patch

import pytest
from PIL import Image

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('feedauth_test_', secret_key='feedauth-test-secret')

import database
from ad_chapters import ID3_CHAPTER_SOURCE_KEY
from database.podcasts import RECENTS_SLUG
from main_app import app, db as app_db, status_service
import main_app.feeds as feeds_mod
import main_app.routes as routes_mod
from rss_parser import RSSParser, RSS_RENDER_VERSION, render_marker

KEY = 'e' * 64
OTHER_KEY = 'f' * 64
BASE = 'http://localhost:8000'


pytestmark = pytest.mark.usefixtures('no_feed_fetch')


def _png() -> bytes:
    buf = io.BytesIO()
    Image.new('RGB', (300, 300), (255, 255, 255)).save(buf, 'PNG')
    return buf.getvalue()


def _cached_rss(slug, key=None):
    suffix = f'?key={key}' if key else ''
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->
{render_marker(BASE, key)}
<rss version="2.0"><channel><title>T</title>
<item><enclosure url="{BASE}/episodes/{slug}/abcdefabcdef.mp3{suffix}" type="audio/mpeg" /></item>
</channel></rss>"""


def _set_auth(db, enabled, key=KEY):
    db.set_setting('feed_auth_enabled', 'true' if enabled else 'false',
                   is_default=False)
    db.set_setting('feed_auth_key', key or '', is_default=False)


@pytest.fixture(autouse=True)
def _bind_db_singleton():
    """Pin the Database singleton to the instance main_app's routes read.

    Every test module resets Database._instance at import, so in a full-suite run
    get_database() would return a different instance (and data dir) than main_app.db,
    hiding API-written settings from the public-route feed key gate.
    """
    prev = database.Database._instance
    database.Database._instance = app_db
    yield
    _set_auth(app_db, False)  # never leak enabled state across tests
    database.Database._instance = prev


@pytest.fixture
def client():
    app_db.set_setting('app_password', '')
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def db():
    return app_db


@pytest.fixture
def recents_subscriber_feed(db):
    yield
    status_service.complete_job('recents-source', 'abcdef123456')
    db.delete_podcast('recents')
    db.delete_podcast('recents-source')
    feeds_mod.invalidate_feed_cache()


@pytest.fixture
def duration_cache_feed_cleanup(db):
    yield
    db.delete_podcast('duration-cache-feed')
    feeds_mod.invalidate_feed_cache()


def _seed_feed(db, slug, key=None):
    if not db.get_podcast_by_slug(slug):
        db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    routes_mod.storage.save_rss(slug, _cached_rss(slug, key))
    feeds_mod.invalidate_feed_cache()


# --- 401 matrix when enabled -------------------------------------------------

PUBLIC_PATHS = [
    '/auth-feed',
    '/episodes/auth-feed/abcdefabcdef.mp3',
    '/episodes/auth-feed/abcdefabcdef-v2.mp3',
    '/episodes/auth-feed/abcdefabcdef.vtt',
    '/episodes/auth-feed/abcdefabcdef/chapters.json',
    '/auth-feed/cover-minuspod.jpg',
    '/auth-feed/cover-minuspod-deadbeef.jpg',
    '/episodes/auth-feed/cover-minuspod.jpg',
]


@pytest.mark.parametrize('path', PUBLIC_PATHS)
def test_401_without_key(client, db, path):
    _set_auth(db, True)
    assert client.get(path).status_code == 401
    assert client.head(path).status_code == 401  # HEAD parity


@pytest.mark.parametrize('path', PUBLIC_PATHS)
def test_401_with_wrong_key(client, db, path):
    _set_auth(db, True)
    assert client.get(f'{path}?key={OTHER_KEY}').status_code == 401


def test_all_open_when_disabled(client, db):
    _set_auth(db, False)
    _seed_feed(db, 'open-feed')
    assert client.get('/open-feed').status_code == 200
    # unknown mp3 reaches the handler (404), not the key gate (401)
    assert client.get('/episodes/open-feed/abcdefabcdef.vtt').status_code == 404


def test_rss_200_with_key(client, db):
    _set_auth(db, True)
    _seed_feed(db, 'auth-feed', key=KEY)
    resp = client.get(f'/auth-feed?key={KEY}')
    assert resp.status_code == 200
    assert f'?key={KEY}' in resp.get_data(as_text=True)


def test_scoped_subscriber_rss_never_discloses_global_key(client, db):
    _set_auth(db, True)
    slug = 'subscriber-feed'
    _seed_feed(db, slug, key=KEY)
    cached = routes_mod.storage.get_rss(slug).replace(
        '</channel>',
        f'<image><url>{BASE}/{slug}/cover-minuspod-deadbeef-{KEY}.jpg</url></image></channel>',
    )
    routes_mod.storage.save_rss(slug, cached)
    scoped = db.create_feed_subscriber_key(slug, 'Phone')['token']
    assert db.verify_feed_subscriber_key(slug, scoped)

    response = client.get(f'/{slug}?key={scoped}')

    assert response.status_code == 200
    xml = response.get_data(as_text=True)
    assert KEY not in xml
    assert f'?key={scoped}' in xml
    assert response.headers['Referrer-Policy'] == 'no-referrer'
    assert client.get(
        f'/episodes/{slug}/aaaaaaaaaaaa.mp3?key={scoped}'
    ).status_code != 401


def test_scoped_subscriber_rewrites_unversioned_global_cover_key(client, db):
    _set_auth(db, True)
    slug = 'subscriber-unversioned'
    _seed_feed(db, slug, key=KEY)
    cached = routes_mod.storage.get_rss(slug).replace(
        '</channel>',
        f'<link>https://publisher.example/episodes/{slug}/item.mp3?key={OTHER_KEY}</link>'
        f'<image><url>https://publisher.example/{slug}/cover-minuspod-{OTHER_KEY}.jpg</url></image>'
        f'<image><url>{BASE}/{slug}/cover-minuspod-{KEY}.jpg</url></image></channel>',
    )
    routes_mod.storage.save_rss(slug, cached)
    scoped = db.create_feed_subscriber_key(slug, 'Phone')['token']

    response = client.get(f'/{slug}?key={scoped}')

    assert response.status_code == 200
    xml = response.get_data(as_text=True)
    assert f'https://publisher.example/episodes/{slug}/item.mp3?key={OTHER_KEY}' in xml
    assert f'https://publisher.example/{slug}/cover-minuspod-{OTHER_KEY}.jpg' in xml
    assert f'/cover-minuspod.jpg?key={scoped}' in xml
    assert f'/episodes/{slug}/abcdefabcdef.mp3?key={scoped}' in xml


@pytest.mark.parametrize('cover_prefix', [
    'cover-minuspod',
    'cover-minuspod-deadbeef',
])
def test_scoped_subscriber_rewrites_cover_on_episode_less_feed(
        client, db, monkeypatch, cover_prefix):
    _set_auth(db, True)
    monkeypatch.setenv('BASE_URL', BASE)
    slug = 'subscriber-empty'
    if not db.get_podcast_by_slug(slug):
        db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    routes_mod.storage.save_rss(
        slug,
        f'<?xml version="1.0" encoding="UTF-8"?>\n<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->\n'
        f'{render_marker(BASE, KEY)}\n'
        f'<rss><channel><image><url>{BASE}/{slug}/{cover_prefix}-{KEY}.jpg'
        f'</url></image></channel></rss>',
    )
    feeds_mod.invalidate_feed_cache()
    scoped = db.create_feed_subscriber_key(slug, 'Phone')['token']

    xml = client.get(f'/{slug}?key={scoped}').get_data(as_text=True)

    assert KEY not in xml
    assert f'{BASE}/{slug}/{cover_prefix}.jpg?key={scoped}' in xml


def test_scoped_subscriber_key_does_not_cross_feeds(client, db):
    _set_auth(db, True)
    _seed_feed(db, 'subscriber-a', key=KEY)
    _seed_feed(db, 'subscriber-b', key=KEY)
    scoped = db.create_feed_subscriber_key('subscriber-a', 'Phone')['token']

    assert client.get(f'/subscriber-b?key={scoped}').status_code == 401


def test_recents_subscriber_key_allows_only_current_recents_episode_assets(
        client, db, recents_subscriber_feed):
    _set_auth(db, True)
    source_slug = 'recents-source'
    episode_id = 'abcdef123456'
    _seed_feed(db, source_slug, key=KEY)
    db.create_podcast(RECENTS_SLUG, 'recents://', 'Recents', feed_type='recents')
    db.get_connection().execute(
        "UPDATE podcasts SET created_at = '2026-09-01T00:00:00Z' WHERE slug = ?",
        (RECENTS_SLUG,),
    )
    db.get_connection().commit()
    db.upsert_episode(
        source_slug, episode_id, original_url='https://example.com/item.mp3',
        title='Recent item', status='processed', processed_file='item.mp3',
        published_at='2026-09-10T00:00:00Z',
    )
    db.upsert_episode(
        source_slug, 'abcdef123457', original_url='https://example.com/old.mp3',
        title='Older item', status='processed', processed_file='old.mp3',
        published_at='2026-08-31T00:00:00Z',
    )
    db.upsert_episode(
        source_slug, 'abcdef123458', original_url='https://example.com/new.mp3',
        title='Unprocessed item', status='discovered',
        published_at='2026-09-10T00:00:00Z',
    )
    db.upsert_episode(
        source_slug, 'abcdef123459', original_url='https://example.com/later.mp3',
        title='Later item', status='processed', processed_file='later.mp3',
        published_at='2026-09-11T00:00:00Z',
    )
    db.update_podcast(RECENTS_SLUG, max_episodes=2)
    cached = _cached_rss(source_slug, KEY).replace('abcdefabcdef', episode_id)
    cached = cached.replace(
        '</channel>', f'<image><url>{BASE}/{RECENTS_SLUG}/cover-minuspod.jpg?key={KEY}'
        '</url></image></channel>',
    )
    routes_mod.storage.save_rss(RECENTS_SLUG, cached)
    feeds_mod.invalidate_feed_cache()
    scoped = db.create_feed_subscriber_key(RECENTS_SLUG, 'Phone')['token']
    recents = db.get_podcast_by_slug(RECENTS_SLUG)
    assert db.is_recent_processed_episode(
        source_slug, episode_id, recents['created_at'][:10],
    )

    rss = client.get(f'/{RECENTS_SLUG}?key={scoped}')
    assert rss.status_code == 200
    assert KEY not in rss.get_data(as_text=True)
    assert f'?key={scoped}' in rss.get_data(as_text=True)
    assert client.get(f'/{RECENTS_SLUG}/cover-minuspod.jpg?key={scoped}').status_code != 401
    assert client.get(
        f'/episodes/{source_slug}/{episode_id}.vtt?key={scoped}'
    ).status_code != 401
    assert client.get(f'/episodes/{source_slug}/fedcba654321.mp3?key={scoped}').status_code == 401
    assert client.get(f'/episodes/{source_slug}/abcdef123457.mp3?key={scoped}').status_code == 401
    assert client.get(f'/episodes/{source_slug}/abcdef123458.mp3?key={scoped}').status_code == 401
    assert client.get(f'/{source_slug}?key={scoped}').status_code == 401
    assert db.revoke_feed_subscriber_key(RECENTS_SLUG, scoped.split('.', 1)[0])
    assert client.get(f'/recents?key={scoped}').status_code == 401


def test_recents_key_asset_access_follows_item_limit(
        client, db, recents_subscriber_feed):
    _set_auth(db, True)
    source_slug = 'recents-source'
    _seed_feed(db, source_slug, key=KEY)
    db.create_podcast(RECENTS_SLUG, 'recents://', 'Recents', feed_type='recents')
    db.get_connection().execute(
        "UPDATE podcasts SET created_at = '2026-09-01T00:00:00Z' WHERE slug = ?",
        (RECENTS_SLUG,),
    )
    db.get_connection().commit()
    for ep_id, published in (('abcdef123401', '2026-09-10T00:00:00Z'),
                             ('abcdef123402', '2026-09-11T00:00:00Z')):
        db.upsert_episode(
            source_slug, ep_id, original_url=f'https://example.com/{ep_id}.mp3',
            title=ep_id, status='processed', processed_file=f'{ep_id}.mp3',
            published_at=published,
        )
    scoped = db.create_feed_subscriber_key(RECENTS_SLUG, 'Phone')['token']
    older = f'/episodes/{source_slug}/abcdef123401.vtt?key={scoped}'
    newer = f'/episodes/{source_slug}/abcdef123402.vtt?key={scoped}'

    db.update_podcast(RECENTS_SLUG, max_episodes=1)
    assert client.get(newer).status_code != 401
    assert client.get(older).status_code == 401

    db.update_podcast(RECENTS_SLUG, max_episodes=2)
    assert client.get(newer).status_code != 401
    assert client.get(older).status_code != 401


def test_mp3_with_valid_key_reaches_handler(client, db):
    _set_auth(db, True)
    _seed_feed(db, 'auth-feed', key=KEY)
    # Unknown episode: with a valid key the request passes the gate and gets
    # the handler's own answer (JIT flow), never the 401.
    resp = client.get(f'/episodes/auth-feed/aaaaaaaaaaaa.mp3?key={KEY}')
    assert resp.status_code != 401


def _set_public_processing(db, allowed):
    db.set_setting('allow_public_processing', 'true' if allowed else 'false',
                   is_default=False)


def test_public_request_cannot_start_processing_when_disabled(client, db):
    _set_auth(db, False)
    _set_public_processing(db, False)
    _seed_feed(db, 'public-feed')

    with patch('main_app.processing.start_background_processing') as start:
        response = client.get('/episodes/public-feed/abcdefabcdef.mp3')

    assert response.status_code == 503
    assert response.get_data(as_text=True) == 'Public requests cannot start episode processing'
    assert not start.called


def test_public_request_passes_gate_when_allowed(client, db):
    _set_auth(db, False)
    _set_public_processing(db, True)
    _seed_feed(db, 'public-feed')

    response = client.get('/episodes/public-feed/abcdefabcdef.mp3')

    assert 'Public requests cannot' not in response.get_data(as_text=True)


@pytest.mark.parametrize('allowed', [True, False])
def test_keyed_request_passes_gate_whatever_the_setting(client, db, allowed):
    _set_auth(db, True)
    _set_public_processing(db, allowed)
    _seed_feed(db, 'auth-feed', key=KEY)

    response = client.get(f'/episodes/auth-feed/abcdefabcdef.mp3?key={KEY}')

    assert response.status_code != 401
    assert 'Public requests cannot' not in response.get_data(as_text=True)


def test_allow_public_processing_api_round_trip(client, db):
    resp = client.put('/api/v1/settings/ad-detection',
                      json={'allowPublicProcessing': False})
    assert resp.status_code == 200
    assert db.get_setting('allow_public_processing') == 'false'
    settings = client.get('/api/v1/settings').get_json()
    assert settings['allowPublicProcessing'] == {'value': False, 'isDefault': False}
    assert 'allowPublicProcessing' in settings['defaults']

    client.put('/api/v1/settings/ad-detection', json={'allowPublicProcessing': True})
    assert client.get('/api/v1/settings').get_json()['allowPublicProcessing']['value'] is True


def test_cover_with_path_key_200(client, db):
    _set_auth(db, True)
    slug = 'auth-art'
    if not db.get_podcast_by_slug(slug):
        db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
    routes_mod.storage.save_artwork(slug, _png(), 'image/png',
                                    'https://example.com/a.png')
    version = routes_mod.storage.artwork_version(slug)
    assert client.get(
        f'/{slug}/cover-minuspod-{version}-{KEY}.jpg').status_code == 200
    assert client.get(
        f'/{slug}/cover-minuspod-{version}.jpg').status_code == 401


def test_admin_and_infra_paths_unaffected(client, db):
    _set_auth(db, True)
    assert client.get('/health').status_code == 200
    assert client.get('/favicon.ico').status_code == 200
    assert client.get('/apple-touch-icon.png').status_code == 200
    assert client.get('/api/v1/feeds').status_code == 200
    assert client.get('/api/v1/health').status_code == 200


# --- serve_rss self-heal ------------------------------------------------------

def test_serve_rss_self_heals_keyless_cache(client, db):
    _set_auth(db, True)
    slug = 'heal-feed'
    _seed_feed(db, slug, key=None)  # stale keyless cache

    def fake_refresh(s, url, force=False, lock_timeout=None):
        routes_mod.storage.save_rss(s, _cached_rss(s, KEY))
        return True

    with patch.object(feeds_mod, 'refresh_rss_feed',
                      side_effect=fake_refresh) as spy:
        resp = client.get(f'/{slug}?key={KEY}')
    assert resp.status_code == 200
    assert spy.called and spy.call_args.kwargs.get('force') is True
    assert f'?key={KEY}' in resp.get_data(as_text=True)


def test_serve_rss_no_refresh_when_key_matches(client, db):
    _set_auth(db, True)
    slug = 'heal-feed-ok'
    _seed_feed(db, slug, key=KEY)
    with patch.object(feeds_mod, 'refresh_rss_feed') as spy:
        assert client.get(f'/{slug}?key={KEY}').status_code == 200
    spy.assert_not_called()


def test_serve_rss_sends_no_cache_and_ignores_unknown_query(client, db):
    slug = 'cache-header-feed'
    _seed_feed(db, slug)
    with patch.object(feeds_mod, 'refresh_rss_feed'):
        plain = client.get(f'/{slug}')
        fresh = client.get(f'/{slug}?fresh=1')
    assert plain.status_code == fresh.status_code == 200
    assert plain.headers['Cache-Control'] == fresh.headers['Cache-Control'] == 'private, no-cache'
    assert plain.data == fresh.data


def test_serve_rss_repairs_unversioned_cache_with_processed_duration(
        client, db, duration_cache_feed_cleanup):
    slug = 'duration-cache-feed'
    source = """<?xml version="1.0"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel><title>Example Feed</title><link>https://example.com</link>
    <description>Example</description>
    <item><title>Example Episode</title><guid>episode-guid</guid>
      <enclosure url="https://example.com/audio.mp3" type="audio/mpeg" />
      <itunes:duration>44:01</itunes:duration>
    </item>
  </channel>
</rss>"""
    db.create_podcast(slug, 'https://example.com/feed.xml', 'Example Feed')
    episode_id = RSSParser().generate_episode_id(
        'https://example.com/audio.mp3', 'episode-guid')
    db.upsert_episode(
        slug, episode_id, status='processed', processed_file='processed.mp3',
        new_duration=2304, original_duration=2641,
        original_url='https://example.com/audio.mp3', title='Example Episode')
    routes_mod.storage.save_rss(slug, _cached_rss(slug).replace(
        f'<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->\n', ''))
    feeds_mod.invalidate_feed_cache()

    with patch.object(feeds_mod.rss_parser, 'fetch_feed_conditional',
                      return_value=(source, None, None)) as fetch:
        first = client.get(f'/{slug}')

    assert first.status_code == 200
    assert '<itunes:duration>2304</itunes:duration>' in first.get_data(as_text=True)
    cached = routes_mod.storage.get_rss(slug)
    assert f'minuspod-rss-render-version:{RSS_RENDER_VERSION}' in cached
    assert fetch.call_count == 1

    with patch.object(feeds_mod.rss_parser, 'fetch_feed_conditional',
                      side_effect=AssertionError('cache should be current')):
        second = client.get(f'/{slug}')
    assert second.status_code == 200
    assert '<itunes:duration>2304</itunes:duration>' in second.get_data(as_text=True)


# --- settings + feeds API lifecycle ------------------------------------------

def test_enable_via_api_generates_key_and_exposes_it(client, db):
    db.set_setting('feed_auth_key', '', is_default=False)
    _set_auth(db, False, key='')
    resp = client.put('/api/v1/settings/ad-detection',
                      json={'feedAuthEnabled': True})
    assert resp.status_code == 200
    key = db.get_setting('feed_auth_key')
    assert key and re.fullmatch(r'[0-9a-f]{64}', key)

    settings = client.get('/api/v1/settings').get_json()
    assert settings['feedAuthEnabled']['value'] is True
    assert settings['feedAuthKey'] == key
    assert settings['defaults']['feedAuthEnabled'] is False


def test_enable_rejects_non_boolean(client, db):
    # bool("false") is True: a stringly-typed disable request must 400, not
    # silently ENABLE enforcement and lock out every subscriber.
    _set_auth(db, False, key='')
    resp = client.put('/api/v1/settings/ad-detection',
                      json={'feedAuthEnabled': 'false'})
    assert resp.status_code == 400
    assert db.get_setting_bool('feed_auth_enabled', False) is False


def test_feed_urls_keyed_in_api_and_opml(client, db):
    _set_auth(db, True)
    _seed_feed(db, 'auth-feed', key=KEY)
    feeds = client.get('/api/v1/feeds').get_json()['feeds']
    assert feeds
    assert all(f'?key={KEY}' in f['feedUrl'] for f in feeds)

    opml = client.get('/api/v1/feeds/export-opml?mode=modified')
    assert opml.status_code == 200
    assert f'?key={KEY}' in opml.get_data(as_text=True)
    original = client.get('/api/v1/feeds/export-opml?mode=original')
    assert '?key=' not in original.get_data(as_text=True)


def test_episode_urls_keyed_in_api(client, db):
    _set_auth(db, True)
    slug, ep_id = 'auth-feed', 'abcdefabcdef'
    _seed_feed(db, slug, key=KEY)
    try:
        db.bulk_upsert_discovered_episodes(slug, [{
            'id': ep_id, 'title': 'Ep', 'url': 'https://example.com/e.mp3',
            'published': 'Mon, 01 Jan 2026 00:00:00 +0000', 'description': 'd'}])
        detail = client.get(f'/api/v1/feeds/{slug}/episodes/{ep_id}').get_json()
        assert f'?key={KEY}' in detail['processedUrl']
    finally:
        # The episode row would otherwise outlive the test and shift row order for later tests.
        db.delete_podcast(slug)
        feeds_mod.invalidate_feed_cache()


def test_regenerate_key_rotates_and_409_when_disabled(client, db):
    _set_auth(db, True, key=KEY)
    resp = client.post('/api/v1/settings/feed-auth/regenerate-key')
    assert resp.status_code == 200
    new_key = resp.get_json()['feedAuthKey']
    assert re.fullmatch(r'[0-9a-f]{64}', new_key) and new_key != KEY
    # old key rejected immediately on the public surface
    _seed_feed(db, 'auth-feed', key=new_key)
    assert client.get(f'/auth-feed?key={KEY}').status_code == 401
    assert client.get(f'/auth-feed?key={new_key}').status_code == 200

    _set_auth(db, False)
    assert client.post(
        '/api/v1/settings/feed-auth/regenerate-key').status_code == 409


def test_feed_auth_toggle_and_regenerate_bump_gpodder_counter(client, db):
    _set_auth(db, False, key='')
    before = db.get_setting_int('gpodder_change_seq')
    assert client.put('/api/v1/settings/ad-detection', json={'feedAuthEnabled': True}).status_code == 200
    assert db.get_setting_int('gpodder_change_seq') == before + 1
    assert client.post('/api/v1/settings/feed-auth/regenerate-key').status_code == 200
    assert db.get_setting_int('gpodder_change_seq') == before + 2
    assert client.put('/api/v1/settings/ad-detection', json={'feedAuthEnabled': True}).status_code == 200
    assert db.get_setting_int('gpodder_change_seq') == before + 2


def test_feeds_regenerate_endpoint(client, db):
    _set_auth(db, True)
    _seed_feed(db, 'auth-feed', key=None)
    with patch.object(feeds_mod.rss_parser, 'fetch_feed',
                      return_value=_cached_rss('auth-feed')):
        resp = client.post('/api/v1/feeds/regenerate')
    assert resp.status_code == 200
    body = resp.get_json()
    assert body['feedCount'] >= 1
    # the rebuild embedded the active key
    assert f'?key={KEY}' in routes_mod.storage.get_rss('auth-feed')


@pytest.fixture
def chapter_image_feed(db):
    slug, episode_id = 'chapter-image-feed', 'a1b2c3d4e5f6'
    _seed_feed(db, slug)
    db.upsert_episode(slug, episode_id, status='processed', processed_file='processed.mp3')
    data = _png()
    image_url = routes_mod.storage.save_chapter_image(slug, episode_id, data)
    routes_mod.storage.save_chapters_json(slug, episode_id, {
        'version': '1.2.0',
        'chapters': [
            {'startTime': 0, 'title': 'Topic', 'img': image_url},
            {'startTime': 30, 'title': 'Next', 'img': 'https://example.com/image.png'},
        ],
    })
    yield {'slug': slug, 'episodeId': episode_id, 'url': image_url, 'data': data}
    db.delete_episode_rows(slug, [episode_id], routes_mod.storage)
    db.delete_podcast(slug)


def test_public_chapter_json_excludes_chapter_set_provenance(client, chapter_image_feed):
    asset = chapter_image_feed
    stored = routes_mod.storage.get_chapters_json(asset['slug'], asset['episodeId'])
    stored[ID3_CHAPTER_SOURCE_KEY] = 'id3'
    routes_mod.storage.save_chapters_json(asset['slug'], asset['episodeId'], stored)
    response = client.get(f"/episodes/{asset['slug']}/{asset['episodeId']}/chapters.json")
    assert response.status_code == 200
    body = response.get_json(force=True)
    assert ID3_CHAPTER_SOURCE_KEY not in body
    assert body['version'] == stored['version']
    assert len(body['chapters']) == len(stored['chapters'])


def test_chapters_json_sends_no_cache(client, chapter_image_feed):
    asset = chapter_image_feed
    response = client.get(f"/episodes/{asset['slug']}/{asset['episodeId']}/chapters.json")
    assert response.status_code == 200
    assert response.headers['Cache-Control'] == 'private, no-cache'


def test_transcript_vtt_sends_no_cache(client, db):
    slug, episode_id = 'vtt-cache-feed', 'a1b2c3d4e5f6'
    _seed_feed(db, slug)
    db.upsert_episode(slug, episode_id, status='processed', processed_file='processed.mp3')
    routes_mod.storage.save_transcript_vtt(slug, episode_id, 'WEBVTT\n')
    try:
        response = client.get(f'/episodes/{slug}/{episode_id}.vtt')
        assert response.status_code == 200
        assert response.headers['Cache-Control'] == 'private, no-cache'
    finally:
        db.delete_episode_rows(slug, [episode_id], routes_mod.storage)
        db.delete_podcast(slug)


def test_chapter_images_enforce_feed_keys_and_safe_image_headers(client, db, chapter_image_feed):
    _set_auth(db, True)
    asset = chapter_image_feed
    assert client.get(asset['url']).status_code == 401
    assert client.get(f"{asset['url']}?key={OTHER_KEY}").status_code == 401
    response = client.get(f"{asset['url']}?key={KEY}")
    assert response.status_code == 200
    assert response.data == asset['data']
    assert response.mimetype == 'image/png'
    assert response.headers['X-Content-Type-Options'] == 'nosniff'
    assert response.headers['Content-Security-Policy'] == "default-src 'none'"
    assert response.headers['Access-Control-Allow-Origin'] == '*'
    assert 'Set-Cookie' not in response.headers
    head = client.head(f"{asset['url']}?key={KEY}")
    assert head.status_code == 200
    assert head.data == b''


@pytest.mark.parametrize('scoped', [False, True])
def test_chapter_json_propagates_only_the_supplied_key_to_local_images(
        client, db, chapter_image_feed, scoped):
    _set_auth(db, True)
    asset = chapter_image_feed
    key = db.create_feed_subscriber_key(asset['slug'], 'Player')['token'] if scoped else KEY
    with patch.object(routes_mod.rss_parser, '_resolved_base_url', return_value=BASE):
        response = client.get(f"/episodes/{asset['slug']}/{asset['episodeId']}/chapters.json?key={key}")
    assert response.status_code == 200
    chapters = response.get_json(force=True)['chapters']
    assert chapters[0]['img'] == f"{BASE}{asset['url']}?key={key}"
    assert chapters[1]['img'] == 'https://example.com/image.png'
    assert client.get(f"{asset['url']}?key={key}").status_code == 200
    if scoped:
        assert KEY not in response.get_data(as_text=True)
        assert db.revoke_feed_subscriber_key(asset['slug'], key.split('.', 1)[0])
        assert client.get(f"{asset['url']}?key={key}").status_code == 401


def test_chapter_json_has_keyless_local_images_when_feed_auth_is_off(
        client, db, chapter_image_feed):
    _set_auth(db, False)
    asset = chapter_image_feed
    with patch.object(routes_mod.rss_parser, '_resolved_base_url', return_value=BASE):
        response = client.get(f"/episodes/{asset['slug']}/{asset['episodeId']}/chapters.json?key={KEY}")
    assert response.get_json(force=True)['chapters'][0]['img'] == f"{BASE}{asset['url']}"
    assert client.get(asset['url']).status_code == 200


def test_chapter_image_rejects_another_feeds_subscriber_key(client, db, chapter_image_feed):
    _set_auth(db, True)
    slug = 'other-chapter-feed'
    _seed_feed(db, slug)
    key = db.create_feed_subscriber_key(slug, 'Other player')['token']
    try:
        assert client.get(f"{chapter_image_feed['url']}?key={key}").status_code == 401
    finally:
        db.delete_podcast(slug)


@pytest.mark.parametrize('filename', ['image.svg', '../escape.png', 'a' * 64 + '.webp'])
def test_chapter_image_route_rejects_unsafe_paths_and_formats(client, db, chapter_image_feed, filename):
    _set_auth(db, False)
    asset = chapter_image_feed
    response = client.get(f"/episodes/{asset['slug']}/{asset['episodeId']}/chapter-images/{filename}")
    assert response.status_code == 404


def test_processed_episode_delete_removes_images_but_retains_original(client, db, chapter_image_feed):
    asset = chapter_image_feed
    original = routes_mod.storage.get_original_path(asset['slug'], asset['episodeId'])
    original.write_bytes(b'original')
    count, freed_mb = db.delete_episodes(asset['slug'], [asset['episodeId']], routes_mod.storage, keep_original=True)
    assert count == 1
    assert freed_mb == len(asset['data']) / (1024 * 1024)
    assert original.read_bytes() == b'original'
    assert client.get(asset['url']).status_code == 404


def test_hard_episode_delete_removes_chapter_assets(client, db, chapter_image_feed):
    asset = chapter_image_feed
    assert db.delete_episode_rows(asset['slug'], [asset['episodeId']], routes_mod.storage) == 1
    assert client.get(asset['url']).status_code == 404
