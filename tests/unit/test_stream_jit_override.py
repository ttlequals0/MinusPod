import pytest

import config_transfer
import streaming_jit


@pytest.mark.parametrize('override,global_on,expected', [
    (None, 'false', False), (None, 'true', True),
    (1, 'false', True), (1, 'true', True),
    (0, 'false', False), (0, 'true', False),
])
def test_override_wins_over_the_global_switch_in_both_directions(temp_db, override, global_on, expected):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml')
    temp_db.set_setting('stream_jit_enabled', global_on)
    temp_db.update_podcast('example-feed', stream_jit_override=override)
    podcast = temp_db.get_podcast_row('example-feed')
    assert streaming_jit.streaming_enabled(temp_db, podcast) is expected
    assert streaming_jit.stream_eligible(temp_db, podcast, None, relay=False) is expected


@pytest.mark.parametrize('override,global_value,expected', [
    (None, None, True), (None, 'true', True), (None, 'false', False),
    (1, 'false', True), (0, 'true', False),
])
def test_followup_resolves_feed_override_then_global_defaulting_on(temp_db, override, global_value, expected):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml')
    if global_value is None:
        temp_db.get_connection().execute("DELETE FROM settings WHERE key = 'stream_followup_enabled'")
        temp_db.get_connection().commit()
    else:
        temp_db.set_setting('stream_followup_enabled', global_value)
    temp_db.update_podcast('example-feed', stream_followup_override=override)
    podcast = temp_db.get_podcast_row('example-feed')
    assert streaming_jit.stream_followup_enabled(temp_db, podcast) is expected


def test_followup_override_config_round_trip(temp_db):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml', 'Example')
    temp_db.update_podcast('example-feed', stream_followup_override=0)
    assert temp_db.get_podcast_row('example-feed')['stream_followup_override'] == 0


def test_zero_slots_disable_streaming_even_for_an_override(temp_db):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml')
    temp_db.update_podcast('example-feed', stream_jit_override=1)
    temp_db.set_setting('stream_slots', '0')
    podcast = temp_db.get_podcast_row('example-feed')
    assert streaming_jit.stream_eligible(temp_db, podcast, None, relay=False) is False
    assert streaming_jit.streams_usable(temp_db) is False


def test_streams_usable_follows_the_switch_slots_and_feed_overrides(temp_db):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml')
    temp_db.set_setting('stream_slots', '2')
    temp_db.set_setting('stream_jit_enabled', 'false')
    assert streaming_jit.streams_usable(temp_db) is False
    temp_db.update_podcast('example-feed', stream_jit_override=0)
    assert streaming_jit.streams_usable(temp_db) is False
    temp_db.update_podcast('example-feed', stream_jit_override=1)
    assert streaming_jit.streams_usable(temp_db) is True
    temp_db.set_setting('stream_jit_enabled', 'true')
    temp_db.update_podcast('example-feed', stream_jit_override=None)
    assert streaming_jit.streams_usable(temp_db) is True


def test_stream_jit_override_migration_keeps_data(temp_db):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml', 'Example')
    conn = temp_db.get_connection()
    conn.execute('ALTER TABLE podcasts DROP COLUMN stream_jit_override')
    conn.commit()
    temp_db._init_schema()
    temp_db._init_schema()
    podcast = temp_db.get_podcast_by_slug('example-feed')
    assert podcast['title'] == 'Example'
    assert podcast['stream_jit_override'] is None


def test_stream_jit_override_config_round_trip(temp_db, monkeypatch):
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml')
    temp_db.update_podcast('example-feed', stream_jit_override=True)
    exported = config_transfer.export_config(temp_db, '2.99.0')
    feed = next(f for f in exported['feeds'] if f['slug'] == 'example-feed')
    assert feed['settings']['stream_jit_override'] is True
    temp_db.update_podcast('example-feed', stream_jit_override=None)
    preview = config_transfer.build_preview(temp_db, exported, 'everything')
    config_transfer.apply_config(temp_db, exported, 'everything', None, preview['previewToken'])
    assert temp_db.get_podcast_by_slug('example-feed')['stream_jit_override'] == 1

