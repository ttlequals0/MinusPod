"""feed_add_backfill_count: a newly added feed's newest N episodes are queued by its first successful discovery."""
import io
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('feed_add_backfill_test_')

import config_transfer
import main_app.feeds as feeds_mod
from main_app import app, db as main_db
from utils.time import utc_now
from youtube import discovery as yt_discovery

_RFC822 = '%a, %d %b %Y %H:%M:%S +0000'


def _episodes(ages_hours, titles=None):
    now = utc_now()
    return [{
        'id': f'ep-{i}', 'title': (titles[i] if titles else f'Episode {i}'),
        'url': f'https://example.com/ep-{i}.mp3', 'description': '',
        'published': (now - timedelta(hours=age)).strftime(_RFC822),
    } for i, age in enumerate(ages_hours)]


def _rss(ages_hours):
    now = utc_now()
    items = ''.join(
        f'<item><title>Episode {i}</title><guid>guid-{i}</guid>'
        f'<pubDate>{(now - timedelta(hours=age)).strftime(_RFC822)}</pubDate>'
        f'<enclosure url="https://example.com/ep-{i}.mp3" length="1" type="audio/mpeg"/></item>'
        for i, age in enumerate(ages_hours))
    return (f'<?xml version="1.0"?><rss version="2.0"><channel><title>Show</title>'
            f'<description>d</description>{items}</channel></rss>').encode()


@pytest.fixture
def settings(preserve_setting):
    for key in ('feed_add_backfill_count', 'auto_process_enabled', 'dormant_feed_days'):
        preserve_setting(key)
    main_db.set_setting('auto_process_enabled', 'true', is_default=False)
    main_db.set_setting('dormant_feed_days', '0', is_default=False)
    main_db.set_setting('feed_add_backfill_count', '0', is_default=False)


@pytest.fixture
def slug(request, settings):
    name = f"backfill-{request.node.name.replace('_', '-')[:40]}"
    main_db.create_podcast(name, f'https://example.com/{name}.xml', 'Backfill Test',
                           backfill_pending=True)
    yield name
    main_db.delete_podcast(name)


def _queued(slug):
    rows = main_db.get_connection().execute(
        """SELECT q.episode_id FROM auto_process_queue q
           JOIN podcasts p ON p.id = q.podcast_id WHERE p.slug = ?""", (slug,)).fetchall()
    return {r[0] for r in rows}


def _pending(slug):
    return main_db.get_podcast_row(slug)['backfill_pending']


def _discover(slug, episodes):
    podcast = main_db.get_podcast_row(slug)
    with patch.object(feeds_mod.rss_parser, 'extract_episodes', return_value=episodes):
        return feeds_mod._discover_and_queue(slug, podcast, b'', MagicMock(), None)


def _set_count(value):
    main_db.set_setting('feed_add_backfill_count', str(value), is_default=False)


def _refresh(slug, body):
    """One full refresh against a canned feed body (None simulates a failed fetch)."""
    fetched = (body.decode(), None, None) if body else (None, None, None)
    with patch.object(feeds_mod.rss_parser, 'fetch_feed_conditional', return_value=fetched), \
            patch.object(feeds_mod.storage, 'download_artwork'), \
            patch('main_app.feeds._build_and_save_served_rss'):
        return feeds_mod.refresh_rss_feed(slug, f'https://example.com/{slug}.xml', force=True)


class TestBackfillQueueing:
    def test_default_zero_queues_only_the_recent_window(self, slug):
        _discover(slug, _episodes([1, 500, 600, 700]))
        assert _queued(slug) == {'ep-0'}

    def test_newest_n_of_old_episodes(self, slug):
        _set_count(3)
        _discover(slug, _episodes([700, 700 - 100, 900, 800, 1000, 1100, 1200, 1300, 1400, 1500]))
        assert _queued(slug) == {'ep-0', 'ep-1', 'ep-3'}

    def test_recent_episodes_count_toward_n(self, slug):
        _set_count(3)
        _discover(slug, _episodes([1, 2, 500, 600, 700, 800, 900, 1000, 1100, 1200]))
        assert _queued(slug) == {'ep-0', 'ep-1', 'ep-2'}

    def test_recent_beyond_n_still_queued_by_age_rule(self, slug):
        _set_count(1)
        _discover(slug, _episodes([1, 2, 3, 500]))
        assert _queued(slug) == {'ep-0', 'ep-1', 'ep-2'}

    def test_filtered_episodes_do_not_count(self, slug):
        _set_count(2)
        main_db.update_podcast(slug, title_skip_patterns=json.dumps(['Trailer*']))
        titles = ['Trailer A', 'Trailer B', 'Show 1', 'Show 2', 'Show 3']
        _discover(slug, _episodes([500, 510, 520, 530, 540], titles))
        assert _queued(slug) == {'ep-2', 'ep-3'}

    def test_global_auto_process_off_queues_nothing(self, slug):
        _set_count(3)
        main_db.set_setting('auto_process_enabled', 'false', is_default=False)
        _discover(slug, _episodes([1, 500, 600]))
        assert _queued(slug) == set()
        assert _pending(slug) == 1

    def test_feed_override_off_queues_nothing(self, slug):
        _set_count(3)
        main_db.update_podcast(slug, auto_process_override='false')
        _discover(slug, _episodes([1, 500, 600]))
        assert _queued(slug) == set()
        assert _pending(slug) == 1

    def test_marker_cleared_after_discovery_even_when_count_is_zero(self, slug):
        assert _pending(slug) == 1
        _discover(slug, _episodes([500]))
        assert _pending(slug) == 0


class TestMarkerLifecycle:
    def test_failed_first_fetch_keeps_marker_then_next_refresh_backfills_once(self, slug):
        _set_count(2)
        body = _rss([500, 600, 700])
        assert not _refresh(slug, None).success
        assert _pending(slug) == 1
        assert _queued(slug) == set()
        assert _refresh(slug, body).success
        assert _pending(slug) == 0
        assert len(_queued(slug)) == 2

    def test_second_successful_refresh_applies_nothing(self, slug):
        _set_count(2)
        body = _rss([500, 600, 700, 800])
        _refresh(slug, body)
        first = _queued(slug)
        assert len(first) == 2
        main_db.get_connection().execute("DELETE FROM auto_process_queue")
        main_db.get_connection().commit()
        _refresh(slug, body)
        assert _queued(slug) == set()

    def test_setting_raised_between_add_and_first_refresh_is_honoured(self, slug):
        _set_count(0)
        _set_count(3)
        _refresh(slug, _rss([500, 600, 700, 800, 900]))
        assert len(_queued(slug)) == 3

    def test_rss_marker_survives_auto_process_off_and_backfills_once_it_is_on(self, slug):
        _set_count(2)
        body = _rss([500, 600, 700])
        main_db.update_podcast(slug, auto_process_override='false')
        assert _refresh(slug, body).success
        assert _pending(slug) == 1
        assert _queued(slug) == set()
        main_db.update_podcast(slug, auto_process_override='true')
        assert _refresh(slug, body).success
        assert _pending(slug) == 0
        assert len(_queued(slug)) == 2

    def test_youtube_marker_survives_auto_process_off_and_backfills_once_it_is_on(self, settings):
        name = 'backfill-youtube'
        main_db.create_podcast(name, 'youtube://playlist/PL1', 'YT', feed_type='youtube', backfill_pending=True)
        main_db.update_podcast(name, youtube_source_kind='playlist', youtube_source_id='PL1',
                               auto_process_override='false')
        main_db.set_setting('youtube_enabled', 'true', is_default=False)
        _set_count(2)
        videos = [{'id': f'vid00000000{i}', 'video_id': f'vid00000000{i}', 'url': f'https://www.youtube.com/watch?v={i}',
                   'title': f'Video {i}', 'description': '', 'artwork_url': None, 'episode_number': None,
                   'rss_duration': 60.0, 'upstream_chapters_url': None, 'upstream_transcript_url': None,
                   'upstream_transcript_type': None,
                   'published': (utc_now() - timedelta(hours=500 + 100 * i)).isoformat()} for i in range(3)]

        def refresh():
            with patch.object(yt_discovery, 'list_videos', return_value=videos), \
                    patch.object(feeds_mod, 'rebuild_youtube_feed', return_value=True):
                return feeds_mod.refresh_rss_feed(name, 'youtube://playlist/PL1', force=True)

        def waiting():
            return {v['id'] for v in videos if main_db.get_episode(name, v['id'])['sb_state'] == 'waiting'}

        try:
            assert refresh().success
            assert _pending(name) == 1
            assert waiting() == set()
            main_db.update_podcast(name, auto_process_override='true')
            assert refresh().success
            assert _pending(name) == 0
            assert len(waiting()) == 2
        finally:
            main_db.delete_podcast(name)

    def test_existing_feed_without_marker_never_backfills(self, settings):
        name = 'backfill-existing'
        main_db.create_podcast(name, 'https://example.com/existing.xml', 'Existing')
        try:
            _set_count(3)
            _refresh(name, _rss([500, 600, 700, 800]))
            assert _queued(name) == set()
        finally:
            main_db.delete_podcast(name)

    def test_truncated_body_discovery_applies_and_clears_marker(self, slug):
        _set_count(2)
        body = _rss([500, 600, 700, 800])
        third = body.index(b'<item>', body.index(b'guid-1'))
        cut = body[:third] + b'<item><title>Epi'
        with patch.object(feeds_mod.rss_parser, 'fetch_feed_conditional', return_value=(cut.decode(), None, None)), \
                patch.object(feeds_mod.storage, 'download_artwork'):
            feeds_mod.refresh_rss_feed(slug, f'https://example.com/{slug}.xml', force=True)
        assert len(_queued(slug)) == 2
        assert _pending(slug) == 0


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        with c.session_transaction() as sess:
            sess['authenticated'] = True
        c.get('/api/v1/auth/status')
        yield c


def _csrf(client):
    for cookie in client._cookies.values():
        if cookie.key == 'minuspod_csrf':
            return {'X-CSRF-Token': cookie.value}
    return {}


class TestMarkerIsSetByAddPaths:
    def test_add_feed_sets_marker(self, client, settings):
        with patch('api.feeds.validate_feed_source_url'), patch('main_app.feeds.refresh_rss_feed'):
            resp = client.post('/api/v1/feeds', json={
                'sourceUrl': 'https://example.com/backfill-add.xml', 'slug': 'backfill-add'},
                headers=_csrf(client))
        try:
            assert resp.status_code == 201, resp.get_json()
            assert _pending('backfill-add') == 1
            payload = json.dumps(client.get('/api/v1/feeds/backfill-add').get_json()).lower()
            assert 'backfill_pending' not in payload and 'backfillpending' not in payload
        finally:
            main_db.delete_podcast('backfill-add')

    def test_opml_import_of_eight_feeds_backfills_each_on_its_own_first_refresh(self, client, settings):
        _set_count(2)
        names = [f'backfill-opml-{n}' for n in range(8)]
        outlines = ''.join(
            f'<outline text="Backfill Opml {n}" xmlUrl="https://example.com/o{n}.xml"/>' for n in range(8))
        opml = f'<?xml version="1.0"?><opml version="2.0"><body>{outlines}</body></opml>'.encode()
        with patch('api.feeds.validate_feed_source_url'), patch('main_app.feeds.refresh_rss_feed'):
            resp = client.post('/api/v1/feeds/import-opml',
                               data={'opml': (io.BytesIO(opml), 'feeds.opml')},
                               headers=_csrf(client), content_type='multipart/form-data')
        try:
            assert resp.status_code == 201, resp.get_json()
            assert all(_pending(n) == 1 for n in names)
            for name in names:
                assert _refresh(name, _rss([500, 600, 700])).success
                assert len(_queued(name)) == 2, name
                assert _pending(name) == 0
        finally:
            for name in names:
                main_db.delete_podcast(name)

    def test_config_import_feed_never_backfills(self, settings):
        name = 'backfill-config-import'
        with main_db.transaction() as conn:
            main_db.create_podcast(name, 'https://example.com/ci.xml', 'Config Import',
                                   'subscribed', conn=conn)
        try:
            assert _pending(name) == 0
            with patch('main_app.feeds.refresh_rss_feed',
                       return_value=feeds_mod.RefreshOutcome(True, 'refreshed')):
                config_transfer._after_feed_commit(main_db, [name], [], {name}, {})
            _set_count(3)
            _refresh(name, _rss([500, 600, 700, 800]))
            assert _queued(name) == set()
        finally:
            main_db.delete_podcast(name)


class TestMigration:
    def test_existing_rows_gain_column_with_zero_and_none_are_lost(self, temp_db):
        temp_db.create_podcast('migrate-a', 'https://example.com/a.xml', 'A')
        temp_db.create_podcast('migrate-b', 'https://example.com/b.xml', 'B')
        conn = temp_db.get_connection()
        conn.execute("ALTER TABLE podcasts DROP COLUMN backfill_pending")
        conn.commit()
        before = conn.execute("SELECT slug, source_url, title FROM podcasts ORDER BY slug").fetchall()

        temp_db._run_schema_migrations()

        assert conn.execute("SELECT slug, source_url, title FROM podcasts ORDER BY slug").fetchall() == before
        assert {r[0] for r in conn.execute("SELECT backfill_pending FROM podcasts")} == {0}


class TestBackfillSettingApi:
    def test_get_exposes_value_and_default(self, client, preserve_setting):
        preserve_setting('feed_add_backfill_count')
        body = client.get('/api/v1/settings').get_json()
        assert body['feedAddBackfillCount']['value'] == 0
        assert body['defaults']['feedAddBackfillCount'] == 0

    @pytest.mark.parametrize('value', [0, 1, 25])
    def test_put_accepts_bounds(self, client, preserve_setting, value):
        preserve_setting('feed_add_backfill_count')
        resp = client.put('/api/v1/settings/ad-detection', json={'feedAddBackfillCount': value},
                          headers=_csrf(client))
        assert resp.status_code == 200
        assert client.get('/api/v1/settings').get_json()['feedAddBackfillCount']['value'] == value

    @pytest.mark.parametrize('value', [26, -1, 1.5, '3', True, None])
    def test_put_rejects_invalid(self, client, preserve_setting, value):
        preserve_setting('feed_add_backfill_count')
        resp = client.put('/api/v1/settings/ad-detection', json={'feedAddBackfillCount': value},
                          headers=_csrf(client))
        assert resp.status_code == 400
        assert 'feedAddBackfillCount' in resp.get_json()['error']
