"""Every keyed link the renderers write is exactly a server link, for every key kind and with the media address."""
import re
from datetime import timedelta

import pytest
from flask import request

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from utils.time import utc_now

bootstrap('rendered_links_', secret_key='rendered-links-secret', passphrase='rendered-links-passphrase')

import database  # noqa: E402
import main_app.feeds as feeds_mod  # noqa: E402
import main_app.routes as routes_mod  # noqa: E402
import media_address  # noqa: E402
import recents_feed  # noqa: E402
from database.podcasts import RECENTS_SLUG  # noqa: E402
from local_feed_builder import _fetch_local_feed_episodes, build_local_feed_xml  # noqa: E402
from main_app import app, db as app_db  # noqa: E402
from server_links import is_server_link  # noqa: E402

BASE = 'https://your-server.example.com:8000'
MEDIA = 'https://media.example.org'
GLOBAL_KEY = 'e' * 64
IMAGE = b'\xff\xd8\xff\xe0' + bytes(64)
URL = re.compile(r'https?://[^\s"\'<>\]]+')
RFC822 = '%a, %d %b %Y %H:%M:%S +0000'
SUBSCRIBED, LOCAL, YOUTUBE = 'links-subscribed', 'links-local', 'links-youtube'
SLUGS = (SUBSCRIBED, LOCAL, YOUTUBE, RECENTS_SLUG)
EP = 'a1b2c3d4e5f6'
UPSTREAM = (
    '<?xml version="1.0"?><rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">'
    '<channel><title>Show</title><link>https://example.com/show</link><description>d</description>'
    f'<item><title>Ep</title><guid>g1</guid><pubDate>{(utc_now() - timedelta(hours=1)).strftime(RFC822)}</pubDate>'
    '<enclosure url="https://cdn.example.com/a.mp3" length="5" type="audio/mpeg"/></item></channel></rss>')


@pytest.fixture
def seeded(preserve_setting):
    database.Database._instance = app_db
    for key in ('base_url', 'feed_auth_enabled', 'feed_auth_key', 'app_password', 'artwork_watermark_enabled',
                'media_base_url', 'media_send_feed_keys', 'media_keys_origin'):
        preserve_setting(key)
    for key, value in (('base_url', BASE), ('feed_auth_enabled', 'true'), ('feed_auth_key', GLOBAL_KEY),
                       ('artwork_watermark_enabled', 'true'), ('app_password', '')):
        app_db.set_setting(key, value, is_default=False)
    storage = routes_mod.storage
    app_db.create_podcast(SUBSCRIBED, f'https://example.com/{SUBSCRIBED}.xml', 'Show')
    app_db.create_podcast(LOCAL, f'local://{LOCAL}', 'Archive', feed_type='local')
    app_db.create_podcast(YOUTUBE, f'youtube://{YOUTUBE}', 'Channel', feed_type='youtube')
    app_db.create_podcast(RECENTS_SLUG, 'recents://', 'Recents', feed_type='recents')
    assert storage.save_artwork(RECENTS_SLUG, IMAGE, 'image/jpeg')
    for slug in (SUBSCRIBED, LOCAL, YOUTUBE):
        assert storage.save_artwork(slug, IMAGE, 'image/jpeg')
        app_db.upsert_episode(slug, EP, original_url=f'https://cdn.example.com/{slug}.mp3', title='Ep', status='processed',
                              published_at='2026-09-10T00:00:00Z', processed_file=f'/{slug}.mp3', new_duration=100)
        app_db.upsert_episode(slug, EP, processed_version=2)
        storage.save_transcript_vtt(slug, EP, 'WEBVTT\n\n00:00.000 --> 00:01.000\nHi\n')
        storage.save_chapters_json(slug, EP, {'chapters': []})
        assert storage.save_episode_artwork(slug, EP, IMAGE, 'image/jpeg')
    app.config['TESTING'] = True
    yield app_db
    for slug in SLUGS:
        app_db.delete_podcast(slug)
    feeds_mod.invalidate_feed_cache()


def _render(slug):
    """The served document of a feed kind, keyed with the global key, exactly as its renderer writes it."""
    podcast = app_db.get_podcast_by_slug(slug)
    if slug == SUBSCRIBED:
        parsed = feeds_mod.rss_parser.parse_feed(UPSTREAM, source=slug)
        feeds_mod._render_and_save_served_rss(slug, UPSTREAM, parsed, podcast)
        return routes_mod.storage.get_rss(slug)
    if slug == RECENTS_SLUG:
        rows = app_db.get_recent_processed_episodes('2000-01-01T00:00:00Z', details=True)
        return recents_feed.build_recents_feed_xml(podcast, rows, storage=routes_mod.storage, db=app_db)
    episodes = _fetch_local_feed_episodes(app_db, podcast['id'], 500)
    return build_local_feed_xml(podcast, episodes, storage=routes_mod.storage, db=app_db)


def _keys():
    return {
        'global': GLOBAL_KEY,
        'subscriber': app_db.create_feed_subscriber_key(SUBSCRIBED, 'Phone')['token'],
        'device': issue_device(app_db, app_db.first_profile_id(), 'phone')['feed_key'],
    }


def _keyed(text, base):
    return [u for u in URL.findall(text.replace('&amp;', '&')) if u.startswith(base + '/') and media_address.has_feed_key(u)]


@pytest.mark.parametrize('slug', SLUGS)
@pytest.mark.parametrize('media', [False, True])
def test_every_keyed_link_under_the_server_or_media_base_is_a_server_link(seeded, slug, media):
    cached = _render(slug)
    assert _keyed(cached, BASE), slug  # the renderer wrote keyed links
    served_from = BASE
    if media:
        app_db.set_setting('media_base_url', MEDIA, is_default=False)
        media_address.record_keys_consent(app_db, True, MEDIA)
        served_from = MEDIA
    for kind, key in _keys().items():
        with app.test_request_context(f'/{slug}?key={key}'):
            request.view_args = {'slug': slug}
            personal = routes_mod._personalize_rss_for_key(cached)
            body = (media_address.move_file_links(personal, BASE, media_address.load_media_links(app_db), {}, slug)
                    if media else personal)
        links = _keyed(body, served_from)
        assert links, (slug, kind)
        assert all(is_server_link(u, served_from + '/', slug) for u in links), (slug, kind, [
            u for u in links if not is_server_link(u, served_from + '/', slug)])
        assert GLOBAL_KEY not in body or kind == 'global', (slug, kind)
        assert not _keyed(body, BASE) or not media, (slug, kind)
        for marker in ('/cover-minuspod', '.mp3', '.vtt', 'chapters.json') + (() if slug == SUBSCRIBED else ('/artwork',)):
            assert any(marker in u for u in links), (slug, kind, marker)  # every link kind the renderer can write is covered
