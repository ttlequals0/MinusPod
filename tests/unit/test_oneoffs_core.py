"""One-offs feed: refresh discovers nothing, single-video lookup, item author and title prefix."""
import json
import re
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('oneoffs_core_test_')

import local_feed_builder  # noqa: E402
import main_app.feeds as feeds_mod  # noqa: E402
from database.podcasts import ONEOFF_KIND, ONEOFFS_SLUG, oneoffs_title_prefix_enabled  # noqa: E402
from local_feed_builder import _fetch_local_feed_episodes, build_local_feed_xml  # noqa: E402
from rss_parser import RSS_RENDER_VERSION  # noqa: E402
from youtube import discovery  # noqa: E402
from youtube.feed import source_link  # noqa: E402

VIDEO_ID = 'aaaaaaaaaaa'
_X = 0
FROZEN_NOW = '2026-01-10T00:00:00Z'
EP_ID = 'a1b2c3d4e5f6'


def _db(key=''):
    db = MagicMock()
    db.get_secret.return_value = key
    db.get_setting.return_value = ''
    return db


def _make_oneoffs(prefix=1):
    db = feeds_mod.db
    db.create_podcast(ONEOFFS_SLUG, f'youtube://{ONEOFF_KIND}/{ONEOFFS_SLUG}', title='YouTube one-offs',
                      feed_type='youtube')
    db.update_podcast(ONEOFFS_SLUG, youtube_source_kind=ONEOFF_KIND, youtube_source_id=ONEOFFS_SLUG,
                      title_prefix_author=prefix)
    db.set_setting('youtube_enabled', 'true', is_default=False)
    return db.get_podcast_by_slug(ONEOFFS_SLUG)


def _drop(slug):
    feeds_mod.db.delete_podcast(slug)


def _render(slug):
    db = feeds_mod.db
    podcast = db.get_podcast_by_slug(slug)
    episodes = _fetch_local_feed_episodes(db, podcast['id'], 500)
    with patch.object(local_feed_builder, 'utc_now_iso', return_value=FROZEN_NOW):
        return build_local_feed_xml(podcast, episodes, storage=feeds_mod.storage, db=db,
                                    prefix_authors=oneoffs_title_prefix_enabled(podcast))


def _seed_episode(slug, ep_id, title, author=None, published_at='2026-01-05T00:00:00Z'):
    db = feeds_mod.db
    db.upsert_episode(slug, ep_id, original_url=f'https://www.youtube.com/watch?v={ep_id[:11]}', title=title,
                      status='discovered', published_at=published_at)
    if author is not None:
        conn = db.get_connection()
        conn.execute('UPDATE episodes SET author = ? WHERE episode_id = ?', (author, ep_id))
        conn.commit()


def test_refresh_oneoff_discovers_nothing():
    podcast = _make_oneoffs()
    try:
        with patch.object(discovery, 'list_videos', side_effect=AssertionError), \
                patch.object(discovery, 'resolve_source', side_effect=AssertionError), \
                patch.object(feeds_mod, 'rebuild_youtube_feed', return_value=True) as rebuild:
            outcome = feeds_mod._refresh_youtube_feed(ONEOFFS_SLUG, podcast, False, True)
        assert outcome.success and outcome.new_episodes == 0 and outcome.queued_episodes == 0
        rebuild.assert_called_once()
    finally:
        _drop(ONEOFFS_SLUG)


def test_refresh_oneoff_writes_rss():
    podcast = _make_oneoffs()
    try:
        outcome = feeds_mod._refresh_youtube_feed(ONEOFFS_SLUG, podcast, False, True)
        assert outcome.success
        assert feeds_mod.storage.get_rss(ONEOFFS_SLUG)
    finally:
        _drop(ONEOFFS_SLUG)


def test_forced_artwork_refresh_skips_oneoff():
    _make_oneoffs()
    try:
        with patch.object(discovery, 'resolve_source', side_effect=AssertionError):
            feeds_mod.refresh_feed_artwork(ONEOFFS_SLUG)
    finally:
        _drop(ONEOFFS_SLUG)


def test_source_link_oneoff():
    assert source_link({'youtube_source_kind': ONEOFF_KIND, 'youtube_source_id': ONEOFFS_SLUG}) == \
        'https://www.youtube.com/'


def _api_item(**over):
    item = {'id': VIDEO_ID, 'contentDetails': {'duration': 'PT10M'},
            'snippet': {'title': 'A talk', 'description': 'd', 'channelTitle': 'Example Channel',
                        'publishedAt': '2026-01-05T00:00:00Z'}}
    item.update(over)
    return item


def _api(items):
    return (patch.object(discovery, 'safe_get', return_value=MagicMock(status_code=200, text='')),
            patch.object(discovery, 'read_response_capped', return_value=json.dumps({'items': items}).encode()))


def _fetch_api(items):
    get, read = _api(items)
    with get, read:
        return discovery.fetch_one_off(_db('KEY'), VIDEO_ID)


def _completed(payload, code=0, stderr=''):
    return subprocess.CompletedProcess(['yt-dlp'], code, stdout=json.dumps(payload), stderr=stderr)


def _fetch_ytdlp(payload=None, code=0, stderr=''):
    with patch.object(discovery.ytdlp, 'run', return_value=_completed(payload or {}, code, stderr)):
        return discovery.fetch_one_off(_db(), VIDEO_ID)


def _dlp(**over):
    data = {'title': 'A talk', 'description': 'd', 'duration': 600, 'channel': 'Example Channel',
            'upload_date': '20260105', 'live_status': 'not_live'}
    data.update(over)
    return data


def test_fetch_one_off_returns_author():
    ep = _fetch_api([_api_item()])
    assert ep['author'] == 'Example Channel' and ep['video_id'] == VIDEO_ID and ep['title'] == 'A talk'


def test_fetch_one_off_ytdlp_path_returns_author():
    assert _fetch_ytdlp(_dlp())['author'] == 'Example Channel'
    assert _fetch_ytdlp(_dlp(channel=None, uploader='Example Uploader'))['author'] == 'Example Uploader'
    assert _fetch_ytdlp(_dlp(channel=None))['author'] == ''


def test_fetch_one_off_live_raises_not_ready():
    live = _api_item(liveStreamingDetails={'scheduledStartTime': '2026-02-01T00:00:00Z'})
    get, read = _api([live])
    with get, read, pytest.raises(discovery.VideoNotReady):
        discovery.fetch_one_off(_db('KEY'), VIDEO_ID)
    for status in ('is_live', 'is_upcoming', 'post_live'):
        with pytest.raises(discovery.VideoNotReady):
            _fetch_ytdlp(_dlp(live_status=status))


def test_fetch_one_off_finished_stream_is_ready():
    done = _api_item(liveStreamingDetails={'actualEndTime': '2026-01-05T01:00:00Z'})
    assert _fetch_api([done])['video_id'] == VIDEO_ID


def test_fetch_one_off_missing_raises_not_found():
    get, read = _api([])
    with get, read, pytest.raises(discovery.SourceNotFound):
        discovery.fetch_one_off(_db('KEY'), VIDEO_ID)
    with pytest.raises(discovery.SourceNotFound):
        _fetch_ytdlp(code=1, stderr='ERROR: Video unavailable. This video is private')


def test_fetch_one_off_accepts_short():
    short = _api_item(contentDetails={'duration': 'PT40S'})
    assert _fetch_api([short])['rss_duration'] == 40.0
    assert _fetch_ytdlp(_dlp(duration=40))['rss_duration'] == 40.0


def test_list_single_video_still_drops_nothing_new():
    podcast = {'slug': 'x', 'youtube_source_kind': 'video', 'youtube_source_id': VIDEO_ID}
    get, read = _api([_api_item()])
    with get, read:
        episodes = discovery.list_videos(_db('KEY'), podcast, 1)
    assert 'author' not in episodes[0]


def test_item_author_and_prefixed_title():
    _make_oneoffs(prefix=1)
    try:
        _seed_episode(ONEOFFS_SLUG, EP_ID, 'A talk', author='Example Channel')
        xml = _render(ONEOFFS_SLUG)
        assert '<itunes:author>Example Channel</itunes:author>' in xml.split('<item>', 1)[1]
        assert '<title>Example Channel: A talk</title>' in xml
    finally:
        _drop(ONEOFFS_SLUG)


def test_prefix_off_keeps_title():
    _make_oneoffs(prefix=0)
    try:
        _seed_episode(ONEOFFS_SLUG, EP_ID, 'A talk', author='Example Channel')
        xml = _render(ONEOFFS_SLUG)
        assert '<title>A talk</title>' in xml
        assert '<itunes:author>Example Channel</itunes:author>' in xml.split('<item>', 1)[1]
    finally:
        _drop(ONEOFFS_SLUG)


def test_null_prefix_column_counts_as_on():
    _make_oneoffs()
    try:
        _seed_episode(ONEOFFS_SLUG, EP_ID, 'A talk', author='Example Channel')
        conn = feeds_mod.db.get_connection()
        conn.execute('UPDATE podcasts SET title_prefix_author = NULL WHERE slug = ?', (ONEOFFS_SLUG,))
        conn.commit()
        assert '<title>Example Channel: A talk</title>' in _render(ONEOFFS_SLUG)
    finally:
        _drop(ONEOFFS_SLUG)


def test_no_author_no_prefix():
    _make_oneoffs()
    try:
        _seed_episode(ONEOFFS_SLUG, EP_ID, 'A talk')
        xml = _render(ONEOFFS_SLUG)
        assert '<title>A talk</title>' in xml
        assert '<itunes:author>' not in xml.split('<item>', 1)[1]
    finally:
        _drop(ONEOFFS_SLUG)


CHANNEL_XML = (
    '<?xml version="1.0" encoding="UTF-8"?>\n'
    f'<!-- minuspod-rss-render-version:{RSS_RENDER_VERSION} -->\n'
    '<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd" xmlns:content="http://purl.org/rss/1.0/modules/content/" xmlns:podcast="https://podcastindex.org/namespace/1.0">\n'
    '<channel>\n'
    '<title>Example Channel</title>\n'
    '<link>http://localhost:8000/example-channel</link>\n'
    '<description><![CDATA[]]></description>\n'
    '<language>en</language>\n'
    '<lastBuildDate>Sat, 10 Jan 2026 00:00:00 +0000</lastBuildDate>\n'
    '<generator>MinusPod</generator>\n'
    '<itunes:block>Yes</itunes:block>\n'
    '<podcast:guid>ea9c4796-feeb-5064-aedc-f46bef91809b</podcast:guid>\n'
    '<podcast:locked>yes</podcast:locked>\n'
    '<podcast:medium>podcast</podcast:medium>\n'
    '<podcast:txt purpose="ai-content">true</podcast:txt>\n'
    '<item>\n'
    '  <title>Second video</title>\n'
    '  <description><![CDATA[]]></description>\n'
    '  <guid isPermaLink="false">cccccccccccc</guid>\n'
    '  <pubDate>Tue, 06 Jan 2026 00:00:00 +0000</pubDate>\n'
    '  <enclosure url="http://localhost:8000/episodes/example-channel/cccccccccccc.mp3" type="audio/mpeg" />\n'
    '</item>\n'
    '<item>\n'
    '  <title>First video</title>\n'
    '  <description><![CDATA[]]></description>\n'
    '  <guid isPermaLink="false">bbbbbbbbbbbb</guid>\n'
    '  <pubDate>Mon, 05 Jan 2026 00:00:00 +0000</pubDate>\n'
    '  <enclosure url="http://localhost:8000/episodes/example-channel/bbbbbbbbbbbb.mp3" type="audio/mpeg" />\n'
    '</item>\n'
    '</channel>\n'
    '</rss>'
)


def _channel_xml():
    db = feeds_mod.db
    slug = 'example-channel'
    db.create_podcast(slug, 'youtube://channel/UCabcdefghijklmnopqrstuv', title='Example Channel',
                      feed_type='youtube')
    db.update_podcast(slug, youtube_source_kind='channel', youtube_source_id='UCabcdefghijklmnopqrstuv')
    try:
        _seed_episode(slug, 'bbbbbbbbbbbb', 'First video')
        _seed_episode(slug, 'cccccccccccc', 'Second video', published_at='2026-01-06T00:00:00Z')
        return re.sub(r'<!-- minuspod-rss-render: [^>]*-->\n', '', re.sub(r'\?key=[0-9a-f]{64}', '', _render(slug)))
    finally:
        _drop(slug)


def test_channel_feed_items_unchanged():
    assert _channel_xml() == CHANNEL_XML
