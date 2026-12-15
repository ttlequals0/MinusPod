"""Local feed RSS builder: renders a served feed for a local (imported-archive) podcast
entirely from DB rows, with no upstream source."""
import json

import pytest
from pathlib import Path

import feedparser

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('local_feed_builder_test_', reset_storage=True)

import main_app.feeds as mf  # noqa: E402
import local_feed_builder  # noqa: E402
from local_feed_builder import (  # noqa: E402
    _fetch_local_feed_episodes,
    build_local_feed_xml,
    rebuild_local_feed,
)

KEY = 'c' * 64
CHANNEL_GUID = '11111111-2222-3333-4444-555555555555'


def _seed(slug):
    mf.db.create_podcast(slug, f'local://{slug}', 'Archive Show', feed_type='local')
    mf.db.update_podcast(
        slug,
        description='An archive of old episodes.',
        author='Jane Host',
        explicit=1,
        categories=json.dumps(['Technology']),
        p20_channel_json=json.dumps({
            'guid': CHANNEL_GUID,
            'locked': 'yes',
            'medium': 'podcast',
        }),
    )

    # Older, unprocessed episode: no vtt/chapters, unversioned enclosure.
    mf.db.upsert_episode(
        slug, 's01e01', original_url='local://s01e01', title='Ep One',
        description='First episode', status='discovered',
        season_number=1, episode_number=1,
        published_at='2026-01-02T00:00:00Z',
    )

    # Newer, processed episode: has vtt/chapters, versioned enclosure. upsert_episode's INSERT omits
    # processed_version (only set on UPDATE), so the row is inserted first, then updated, as the pipeline does.
    mf.db.upsert_episode(
        slug, 's01e02', original_url='local://s01e02', title='Ep Two',
        description='Second episode', status='processed',
        season_number=1, episode_number=2,
        new_duration=600, original_duration=650,
        published_at='2026-01-05T00:00:00Z',
    )
    mf.db.upsert_episode(slug, 's01e02', processed_version=3,
                         processed_file='episodes/s01e02-v3.mp3')
    mf.storage.save_transcript_vtt(slug, 's01e02', 'WEBVTT\n\n00:00.000 --> 00:01.000\nHi\n')
    mf.storage.save_chapters_json(slug, 's01e02', {'chapters': []})

    return mf.db.get_podcast_by_slug(slug)


def _render(slug, limit=500):
    podcast = _seed(slug)
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], limit)
    return build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)


def _reset_feed_auth():
    mf.db.set_setting('feed_auth_enabled', 'false')
    mf.db.set_setting('feed_auth_key', '')


def teardown_function(_fn):
    _reset_feed_auth()


def test_channel_metadata_parses_back():
    xml = _render('chan-parse')

    parsed = feedparser.parse(xml)
    assert parsed.bozo == 0
    assert parsed.feed.title == 'Archive Show'
    assert parsed.feed.description == 'An archive of old episodes.'
    assert parsed.feed.author == 'Jane Host'


def test_entries_newest_first_with_correct_enclosure_versioning():
    xml = _render('entry-order')

    parsed = feedparser.parse(xml)
    assert [e.title for e in parsed.entries] == ['Ep Two', 'Ep One']

    unprocessed_href = parsed.entries[1].enclosures[0]['href']
    assert unprocessed_href.endswith('/episodes/entry-order/s01e01.mp3')

    processed_href = parsed.entries[0].enclosures[0]['href']
    assert processed_href.endswith('-v3.mp3')


def test_feed_key_appears_on_enclosure_transcript_and_chapters():
    slug = 'with-key'
    podcast = _seed(slug)
    mf.db.set_setting('feed_auth_enabled', 'true')
    mf.db.set_setting('feed_auth_key', KEY)
    try:
        episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
        xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
    finally:
        _reset_feed_auth()

    for entry in feedparser.parse(xml).entries:
        assert f'?key={KEY}' in entry.enclosures[0]['href']

    assert f'/episodes/{slug}/s01e02.vtt?key={KEY}' in xml
    assert f'/episodes/{slug}/s01e02/chapters.json?key={KEY}' in xml


def test_guids_are_episode_ids_not_permalinks():
    xml = _render('guid-check')

    assert '<guid isPermaLink="false">s01e01</guid>' in xml
    assert '<guid isPermaLink="false">s01e02</guid>' in xml


def test_channel_guid_matches_stored_p20_guid_and_ai_content_present():
    xml = _render('pc2-check')

    assert f'<podcast:guid>{CHANNEL_GUID}</podcast:guid>' in xml
    assert '<podcast:txt purpose="ai-content">true</podcast:txt>' in xml


def test_locked_owner_renders_as_attribute():
    slug = 'locked-owner'
    _seed(slug)
    mf.db.update_podcast(slug, p20_channel_json=json.dumps({
        'guid': CHANNEL_GUID,
        'locked': 'yes',
        'medium': 'podcast',
        'locked_owner': 'owner@example.com',
    }))
    podcast = mf.db.get_podcast_by_slug(slug)
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)

    assert '<podcast:locked owner="owner@example.com">yes</podcast:locked>' in xml


def test_locked_without_owner_has_no_owner_attribute():
    xml = _render('locked-no-owner')

    assert '<podcast:locked>yes</podcast:locked>' in xml


def test_podroll_container_renders_with_escaped_remote_item_attrs():
    slug = 'podroll-render'
    _seed(slug)
    mf.db.update_podcast(slug, p20_channel_json=json.dumps({
        'guid': CHANNEL_GUID,
        'locked': 'yes',
        'medium': 'podcast',
        'podroll': [{
            'feedGuid': '29cdca4a-32d8-56ba-b48b-09a011c5daa9',
            'feedUrl': 'https://example.com/feed.xml?a=1&b=2',
            'medium': 'podcast',
        }],
    }))
    podcast = mf.db.get_podcast_by_slug(slug)
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)

    assert '<podcast:podroll>' in xml
    assert '</podcast:podroll>' in xml
    assert ('<podcast:remoteItem feedGuid="29cdca4a-32d8-56ba-b48b-09a011c5daa9" '
            'feedUrl="https://example.com/feed.xml?a=1&amp;b=2" medium="podcast" />') in xml

    parsed = feedparser.parse(xml)
    assert parsed.bozo == 0


def test_podroll_absent_when_no_valid_entries():
    slug = 'podroll-empty'
    _seed(slug)
    mf.db.update_podcast(slug, p20_channel_json=json.dumps({
        'guid': CHANNEL_GUID,
        'locked': 'yes',
        'medium': 'podcast',
        'podroll': [],
    }))
    podcast = mf.db.get_podcast_by_slug(slug)
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)

    assert '<podcast:podroll>' not in xml


def test_podroll_absent_when_key_missing():
    xml = _render('podroll-missing')

    assert '<podcast:podroll>' not in xml


def test_podroll_filters_non_dict_and_feed_guid_less_entries():
    """A stored podroll list can carry garbage (a non-dict entry, a dict missing feedGuid) if written
    outside the validated PATCH path; the builder must skip those and still render the one valid entry."""
    slug = 'podroll-filter'
    _seed(slug)
    mf.db.update_podcast(slug, p20_channel_json=json.dumps({
        'guid': CHANNEL_GUID,
        'locked': 'yes',
        'medium': 'podcast',
        'podroll': [
            'not-a-dict',
            {'feedUrl': 'https://example.com/no-guid.xml'},
            {'feedGuid': '29cdca4a-32d8-56ba-b48b-09a011c5daa9'},
        ],
    }))
    podcast = mf.db.get_podcast_by_slug(slug)
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)

    assert xml.count('<podcast:remoteItem') == 1
    assert '<podcast:remoteItem feedGuid="29cdca4a-32d8-56ba-b48b-09a011c5daa9" />' in xml
    assert 'no-guid.xml' not in xml

    parsed = feedparser.parse(xml)
    assert parsed.bozo == 0


def test_rebuild_local_feed_persists_and_reads_back():
    slug = 'roundtrip'
    podcast = _seed(slug)

    assert rebuild_local_feed(slug, podcast) is True

    saved = mf.storage.get_rss(slug)
    assert saved is not None
    parsed = feedparser.parse(saved)
    assert parsed.bozo == 0
    assert parsed.feed.title == 'Archive Show'
    assert len(parsed.entries) == 2


# --- review fix #1: malformed operator data must not break the XML --------

def test_malformed_published_at_and_season_still_produce_well_formed_xml():
    slug = 'malformed-fields'
    podcast = _seed(slug)
    # _format_rfc2822 returns unparseable input verbatim, and SQLite's
    # dynamic typing lets a non-numeric string land in an INTEGER column --
    # both must still come out well-formed and XML-escaped.
    mf.db.get_connection().execute(
        "UPDATE episodes SET published_at = ?, season_number = ? "
        "WHERE episode_id = ?",
        ('2026-99-99T00:00:00Z<x>', '1<x>', 's01e01'),
    )
    mf.db.get_connection().commit()

    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)

    parsed = feedparser.parse(xml)
    assert parsed.bozo == 0
    assert '<x>' not in xml
    assert '&lt;x&gt;' in xml


# --- review fix #3: rebuild_local_feed applies the per-feed episode cap ---

def test_rebuild_local_feed_applies_max_episodes_cap():
    slug = 'capped'
    _seed(slug)
    mf.db.update_podcast(slug, max_episodes=1)
    podcast = mf.db.get_podcast_by_slug(slug)

    assert rebuild_local_feed(slug, podcast) is True

    parsed = feedparser.parse(mf.storage.get_rss(slug))
    assert len(parsed.entries) == 1
    assert parsed.entries[0].title == 'Ep Two'  # newest kept


# --- uncapped local feeds serve every episode, no 500-item ceiling --------

def _seed_bulk(slug, count):
    """`count` bare episodes on a fresh local feed, cheaply (no p20/vtt/chapters), enough for
    build_local_feed_xml to render each one."""
    mf.db.create_podcast(slug, f'local://{slug}', 'Bulk Show', feed_type='local')
    for i in range(count):
        mf.db.upsert_episode(
            slug, f's01e{i:04d}', original_url=f'local://s01e{i:04d}',
            title=f'Ep {i}', description='', status='discovered',
            published_at=f'2020-01-{(i % 28) + 1:02d}T00:00:00Z',
        )
    return mf.db.get_podcast_by_slug(slug)


def test_rebuild_local_feed_serves_every_episode_when_uncapped():
    """max_episodes NULL (never set) is the local-feed default: no LIMIT and no 500-item ceiling,
    so the whole archive is served."""
    slug = 'uncapped-default'
    podcast = _seed_bulk(slug, 600)

    assert rebuild_local_feed(slug, podcast) is True

    parsed = feedparser.parse(mf.storage.get_rss(slug))
    assert parsed.bozo == 0
    assert len(parsed.entries) == 600


def test_rebuild_local_feed_max_episodes_zero_is_also_uncapped():
    """0 is an explicit uncapped setting, same as leaving the column NULL."""
    slug = 'uncapped-zero'
    _seed_bulk(slug, 501)
    mf.db.update_podcast(slug, max_episodes=0)
    podcast = mf.db.get_podcast_by_slug(slug)

    assert rebuild_local_feed(slug, podcast) is True

    parsed = feedparser.parse(mf.storage.get_rss(slug))
    assert parsed.bozo == 0
    assert len(parsed.entries) == 501


def test_rebuild_local_feed_positive_cap_above_500_is_not_clamped():
    """A local feed's positive cap has no 500-item ceiling: an operator who sets 600 gets 600,
    unlike a subscribed feed's clamp."""
    slug = 'above-500-cap'
    _seed_bulk(slug, 700)
    mf.db.update_podcast(slug, max_episodes=600)
    podcast = mf.db.get_podcast_by_slug(slug)

    assert rebuild_local_feed(slug, podcast) is True

    parsed = feedparser.parse(mf.storage.get_rss(slug))
    assert parsed.bozo == 0
    assert len(parsed.entries) == 600


# --- review fix #5: 'auto' is a Whisper pin, not an RSS language code -----

def test_language_override_auto_renders_as_en():
    slug = 'lang-auto'
    podcast = _seed(slug)
    mf.db.update_podcast(slug, language_override='auto')
    podcast = mf.db.get_podcast_by_slug(slug)

    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)

    assert feedparser.parse(xml).feed.language == 'en'


# --- review fix #4: per-episode artwork gate uses the existence check -----

def test_episode_artwork_gate_reflects_cached_cover():
    slug = 'ep-art'
    podcast = _seed(slug)
    jpeg = b'\xff\xd8\xff\xe0' + b'\x00' * 64
    mf.storage._save_episode_artwork(slug, 's01e02', jpeg, 'image/jpeg')

    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)

    assert f'/episodes/{slug}/s01e02/artwork' in xml
    assert f'/episodes/{slug}/s01e01/artwork' not in xml


def test_enclosure_metadata_matches_served_audio_during_reprocess():
    slug = 'enclosure-length'
    podcast = _seed(slug)

    original_path = mf.storage.get_original_path(slug, 's01e02')
    original_bytes = b'\x00' * 4096
    original_path.write_bytes(original_bytes)

    processed_path = mf.storage.get_episode_path(slug, 's01e02', version=3)
    processed_bytes = b'\x01' * 9000
    processed_path.write_bytes(processed_bytes)

    for status in ('pending', 'processing', 'failed'):
        mf.db.upsert_episode(slug, 's01e02', status=status)
        episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
        xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
        item = next(part for part in xml.split('<item>')[1:]
                    if '<guid isPermaLink="false">s01e02</guid>' in part)
        assert f'length="{len(processed_bytes)}"' in item
        assert '<itunes:duration>600</itunes:duration>' in item

    processed_path.unlink()
    for status in ('pending', 'processing', 'failed'):
        mf.db.upsert_episode(slug, 's01e02', status=status)
        episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
        xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
        item = next(part for part in xml.split('<item>')[1:]
                    if '<guid isPermaLink="false">s01e02</guid>' in part)
        assert f'length="{len(original_bytes)}"' in item
        assert '<itunes:duration>650</itunes:duration>' in item


def test_enclosure_length_omitted_when_file_missing():
    slug = 'enclosure-length-missing'
    podcast = _seed(slug)
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)

    # Neither fixture episode's audio file exists on disk in this test --
    # the enclosure tags must still render, just without a length attribute.
    assert 'length="' not in xml


def test_enclosure_length_is_omitted_when_published_file_stat_fails(monkeypatch):
    slug = 'enclosure-stat-error'
    podcast = _seed(slug)
    original_path = mf.storage.get_original_path(slug, 's01e02')
    original_path.write_bytes(b'\x00' * 4096)
    processed_path = mf.storage.get_episode_path(slug, 's01e02', version=3)
    processed_path.write_bytes(b'\x01' * 9000)
    real_stat = Path.stat

    def fail_published_file(path, *args, **kwargs):
        if path == processed_path:
            raise PermissionError('stat denied')
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'stat', fail_published_file)
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
    item = next(part for part in xml.split('<item>')[1:]
                if '<guid isPermaLink="false">s01e02</guid>' in part)

    assert 'length="' not in item
    assert '<itunes:duration>600</itunes:duration>' in item


def test_chapter_list_in_description_follows_the_feed_override():
    slug = 'archive-chapter-notes'
    podcast = _seed(slug)
    chapters = {'version': '1.2.0', 'chapters': [
        {'startTime': 0, 'title': 'Intro'}, {'startTime': 75, 'title': 'Topic'}]}
    mf.storage.save_chapters_json(slug, 's01e02', chapters)
    # Unprocessed: its chapters are not on the cut timeline, so never listed.
    mf.storage.save_chapters_json(slug, 's01e01', chapters)
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)

    plain = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
    assert 'Chapters</p>' not in plain

    mf.db.update_podcast(slug, chapters_in_notes='on')
    podcast = mf.db.get_podcast_by_slug(slug)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
    assert 'Second episode\n\n<p>Chapters</p><p>00:00 Intro<br>01:15 Topic</p>' in xml
    assert 'First episode<p>' not in xml


def test_podcasting2_tags_come_from_db_flags_not_per_item_storage(monkeypatch):
    podcast = _seed('archive-pc2-flags')
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)

    def boom(*_a, **_k):
        raise AssertionError('per-item storage lookup')

    monkeypatch.setattr(mf.storage, 'has_transcript_vtt', boom)
    monkeypatch.setattr(mf.storage, 'has_chapters_json', boom)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
    items = xml.split('<item>')[1:]
    two = next(i for i in items if '<guid isPermaLink="false">s01e02</guid>' in i)
    one = next(i for i in items if '<guid isPermaLink="false">s01e01</guid>' in i)
    assert 'podcast:transcript' in two and 'podcast:chapters' in two
    assert 'podcast:transcript' not in one and 'podcast:chapters' not in one


def test_itunes_block_follows_the_global_setting(monkeypatch):
    slug = 'archive-itunes-block'
    podcast = _seed(slug)
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
    assert xml.count('<itunes:block>Yes</itunes:block>') == 1
    monkeypatch.setattr(local_feed_builder, 'feed_itunes_block_enabled', lambda db: False)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
    assert 'itunes:block' not in xml


def test_review_links_follow_the_feed_override():
    slug = 'archive-review-links'
    podcast = _seed(slug)
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)

    plain = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
    assert 'Review in MinusPod' not in plain

    mf.db.update_podcast(slug, review_links_in_notes='on')
    podcast = mf.db.get_podcast_by_slug(slug)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
    assert f'Second episode\n\n<p><a href="http://localhost:8000/ui/feeds/{slug}/episodes/s01e02">' in xml
    assert 's01e01">Review' in xml


def test_overrides_win_over_stored_title_and_description():
    podcast = _seed('override-feed')
    mf.db.update_podcast('override-feed', title_override='Renamed Show',
                         description_override='Hand written\nSecond line')
    podcast = mf.db.get_podcast_by_slug('override-feed')
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)

    parsed = feedparser.parse(xml)
    assert parsed.feed.title == 'Renamed Show'
    assert parsed.feed.description == 'Hand written\nSecond line'


def test_description_override_is_sanitized():
    _seed('sanitize-feed')
    mf.db.update_podcast('sanitize-feed', description_override='Safe <script>alert(1)</script>text')
    podcast = mf.db.get_podcast_by_slug('sanitize-feed')
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
    assert '<script' not in xml
    assert 'Safe' in xml


def test_local_item_serves_content_encoded():
    slug = 'archive-content-encoded'
    podcast = _seed(slug)
    conn = mf.db.get_connection()
    conn.execute("UPDATE episodes SET content_encoded = '<p>Full notes</p>' WHERE episode_id = 's01e02'")
    conn.commit()
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
    entries = {e.id: e for e in feedparser.parse(xml).entries}
    assert entries['s01e02'].content[0].value == '<p>Full notes</p>'
    assert entries['s01e02'].description == 'Second episode'
    assert 'content' not in entries['s01e01']


def test_processing_summary_follows_the_feed_override_and_skips_unprocessed():
    slug = 'archive-cut-summary'
    podcast = _seed(slug)
    mf.db.upsert_episode(slug, 's01e02', ads_removed=2)
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)

    plain = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
    assert 'removed' not in plain

    mf.db.update_podcast(slug, processing_summary_in_notes='on')
    podcast = mf.db.get_podcast_by_slug(slug)
    xml = build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)
    assert 'Second episode\n\n<p>2 ads removed (0:50)</p>' in xml
    assert xml.count('removed (') == 1


def _summary_order_xml(slug, feed_type='local'):
    podcast = _seed(slug)
    if feed_type != 'local':
        mf.db.update_podcast(slug, feed_type=feed_type)
        podcast = mf.db.get_podcast_by_slug(slug)
    mf.storage.save_chapters_json(slug, 's01e02', {'version': '1.2.0', 'chapters': [
        {'startTime': 0, 'title': 'Intro'}, {'startTime': 75, 'title': 'Topic'}]})
    mf.db.upsert_episode(slug, 's01e02', ads_removed=2, processed_mode='standard')
    mf.db.update_podcast(slug, chapters_in_notes='on', review_links_in_notes='on',
                         processing_summary_in_notes='on')
    podcast = mf.db.get_podcast_by_slug(slug)
    episodes = _fetch_local_feed_episodes(mf.db, podcast['id'], 500)
    return build_local_feed_xml(podcast, episodes, storage=mf.storage, db=mf.db)


@pytest.mark.parametrize('feed_type', ['local', 'youtube'])
def test_processing_summary_sits_after_chapters_and_review_links(feed_type):
    xml = _summary_order_xml(f'archive-order-{feed_type}', feed_type)
    chapters = xml.index('<p>Chapters</p>')
    links = xml.index('Review in MinusPod')
    summary = xml.index('<p>2 ads removed (0:50)<br>Mode: Standard</p>')
    assert xml.index('Second episode') < chapters < links < summary
