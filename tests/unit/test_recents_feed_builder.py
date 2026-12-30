"""Served /recents RSS (#721): items from every source feed, each pointing at
its source feed's URLs, cut off by publish date."""
import feedparser
import pytest

from tests.app_bootstrap import bootstrap

bootstrap('recents_builder_test_')

import main_app.feeds as mf  # noqa: E402
import recents_feed  # noqa: E402
from main_app.pipeline import common
from database.podcasts import RECENTS_SLUG, recents_cutoff  # noqa: E402
from recents_feed import build_recents_feed_xml, rebuild_recents_feed  # noqa: E402


pytestmark = pytest.mark.usefixtures('no_feed_fetch')


def _seed():
    mf.db.create_podcast('alpha', 'https://example.com/alpha.xml', 'Alpha Show')
    mf.db.create_podcast('beta', 'local://beta', 'Beta Archive', feed_type='local')
    mf.db.upsert_episode('alpha', 'aaaaaaaaaaa2', original_url='https://example.com/a2.mp3',
                         title='Alpha two', description='<p>a2</p>', status='processed',
                         published_at='2026-09-10T00:00:00Z', processed_file='/a2.mp3',
                         new_duration=100)
    mf.db.upsert_episode('alpha', 'aaaaaaaaaaa2', processed_version=2)
    mf.db.upsert_episode('alpha', 'aaaaaaaaaaa1', original_url='https://example.com/a1.mp3',
                         title='Alpha one', status='processed',
                         published_at='2026-01-01T00:00:00Z', processed_file='/a1.mp3')
    mf.db.upsert_episode('beta', 's01e01', original_url='local://s01e01', title='Beta one',
                         status='processed', published_at='2026-09-11T00:00:00Z',
                         processed_file='/b1.mp3')
    mf.db.create_podcast('delta', 'youtube://delta', 'Delta Channel', feed_type='youtube')
    mf.db.upsert_episode('delta', 'ddddddddddd1', original_url='https://example.com/d1.mp3',
                         title='Delta one', status='processed',
                         published_at='2026-09-12T00:00:00Z', processed_file='/d1.mp3')
    mf.db.create_podcast(RECENTS_SLUG, 'recents://', 'My Recents', feed_type='recents')
    mf.db.update_podcast(RECENTS_SLUG, description='Everything new')
    mf.db.get_connection().execute(
        "UPDATE podcasts SET created_at = '2026-09-05T00:00:00Z' WHERE slug = ?", (RECENTS_SLUG,))
    mf.db.get_connection().commit()
    return mf.db.get_podcast_by_slug(RECENTS_SLUG)


@pytest.fixture
def recents():
    yield _seed()
    for slug in ('alpha', 'beta', 'delta', RECENTS_SLUG):
        mf.db.delete_podcast(slug)
    mf.db.set_setting('chapters_in_notes', 'false', is_default=True)
    mf.db.set_setting('review_links_in_notes', 'false', is_default=True)
    mf.db.set_setting('processing_summary_in_notes', 'false', is_default=True)


def _rows(podcast):
    return mf.db.get_recent_processed_episodes(recents_cutoff(podcast), details=True)


def test_items_come_from_every_source_and_point_at_source_urls(recents):
    xml = build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    feed = feedparser.parse(xml)
    assert feed.feed.title == 'My Recents'
    assert feed.feed.description == 'Everything new'
    assert [e.title for e in feed.entries] == [
        'Delta Channel: Delta one', 'Beta Archive: Beta one', 'Alpha Show: Alpha two']
    assert 'Alpha one' not in xml
    enclosures = [e.enclosures[0].href for e in feed.entries]
    assert enclosures[1].endswith('/episodes/beta/s01e01.mp3')
    assert enclosures[2].endswith('/episodes/alpha/aaaaaaaaaaa2-v2.mp3')
    assert '/episodes/recents/' not in xml


def test_transcript_and_chapter_tags_come_from_the_row(recents):
    mf.storage.save_transcript_vtt('alpha', 'aaaaaaaaaaa2', 'WEBVTT\n')
    mf.storage.save_chapters_json('alpha', 'aaaaaaaaaaa2', {'version': '1.2.0', 'chapters': [
        {'startTime': 0, 'title': 'Intro'}]})
    xml = build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    assert '/episodes/alpha/aaaaaaaaaaa2.vtt' in xml
    assert '/episodes/alpha/aaaaaaaaaaa2/chapters.json' in xml
    assert '/episodes/beta/s01e01.vtt' not in xml


def test_chapter_block_follows_the_global_setting(recents):
    mf.storage.save_chapters_json('alpha', 'aaaaaaaaaaa2', {'version': '1.2.0', 'chapters': [
        {'startTime': 0, 'title': 'Intro'}]})
    assert 'Chapters</p>' not in build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    mf.db.set_setting('chapters_in_notes', 'true', is_default=False)
    xml = build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    assert '<p>a2</p>\n\n<p>Chapters</p><p>00:00 Intro</p>' in xml


def test_chapter_block_honours_the_source_feed_override(recents):
    mf.storage.save_chapters_json('alpha', 'aaaaaaaaaaa2', {'version': '1.2.0', 'chapters': [
        {'startTime': 0, 'title': 'Intro'}]})
    mf.db.set_setting('chapters_in_notes', 'true', is_default=False)
    mf.db.update_podcast('alpha', chapters_in_notes='off')
    assert 'Chapters</p>' not in build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    mf.db.set_setting('chapters_in_notes', 'false', is_default=True)
    mf.db.update_podcast('alpha', chapters_in_notes='on')
    assert '<p>Chapters</p><p>00:00 Intro</p>' in build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)


def test_itunes_block_follows_the_global_setting(recents, monkeypatch):
    xml = build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    assert xml.count('<itunes:block>Yes</itunes:block>') == 1
    monkeypatch.setattr(recents_feed, 'feed_itunes_block_enabled', lambda db: False)
    xml = build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    assert 'itunes:block' not in xml


def test_review_links_follow_the_global_setting_and_use_the_source_slug(recents):
    xml = build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    assert 'Review in MinusPod' not in xml
    mf.db.set_setting('review_links_in_notes', 'true', is_default=False)
    xml = build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    assert '/ui/feeds/alpha/episodes/aaaaaaaaaaa2">Review in MinusPod' in xml
    assert '/ui/feeds/beta/episodes/s01e01?rate=up' in xml


@pytest.mark.parametrize('global_value,override,alpha_linked', [
    ('true', 'off', False),
    ('false', 'on', True),
])
def test_review_links_honour_the_source_feed_override(recents, global_value, override, alpha_linked):
    mf.db.set_setting('review_links_in_notes', global_value, is_default=False)
    mf.db.update_podcast('alpha', review_links_in_notes=override)
    xml = build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    assert ('/ui/feeds/alpha/episodes/aaaaaaaaaaa2' in xml) is alpha_linked
    assert ('/ui/feeds/beta/' in xml) is (global_value == 'true')


def test_rebuild_persists_the_cached_rss_and_refresh_routes_to_it(recents):
    assert rebuild_recents_feed(recents) is True
    assert 'Beta one' in mf.storage.get_rss(RECENTS_SLUG)
    mf.storage.save_rss(RECENTS_SLUG, 'stale')
    assert mf.refresh_rss_feed(RECENTS_SLUG, 'recents://', force=True).success is True
    assert 'Beta one' in mf.storage.get_rss(RECENTS_SLUG)
    mf.storage.save_rss(RECENTS_SLUG, 'stale')
    assert mf.rebuild_served_rss(RECENTS_SLUG) is True
    assert 'stale' not in mf.storage.get_rss(RECENTS_SLUG)


def test_source_episode_completion_rebuilds_the_recents_feed(recents):
    mf.storage.save_rss(RECENTS_SLUG, 'stale')
    mf.invalidate_feed_cache()
    common._refresh_rss_for_slug('alpha', 'aaaaaaaaaaa2')
    assert 'stale' not in (mf.storage.get_rss(RECENTS_SLUG) or 'stale')


def test_description_timestamps_shift_by_the_episodes_own_cuts(recents):
    mf.db.upsert_episode('alpha', 'aaaaaaaaaaa2', description='<p>05:00 Topic</p>')
    mf.db.save_applied_cuts('alpha', 'aaaaaaaaaaa2',
                            [{'start': 60.0, 'end': 120.0, 'replacement_duration': 0.0}])
    xml = build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    assert '04:00 Topic' in xml
    assert '05:00 Topic' not in xml


def test_processing_summary_follows_the_global_setting_and_source_override(recents):
    mf.db.upsert_episode('alpha', 'aaaaaaaaaaa2', ads_removed=1, original_duration=161, new_duration=100)
    mf.db.upsert_episode('beta', 's01e01', ads_removed=0, original_duration=50, new_duration=50)
    xml = build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    assert 'removed' not in xml
    mf.db.set_setting('processing_summary_in_notes', 'true', is_default=False)
    xml = build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    assert '<p>1 ad removed (1m 1s)</p>' in xml
    assert '<p>No ads removed</p>' in xml
    mf.db.update_podcast('alpha', processing_summary_in_notes='off')
    xml = build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    assert '1 ad removed' not in xml
    assert '<p>No ads removed</p>' in xml


def test_processing_summary_sits_after_chapters_and_review_links_with_the_mode_line(recents):
    mf.storage.save_chapters_json('alpha', 'aaaaaaaaaaa2', {'version': '1.2.0', 'chapters': [
        {'startTime': 0, 'title': 'Intro'}]})
    mf.db.upsert_episode('alpha', 'aaaaaaaaaaa2', ads_removed=1, original_duration=161, new_duration=100,
                         processed_mode='keep_content')
    mf.db.upsert_episode('beta', 's01e01', processed_mode='passthrough')
    for key in ('chapters_in_notes', 'review_links_in_notes', 'processing_summary_in_notes'):
        mf.db.set_setting(key, 'true', is_default=False)
    xml = build_recents_feed_xml(recents, _rows(recents), storage=mf.storage, db=mf.db)
    summary = '<p>1 ad removed (1m 1s)<br>Mode: Keep content only</p>'
    assert xml.index('<p>Chapters</p>') < xml.index('/ui/feeds/alpha/episodes/aaaaaaaaaaa2">Review') < xml.index(summary)
    assert '<p>Mode: Pass-through</p>' in xml
    for key in ('chapters_in_notes', 'review_links_in_notes', 'processing_summary_in_notes'):
        mf.db.set_setting(key, 'false', is_default=True)
