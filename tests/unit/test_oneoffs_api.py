import io
import os
import sqlite3
import sys
import tempfile
from datetime import timedelta
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='oneoffs-api-test-'))

from utils.time import parse_iso_utc, utc_now
from youtube.discovery import _ids
from youtube.discovery import DiscoveryError, SourceNotFound, VideoNotReady

URL = '/api/v1/youtube/one-offs'
SLUG = 'one-offs'


def _authed(client):
    with client.session_transaction() as sess:
        sess['authenticated'] = True
    client.get('/api/v1/auth/status')


def _csrf(client):
    for cookie in client._cookies.values():
        if cookie.key == 'minuspod_csrf':
            return {'X-CSRF-Token': cookie.value}
    return {}


def _video(video_id='aaaaaaaaaaa', author='Example Channel'):
    return {
        'id': _ids.generate_episode_id(f'https://www.youtube.com/watch?v={video_id}', f'yt:{video_id}'),
        'video_id': video_id, 'url': f'https://www.youtube.com/watch?v={video_id}',
        'title': f'Video {video_id}', 'published': '2026-01-01T00:00:00Z', 'description': 'About',
        'artwork_url': None, 'episode_number': None, 'rss_duration': 600.0,
        'upstream_chapters_url': None, 'upstream_transcript_url': None, 'upstream_transcript_type': None,
        'author': author,
    }


@pytest.fixture
def client(app_client):
    from api import get_database, limiter
    limiter.reset()
    db = get_database()
    db.delete_podcast(SLUG)
    db.set_setting('youtube_enabled', 'true', is_default=False)
    _authed(app_client)
    yield app_client
    db.delete_podcast(SLUG)
    limiter.reset()


def _add(client, url='https://youtu.be/aaaaaaaaaaa', **extra):
    return client.post(URL, json={'url': url, **extra}, headers=_csrf(client))


def _lookup(video_id='aaaaaaaaaaa', **kw):
    return patch('api.youtube.discovery.fetch_one_off', side_effect=lambda db, vid: _video(vid, **kw))


def _db():
    from api import get_database
    return get_database()


def test_first_add_creates_feed_and_episode(client):
    with _lookup():
        resp = _add(client)
    body = resp.get_json()
    assert resp.status_code == 201, body
    assert body['created'] is True and body['feedCreated'] is True and body['feedSlug'] == SLUG
    assert body['episode']['author'] == 'Example Channel'
    feed = _db().get_podcast_by_slug(SLUG)
    assert feed['youtube_source_kind'] == 'oneoff' and feed['only_expose_processed_episodes'] == 1
    assert feed['title_prefix_author'] == 1 and feed['title'] == 'One-offs'
    assert _db().get_episode(SLUG, body['episode']['id'])['author'] == 'Example Channel'
    feeds = client.get('/api/v1/feeds?includeLatestEpisodes=true').get_json()['feeds']
    dashboard = next(item for item in feeds if item['slug'] == SLUG)
    assert dashboard['youtubeSourceKind'] == 'oneoff'
    assert dashboard['latestEpisodes'][0]['author'] == body['episode']['author']


def test_title_used_only_on_creation(client):
    with _lookup():
        _add(client, title='Mine')
        _add(client, 'https://youtu.be/bbbbbbbbbbb', title='Other')
    assert _db().get_podcast_by_slug(SLUG)['title'] == 'Mine'


@pytest.mark.parametrize('url', [
    'https://www.youtube.com/watch?v=ccccccccccc', 'https://youtu.be/ddddddddddd',
    'https://www.youtube.com/shorts/eeeeeeeeeee', 'https://www.youtube.com/live/fffffffffff'])
def test_each_link_form(client, url):
    with _lookup():
        resp = _add(client, url)
    assert resp.status_code == 201, resp.get_json()


def test_watch_link_with_playlist_param_adds_the_video(client):
    with _lookup() as fetch:
        resp = _add(client, 'https://www.youtube.com/watch?v=ggggggggggg&list=PLabcdefghijklmnop')
    assert resp.status_code == 201, resp.get_json()
    assert fetch.call_args[0][1] == 'ggggggggggg'


@pytest.mark.parametrize('url', [
    'https://www.youtube.com/playlist?list=PLabcdefghijklmnop',
    'https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv', 'https://www.youtube.com/@example-channel', 'nonsense'])
def test_playlist_channel_handle_rejected(client, url):
    with _lookup() as fetch:
        resp = _add(client, url)
    assert resp.status_code == 400 and resp.get_json()['error'] == 'Not a single YouTube video link'
    fetch.assert_not_called()


def test_same_video_twice_returns_existing(client):
    with _lookup() as fetch:
        first = _add(client)
        second = _add(client)
    fetch.assert_called_once()
    assert first.status_code == 201 and second.status_code == 200
    body = second.get_json()
    assert body['created'] is False and body['feedCreated'] is False
    assert len(_db().get_episodes(SLUG)[0]) == 1


def test_concurrent_first_adds(client):
    real = _db().create_podcast

    def racing(slug, *args, **kwargs):
        kwargs.pop('conn', None)
        real(slug, *args, **kwargs)
        _db().update_podcast(slug, youtube_source_kind='oneoff', youtube_source_id=slug)
        raise sqlite3.IntegrityError('UNIQUE constraint failed: podcasts.slug')

    with _lookup(), patch.object(type(_db()), 'create_podcast', side_effect=racing):
        resp = _add(client)
    assert resp.status_code in (200, 201), resp.get_json()
    with _lookup():
        assert _add(client, 'https://youtu.be/bbbbbbbbbbb').status_code == 201
    assert sum(1 for p in _db().get_all_podcasts() if p['slug'] == SLUG) == 1


def test_readd_after_retention_reschedules(client):
    from api import get_storage
    with _lookup():
        eid = _add(client).get_json()['episode']['id']
    db = _db()
    db.upsert_episode(SLUG, eid, status='processed', processed_file=f'{eid}.mp3')
    db.update_episode_sponsorblock(SLUG, eid, sb_state='done', sb_next_check_at=None)
    assert db.delete_episodes(SLUG, [eid], get_storage())[0] == 1
    with _lookup():
        resp = _add(client)
    assert resp.status_code == 200 and resp.get_json()['created'] is False
    assert db.get_episode(SLUG, eid)['sb_state'] == 'waiting'


def test_processed_episode_not_rescheduled(client):
    with _lookup():
        eid = _add(client).get_json()['episode']['id']
    _db().get_connection().execute("UPDATE episodes SET status='processed' WHERE episode_id=?", (eid,))
    _db().get_connection().commit()
    with _lookup(), patch('api.youtube.watch.schedule_new_episode') as sched:
        resp = _add(client)
    assert resp.status_code == 200
    sched.assert_not_called()


def test_waiting_episode_not_double_scheduled(client):
    with _lookup():
        _add(client)
    with _lookup(), patch('api.youtube.watch.schedule_new_episode') as sched:
        _add(client)
    sched.assert_not_called()


def test_new_episode_gets_a_sponsorblock_wait(client):
    with _lookup():
        eid = _add(client).get_json()['episode']['id']
    assert _db().get_episode(SLUG, eid)['sb_state'] == 'waiting'


def test_schedules_with_auto_process_off(client):
    with _lookup():
        _add(client)
    db = _db()
    db.update_podcast(SLUG, auto_process_override='false')
    assert db.auto_process_block(SLUG) == 'disabled'
    with _lookup():
        eid = _add(client, 'https://youtu.be/bbbbbbbbbbb').get_json()['episode']['id']
    row = db.get_episode(SLUG, eid)
    assert row['sb_state'] == 'waiting'
    assert row['reprocess_requested_at']


def test_invalid_payloads_return_400(client):
    for body in ([URL], {'url': 'https://[youtube.com'}, {'url': 'https://youtu.be/aaaaaaaaaaa', 'title': []}):
        assert client.post(URL, json=body, headers=_csrf(client)).status_code == 400


def test_live_video_409(client):
    with patch('api.youtube.discovery.fetch_one_off', side_effect=VideoNotReady('live')):
        resp = _add(client)
    assert resp.status_code == 409
    assert resp.get_json()['error'] == 'This video is live or upcoming. Add it after the stream has ended.'
    assert _db().get_podcast_by_slug(SLUG) is None


def test_missing_video_404(client):
    with patch('api.youtube.discovery.fetch_one_off', side_effect=SourceNotFound('Video not found or private')):
        assert _add(client).status_code == 404


def test_discovery_error_502(client):
    with patch('api.youtube.discovery.fetch_one_off', side_effect=DiscoveryError('boom')):
        resp = _add(client)
    assert resp.status_code == 502 and resp.get_json()['error'].startswith('Could not look up that YouTube video')


def test_slug_taken_by_other_feed_409(client):
    _db().create_podcast(SLUG, 'https://example.com/feed.xml', 'Example Show')
    with _lookup() as fetch:
        resp = _add(client)
    assert resp.status_code == 409
    assert resp.get_json()['error'] == 'A feed already uses the address one-offs'
    fetch.assert_not_called()


def test_youtube_disabled(client):
    _db().set_setting('youtube_enabled', 'false', is_default=False)
    with _lookup() as fetch:
        resp = _add(client)
    assert resp.status_code == 200
    assert resp.get_json() == {'enabled': False, 'created': False, 'episode': None}
    fetch.assert_not_called()
    assert _db().get_podcast_by_slug(SLUG) is None


@pytest.mark.parametrize('payload', [[], {'slug': [], 'feedType': 'youtube'}, {'sourceUrl': []}])
def test_feed_creation_rejects_invalid_json_fields(client, payload):
    resp = client.post('/api/v1/feeds', json=payload, headers=_csrf(client))
    assert resp.status_code == 400


def test_slug_reserved_in_all_create_paths(client):
    h = _csrf(client)
    sub = client.post('/api/v1/feeds', json={'sourceUrl': 'https://example.com/feed.xml', 'slug': SLUG}, headers=h)
    yt = client.post('/api/v1/feeds', json={'feedType': 'youtube', 'sourceKind': 'playlist',
                                            'sourceId': 'PLabcdefghijklmnop', 'title': 'One-offs', 'slug': SLUG},
                     headers=h)
    local = client.post('/api/v1/feeds', json={'feedType': 'local', 'title': 'One-offs', 'slug': SLUG}, headers=h)
    opml = '<opml><body><outline text="One-offs" xmlUrl="https://example.com/feed.xml"/></body></opml>'
    with patch('api.feeds.validate_feed_source_url'):
        imported = client.post('/api/v1/feeds/import-opml', headers=h, content_type='multipart/form-data',
                               data={'opml': (io.BytesIO(opml.encode()), 'feeds.opml')})
    assert sub.status_code == yt.status_code == local.status_code == 400
    assert imported.status_code == 200 and imported.get_json()['feeds']['failed'][0]['error'].endswith('one-offs feed')
    assert _db().get_podcast_by_slug(SLUG) is None


def test_patch_prefix_on_oneoffs(client):
    with _lookup():
        _add(client)
    with patch('main_app.feeds.refresh_rss_feed'):
        resp = client.patch(f'/api/v1/feeds/{SLUG}', json={'prefixTitlesWithChannel': False}, headers=_csrf(client))
    assert resp.status_code == 200, resp.get_json()
    assert _db().get_podcast_by_slug(SLUG)['title_prefix_author'] == 0
    assert client.get(f'/api/v1/feeds/{SLUG}').get_json()['prefixTitlesWithChannel'] is False


def test_patch_prefix_on_other_feed_400(client):
    _db().create_podcast('example-show', 'https://example.com/feed.xml', 'Example Show')
    try:
        resp = client.patch('/api/v1/feeds/example-show', json={'prefixTitlesWithChannel': True}, headers=_csrf(client))
        assert resp.status_code == 400
        assert client.get('/api/v1/feeds/example-show').get_json()['prefixTitlesWithChannel'] is None
    finally:
        _db().delete_podcast('example-show')


def test_feed_json_reports_kind_and_prefix(client):
    with _lookup():
        _add(client)
    body = client.get(f'/api/v1/feeds/{SLUG}').get_json()
    assert body['youtubeSourceKind'] == 'oneoff' and body['prefixTitlesWithChannel'] is True


def _same_title(video_id, **kw):
    return {**_video(video_id, **kw), 'title': 'Same Title'}


def test_different_videos_with_same_title_and_date_are_both_added(client):
    with patch('api.youtube.discovery.fetch_one_off', side_effect=lambda db, vid: _same_title(vid)):
        first = _add(client)
        second = _add(client, 'https://youtu.be/bbbbbbbbbbb')
    assert first.status_code == 201, first.get_json()
    assert second.status_code == 201, second.get_json()
    assert len(_db().get_episodes(SLUG)[0]) == 2


def test_episode_is_dated_by_when_it_was_added(client):
    old = {**_video(), 'published': '2019-03-04T05:06:07Z'}
    with patch('api.youtube.discovery.fetch_one_off', return_value=old), \
            patch('api.youtube.watch.schedule_new_episode') as sched:
        body = _add(client).get_json()
    stored = parse_iso_utc(_db().get_episode(SLUG, body['episode']['id'])['published_at'])
    assert abs((utc_now() - stored).total_seconds()) < 10
    assert sched.call_args.args[4] == parse_iso_utc('2019-03-04T05:06:07Z')


def test_readding_a_link_keeps_its_published_time(client):
    with _lookup():
        eid = _add(client).get_json()['episode']['id']
    _db().get_connection().execute(
        "UPDATE episodes SET published_at='2024-05-06T07:08:09Z' WHERE episode_id=?", (eid,))
    _db().get_connection().commit()
    with _lookup():
        assert _add(client).status_code == 200
    assert _db().get_episode(SLUG, eid)['published_at'] == '2024-05-06T07:08:09Z'


def test_later_add_is_listed_first(client):
    times = iter([utc_now() - timedelta(minutes=5), utc_now()] * 4)
    with _lookup(), patch('api.youtube.utc_now', side_effect=lambda: next(times)):
        first = _add(client).get_json()['episode']['id']
        second = _add(client, 'https://youtu.be/bbbbbbbbbbb').get_json()['episode']['id']
    rows = _db().get_episodes(SLUG, sort_by='published_at', sort_dir='desc')[0]
    assert [r['episode_id'] for r in rows] == [second, first]


def test_processing_upsert_without_artwork_keeps_the_stored_cover(client):
    art = 'https://i.ytimg.com/vi/aaaaaaaaaaa/maxresdefault.jpg'
    with patch('api.youtube.discovery.fetch_one_off', side_effect=lambda db, vid: {**_video(vid), 'artwork_url': art}):
        episode = _add(client).get_json()['episode']
    # The queue worker and reprocess routes start processing with artwork_url=None.
    _db().upsert_episode(SLUG, episode['id'], original_url='https://www.youtube.com/watch?v=aaaaaaaaaaa',
                         title='Video aaaaaaaaaaa', description='About', artwork_url=None, status='processing')
    listed = client.get(f'/api/v1/feeds/{SLUG}/episodes').get_json()['episodes'][0]
    detail = client.get(f'/api/v1/feeds/{SLUG}/episodes/{episode["id"]}').get_json()
    for body in (episode, listed, detail):
        assert body['artworkUrl'] == art
        assert body['artworkThumbUrl'].startswith(f'/api/v1/feeds/{SLUG}/episodes/{episode["id"]}/artwork?size=thumb&v=')
