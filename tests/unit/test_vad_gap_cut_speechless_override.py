import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('vad_cut_speechless_test_')

import config_transfer  # noqa: E402
import vad_gap_detector  # noqa: E402
from main_app.pipeline import detect  # noqa: E402


@pytest.mark.parametrize('override,global_on,expected', [
    (None, 'false', False), (None, 'true', True),
    (1, 'false', True), (1, 'true', True),
    (0, 'false', False), (0, 'true', False),
])
def test_resolve_vad_gap_cut_speechless_adjacent(temp_db, override, global_on, expected):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml')
    temp_db.set_setting('vad_gap_cut_speechless_adjacent', global_on)
    temp_db.update_podcast('example-feed', vad_gap_cut_speechless_override=override)
    assert temp_db.resolve_vad_gap_cut_speechless_adjacent('example-feed') is expected
    podcast = temp_db.get_podcast_by_slug('example-feed')
    assert temp_db.resolve_vad_gap_cut_speechless_adjacent('example-feed', podcast) is expected


def test_resolve_defaults_to_keep_when_the_setting_is_unset(temp_db):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml')
    assert temp_db.resolve_vad_gap_cut_speechless_adjacent('example-feed') is False


def test_vad_gap_cut_speechless_migration_keeps_data(temp_db):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml', 'Example')
    conn = temp_db.get_connection()
    conn.execute('ALTER TABLE podcasts DROP COLUMN vad_gap_cut_speechless_override')
    conn.commit()
    temp_db._init_schema()
    temp_db._init_schema()
    podcast = temp_db.get_podcast_by_slug('example-feed')
    assert podcast['title'] == 'Example'
    assert podcast['vad_gap_cut_speechless_override'] is None


def test_vad_gap_cut_speechless_override_config_round_trip(temp_db, monkeypatch):
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml')
    temp_db.update_podcast('example-feed', vad_gap_cut_speechless_override=True)
    exported = config_transfer.export_config(temp_db, '2.99.0')
    feed = next(f for f in exported['feeds'] if f['slug'] == 'example-feed')
    assert feed['settings']['vad_gap_cut_speechless_override'] is True
    temp_db.update_podcast('example-feed', vad_gap_cut_speechless_override=None)
    preview = config_transfer.build_preview(temp_db, exported, 'everything')
    config_transfer.apply_config(temp_db, exported, 'everything', None, preview['previewToken'])
    assert temp_db.get_podcast_by_slug('example-feed')['vad_gap_cut_speechless_override'] == 1
    assert temp_db.resolve_vad_gap_cut_speechless_adjacent('example-feed') is True


class _WiringDb:
    def __init__(self, cut):
        self.cut = cut
        self.slugs = []

    def get_repair_holes(self, slug, episode_id):
        return []

    def resolve_vad_gap_cut_speechless_adjacent(self, slug):
        self.slugs.append(slug)
        return self.cut


@pytest.mark.parametrize('cut', [True, False])
def test_heuristic_rolls_pass_the_resolved_value_to_the_detector(monkeypatch, cut):
    seen = {}
    monkeypatch.setattr(detect, '_vad_gap_enabled', lambda db: True)
    monkeypatch.setattr(detect.common, '_setting_float', lambda db, key, default, **k: default)
    monkeypatch.setattr(vad_gap_detector, 'detect_vad_gaps',
                        lambda *a, **k: seen.update(k) or [])
    db = _WiringDb(cut)
    segments = [{'start': 0.0, 'end': 10.0, 'text': 'hello'}]
    detect._apply_heuristic_rolls('example-feed', 'a1b2c3d4e5f6', [], segments, 'Example',
                                  600.0, False, db)
    assert seen['cut_speechless_adjacent'] is cut
    assert db.slugs == ['example-feed']


def test_heuristic_rolls_default_to_keeping_without_a_database(monkeypatch):
    seen = {}
    monkeypatch.setattr(detect, '_vad_gap_enabled', lambda db: True)
    monkeypatch.setattr(detect.common, '_setting_float', lambda db, key, default, **k: default)
    monkeypatch.setattr(vad_gap_detector, 'detect_vad_gaps',
                        lambda *a, **k: seen.update(k) or [])
    segments = [{'start': 0.0, 'end': 10.0, 'text': 'hello'}]
    detect._apply_heuristic_rolls('example-feed', 'a1b2c3d4e5f6', [], segments, 'Example',
                                  600.0, False, None)
    assert seen['cut_speechless_adjacent'] is False
