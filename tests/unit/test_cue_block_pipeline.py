"""Pipeline step for cue block reach: off is a no-op, on mirrors the edit onto saved markers."""
import copy
from unittest.mock import MagicMock

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('cue_block_pipeline_')

from audio_analysis.base import AudioAnalysisResult, AudioSegmentSignal
from main_app import processing
from main_app.pipeline import cuts


class _DB:
    def __init__(self, reach):
        self._reach = reach
        self.snapped = []

    def get_podcast_cue_settings_overrides(self, podcast_id):
        return {}

    def get_setting_float(self, key, default=0.0):
        return self._reach if key == 'audio_cue_block_reach_seconds' else default

    def get_setting_bool(self, key, default=False):
        return True if key == 'audio_cue_cut_matches' else default

    def mark_cue_detections_snapped(self, podcast_id, episode_id, cues):
        self.snapped.append((podcast_id, episode_id, list(cues)))


def _analysis():
    result = AudioAnalysisResult()
    result.signals = [AudioSegmentSignal(
        1700.3, 1708.9, 'audio_cue', 0.906,
        {'source': 'template', 'role': 'boundary', 'cue_type': 'ad_break_boundary',
         'template_id': 7, 'label': 'bumper'})]
    return result


def _markers():
    return [
        {'start': 1771.8, 'end': 1911.3, 'confidence': 0.95, 'was_cut': True,
         'validation': {'flags': []}},
        {'start': 2055.0, 'end': 2169.8, 'confidence': 0.95, 'was_cut': True,
         'validation': {'flags': []}},
    ]


@pytest.fixture
def storage(monkeypatch):
    stub = MagicMock()
    monkeypatch.setattr(processing, 'storage', stub)
    return stub


def test_knob_off_leaves_markers_and_storage_untouched(monkeypatch, storage):
    monkeypatch.setattr(processing, 'db', _DB(reach=0.0))
    cut = _markers()
    masters = [dict(m) for m in cut]
    before = copy.deepcopy((cut, masters))
    assert cuts._anchor_cue_blocks('s', 'ep', 1, cut, masters, _analysis(), []) is None
    assert (cut, masters) == before
    storage.save_combined_ads.assert_not_called()
    assert processing.db.snapped == []


def test_knob_on_edits_cut_list_and_separate_masters(monkeypatch, storage):
    monkeypatch.setattr(processing, 'db', _DB(reach=180.0))
    cut = _markers()
    masters = [dict(copy.deepcopy(m)) for m in cut]
    cuts._anchor_cue_blocks('s', 'ep', 1, cut, masters, _analysis(), [])
    spans = [(m['start'], m['end']) for m in cut]
    assert spans == [(pytest.approx(1700.25), 2055.0), (2055.0, 2169.8)]
    assert [(m['start'], m['end']) for m in masters] == spans
    assert masters[0]['cue_snap']['start']['block_anchor'] is True
    assert masters[0]['cue_block']['original_end'] == 1911.3
    storage.save_combined_ads.assert_called_once_with('s', 'ep', masters)
    assert processing.db.snapped == [(1, 'ep', [(7, 1700.3)])]


def test_knob_on_without_audio_analysis_is_a_noop(monkeypatch, storage):
    monkeypatch.setattr(processing, 'db', _DB(reach=180.0))
    cut = _markers()
    before = copy.deepcopy(cut)
    cuts._anchor_cue_blocks('s', 'ep', 1, cut, list(cut), None, [])
    assert cut == before


def test_knob_on_without_cues_skips_settings_and_storage(monkeypatch, storage):
    monkeypatch.setattr(processing, 'db', None)
    cut = _markers()
    assert cuts._anchor_cue_blocks('s', 'ep', 1, cut, list(cut), AudioAnalysisResult(), []) is None
    storage.save_combined_ads.assert_not_called()
