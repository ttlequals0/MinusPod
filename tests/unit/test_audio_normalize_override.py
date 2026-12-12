import pytest

import config_transfer


@pytest.mark.parametrize('override,global_on,expected', [
    (None, 'false', False), (None, 'true', True),
    (1, 'false', True), (1, 'true', True),
    (0, 'false', False), (0, 'true', False),
])
def test_resolve_audio_normalize(temp_db, override, global_on, expected):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml')
    temp_db.set_setting('audio_normalize_enabled', global_on)
    temp_db.update_podcast('example-feed', audio_normalize_override=override)
    assert temp_db.resolve_audio_normalize('example-feed') is expected
    podcast = temp_db.get_podcast_by_slug('example-feed')
    assert temp_db.resolve_audio_normalize('example-feed', podcast) is expected


def test_audio_normalize_migration_keeps_data(temp_db):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml', 'Example')
    conn = temp_db.get_connection()
    conn.execute('ALTER TABLE podcasts DROP COLUMN audio_normalize_override')
    conn.commit()
    temp_db._init_schema()
    temp_db._init_schema()
    podcast = temp_db.get_podcast_by_slug('example-feed')
    assert podcast['title'] == 'Example'
    assert podcast['audio_normalize_override'] is None


def test_audio_normalize_override_config_round_trip(temp_db, monkeypatch):
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml')
    temp_db.update_podcast('example-feed', audio_normalize_override=False)
    exported = config_transfer.export_config(temp_db, '2.99.0')
    feed = next(f for f in exported['feeds'] if f['slug'] == 'example-feed')
    assert feed['settings']['audio_normalize_override'] is False
    temp_db.update_podcast('example-feed', audio_normalize_override=None)
    preview = config_transfer.build_preview(temp_db, exported, 'everything')
    config_transfer.apply_config(temp_db, exported, 'everything', None, preview['previewToken'])
    assert temp_db.get_podcast_by_slug('example-feed')['audio_normalize_override'] == 0
    assert temp_db.resolve_audio_normalize('example-feed') is False
