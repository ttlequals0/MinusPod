"""Confirms _detect_ads_first_pass wires cue-pair synthesis and boundary snap in after the LLM first pass (#350).

Unit tests cover snap/cue-pair in isolation; this proves the pipeline calls them with the right settings."""
import os
import sys
import tempfile
import types

import pytest


sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='cue-wire-test-'))

from audio_analysis.base import AudioAnalysisResult, AudioSegmentSignal  # noqa: E402
from main_app.pipeline import detect
from tests.unit.pipeline_test_utils import stub_clear_fallback


def _cue(start, end, conf=0.95, label='ding'):
    return AudioSegmentSignal(
        start=start, end=end, signal_type='audio_cue', confidence=conf,
        details={'source': 'template', 'label': label},
    )


class _StubDB:
    def __init__(self, create_from_pairs):
        self._bools = {'audio_cue_create_from_pairs': create_from_pairs}
        self.recorded = []

    def get_podcast_cue_settings_overrides(self, podcast_id):
        # No per-feed overrides in this stub; the resolver falls back to globals.
        return {
            'cue_create_from_pairs_override': None,
            'cue_pair_min_break_override': None,
            'cue_pair_max_break_override': None,
            'cue_pair_max_break_fraction_override': None,
            'cue_snap_confidence_override': None,
            'cue_snap_lead_override': None,
            'cue_snap_lag_override': None,
            'cue_block_reach_override': None,
        }

    def get_setting_bool(self, key, default=False):
        return self._bools.get(key, default)

    def get_setting(self, key):
        return '60.0' if key == 'review_max_boundary_shift' else None

    def get_setting_float(self, key, default=0.0):
        return default

    def upsert_episode(self, *a, **k):
        return 1

    def record_cue_detections(self, podcast_id, episode_id, records):
        self.recorded.append((podcast_id, episode_id, records))
        return len(records)


def test_first_pass_applies_cue_pair_and_snap(monkeypatch):
    from main_app import processing

    # First-pass LLM returns one ad; the second break (around 300-360s) is missed.
    ad_result = {'status': 'success', 'ads': [{'start': 100.0, 'end': 160.0}]}
    monkeypatch.setattr(processing.ad_detector, 'process_transcript', lambda *a, **k: ad_result)
    monkeypatch.setattr(processing.storage, 'save_ads_json', lambda *a, **k: None)
    monkeypatch.setattr(processing.status_service, 'update_job_stage', lambda *a, **k: None)
    stub_clear_fallback(monkeypatch)
    monkeypatch.setattr(processing, 'db', _StubDB(create_from_pairs=True))

    analysis = AudioAnalysisResult()
    analysis.signals = [
        _cue(98.0, 99.5),     # near the LLM ad start -> snap start
        _cue(161.0, 161.6),   # near the LLM ad end -> snap end
        _cue(300.0, 300.5),   # bracket a missed break -> cue pair
        _cue(360.0, 360.5),
    ]

    ctx = types.SimpleNamespace(slug='wire-feed', episode_id='abcdef012345', podcast_id=1)
    ads, count, _ = detect._detect_ads_first_pass(
        ctx, segments=[], audio_path='x.mp3', skip_patterns=False,
        audio_analysis_result=analysis, progress_callback=None,
    )

    # Cue-pair synthesized the missed break (proves synthesize_ads_from_cue_pairs ran).
    pair = [a for a in ads if a.get('detection_stage') == 'cue_pair']
    assert len(pair) == 1
    assert pair[0]['start'] == 299.95
    assert pair[0]['end'] == 360.55

    # Boundary snap moved the LLM ad's edges to the cues (proves snap ran).
    llm = next(a for a in ads if 99 < a['start'] < 101 or 'cue_snap' in a)
    assert 'cue_snap' in llm
    assert llm['start'] == 97.95
    assert llm['end'] == 161.65

    # Telemetry wiring: every template cue recorded with its outcome (proves
    # the pipeline calls build_cue_detection_records + record_cue_detections).
    assert len(processing.db.recorded) == 1
    pid, eid, records = processing.db.recorded[0]
    assert pid == 1 and eid == 'abcdef012345'
    assert sorted(r['outcome'] for r in records) == ['pair', 'pair', 'snap', 'snap']


def test_first_pass_no_cue_pair_when_setting_off(monkeypatch):
    from main_app import processing

    ad_result = {'status': 'success', 'ads': [{'start': 100.0, 'end': 160.0}]}
    monkeypatch.setattr(processing.ad_detector, 'process_transcript', lambda *a, **k: ad_result)
    monkeypatch.setattr(processing.storage, 'save_ads_json', lambda *a, **k: None)
    monkeypatch.setattr(processing.status_service, 'update_job_stage', lambda *a, **k: None)
    stub_clear_fallback(monkeypatch)
    monkeypatch.setattr(processing, 'db', _StubDB(create_from_pairs=False))

    analysis = AudioAnalysisResult()
    analysis.signals = [_cue(300.0, 300.5), _cue(360.0, 360.5)]

    ctx = types.SimpleNamespace(slug='wire-feed', episode_id='abcdef012345', podcast_id=1)
    ads, _, _ = detect._detect_ads_first_pass(
        ctx, segments=[], audio_path='x.mp3', skip_patterns=False,
        audio_analysis_result=analysis, progress_callback=None,
    )
    # Setting off -> no synthesized ad.
    assert not any(a.get('detection_stage') == 'cue_pair' for a in ads)


@pytest.mark.parametrize(('episode_duration', 'pair_count'), [(200.0, 1), (0.0, 0)])
def test_pair_fraction_uses_audio_duration_with_transcript_fallback(monkeypatch, episode_duration, pair_count):
    from main_app import processing

    ad_result = {'status': 'success', 'ads': []}
    monkeypatch.setattr(processing.ad_detector, 'process_transcript', lambda *a, **k: ad_result)
    monkeypatch.setattr(processing.storage, 'save_ads_json', lambda *a, **k: None)
    monkeypatch.setattr(processing.status_service, 'update_job_stage', lambda *a, **k: None)
    stub_clear_fallback(monkeypatch)
    db = _StubDB(create_from_pairs=True)
    overrides = db.get_podcast_cue_settings_overrides(1)
    overrides['cue_pair_max_break_fraction_override'] = 0.4
    monkeypatch.setattr(db, 'get_podcast_cue_settings_overrides', lambda _: overrides)
    monkeypatch.setattr(processing, 'db', db)
    analysis = AudioAnalysisResult(signals=[_cue(100.0, 110.0), _cue(162.0, 170.0)])
    ctx = types.SimpleNamespace(slug='wire-feed', episode_id='abcdef012345', podcast_id=1)
    ads, _, _ = detect._detect_ads_first_pass(
        ctx, segments=[{'start': 0.0, 'end': 165.0, 'text': 'Episode speech'}],
        audio_path='x.mp3', skip_patterns=False, audio_analysis_result=analysis,
        progress_callback=None, episode_duration=episode_duration)
    pairs = [ad for ad in ads if ad.get('detection_stage') == 'cue_pair']
    assert len(pairs) == pair_count
    if pairs:
        assert (pairs[0]['start'], pairs[0]['end']) == (99.95, 170.05)


def _cut_cue(start, end, cut, cue_type='show_intro'):
    return AudioSegmentSignal(
        start=start, end=end, signal_type='audio_cue', confidence=0.95,
        details={'source': 'template', 'label': 'jingle', 'template_id': 5,
                 'cue_type': cue_type, 'role': 'non_ad', 'cut_matches': cut},
    )


@pytest.mark.parametrize(('cut', 'feed_default', 'expected'),
                         [(True, False, 1), (None, True, 1), (False, True, 0), (None, False, 0)])
def test_first_pass_cue_cut_markers(monkeypatch, cut, feed_default, expected):
    from main_app import processing

    ad_result = {'status': 'success', 'ads': []}
    monkeypatch.setattr(processing.ad_detector, 'process_transcript', lambda *a, **k: ad_result)
    monkeypatch.setattr(processing.storage, 'save_ads_json', lambda *a, **k: None)
    monkeypatch.setattr(processing.status_service, 'update_job_stage', lambda *a, **k: None)
    stub_clear_fallback(monkeypatch)
    db = _StubDB(create_from_pairs=False)
    monkeypatch.setattr(processing, 'db', db)
    real = detect.resolve_feed_cue_settings
    monkeypatch.setattr(detect, 'resolve_feed_cue_settings',
                        lambda d, pid: {**real(d, pid), 'cut_matches': feed_default})

    analysis = AudioAnalysisResult()
    analysis.signals = [_cut_cue(2.0, 6.0, cut)]
    ctx = types.SimpleNamespace(slug='wire-feed', episode_id='abcdef012345', podcast_id=1)
    ads, _, _ = detect._detect_ads_first_pass(
        ctx, segments=[], audio_path='x.mp3', skip_patterns=False,
        audio_analysis_result=analysis, progress_callback=None,
    )
    matches = [a for a in ads if a.get('detection_stage') == 'cue_match']
    assert len(matches) == expected
    if expected:
        assert (matches[0]['start'], matches[0]['end'], matches[0]['category']) == (2.0, 6.0, 'intro')
        assert [r['outcome'] for r in db.recorded[0][2]] == ['cut']


def test_exclude_opening_ads_keeps_non_sponsor_cue_match_only():
    intro = {'start': 2.0, 'end': 6.0, 'detection_stage': 'cue_match', 'category': 'intro'}
    sponsor = {'start': 3.0, 'end': 5.0, 'detection_stage': 'cue_match', 'category': 'sponsor'}
    llm = {'start': 3.0, 'end': 40.0, 'detection_stage': 'claude'}
    assert detect._exclude_opening_ads([intro, sponsor, llm], 10.0) == [intro]
