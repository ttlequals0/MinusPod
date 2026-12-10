"""Unit tests for cue block anchoring: cuts start at an ad-break cue and gaps between the ads that follow close."""
import copy
import json
import os
import tempfile

os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='cue_block_test_'))
os.environ.setdefault('SECRET_KEY', 'test-secret')

import pytest

from ad_detector.cue_block_anchor import (
    ANCHOR_FLAG, JOIN_FLAG, _SYNC_KEYS, anchor_cue_blocks, sync_block_edit,
)
from ad_detector.cue_boundary_snap import SNAP_GAP_SECONDS, cue_snap_edge_limit
from audio_analysis.base import AudioSegmentSignal
from audio_processor import AudioProcessor
from utils.markers import learning_bounds, parse_ad_markers
from utils.time import merge_cut_spans

SETTINGS = {'block_reach': 180.0, 'snap_confidence': 0.8, 'cut_matches': True}


def _cue(start, end, conf=0.906, role='boundary', cue_type='ad_break_boundary', template_id=7, **extra):
    return AudioSegmentSignal(
        start=start, end=end, signal_type='audio_cue', confidence=conf,
        details={'source': 'template', 'label': 'bumper', 'template_id': template_id,
                 'role': role, 'cue_type': cue_type, **extra})


def _ad(start, end, **extra):
    return {'start': start, 'end': end, 'confidence': 0.95, 'was_cut': True,
            'validation': {'flags': []}, **extra}


def _spans(markers):
    return [(m['start'], m['end']) for m in markers]


def test_disabled_at_zero_reach():
    ads = [_ad(1771.8, 1911.3), _ad(2055.0, 2169.8)]
    before = [dict(a) for a in ads]
    out = anchor_cue_blocks(ads, [_cue(1700.3, 1708.9)], {**SETTINGS, 'block_reach': 0.0})
    assert out == []
    assert [{k: v for k, v in a.items()} for a in ads] == before


def test_start_anchored_at_cue_start_when_cutting_matches():
    ads = [_ad(100.0, 160.0)]
    out = anchor_cue_blocks(ads, [_cue(60.0, 68.0)], SETTINGS)
    assert len(out) == 1 and out[0]['gaps_joined'] == 0 and out[0]['anchored'] is True
    assert ads[0]['start'] == pytest.approx(60.0 - SNAP_GAP_SECONDS)
    record = ads[0]['cue_snap']['start']
    assert record['block_anchor'] is True and record['original'] == 100.0
    assert record['remove_with_ad'] is True and record['template_id'] == 7
    assert '_skip_pattern_learning' not in ads[0]
    assert ANCHOR_FLAG in ads[0]['validation']['flags']
    assert cue_snap_edge_limit(record, 'start') == pytest.approx(60.0 - SNAP_GAP_SECONDS)


def test_start_anchored_after_cue_when_not_cutting_matches():
    ads = [_ad(100.0, 160.0)]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0)], {**SETTINGS, 'cut_matches': False})
    assert ads[0]['start'] == pytest.approx(68.0 + SNAP_GAP_SECONDS)
    assert ads[0]['cue_snap']['start']['remove_with_ad'] is False


def test_template_cut_matches_override_wins_over_feed_default():
    ads = [_ad(100.0, 160.0)]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0, cut_matches=False)], SETTINGS)
    assert ads[0]['start'] == pytest.approx(68.0 + SNAP_GAP_SECONDS)


def test_remove_with_ad_off_keeps_the_cue():
    ads = [_ad(100.0, 160.0)]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0, remove_with_ad=False)], SETTINGS)
    assert ads[0]['start'] == pytest.approx(68.0 + SNAP_GAP_SECONDS)


def test_cue_beyond_reach_is_not_anchored():
    ads = [_ad(400.0, 460.0)]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0)], SETTINGS)
    assert _spans(ads) == [(400.0, 460.0)]
    assert 'cue_snap' not in ads[0]


def test_reach_is_measured_from_cue_end():
    ads = [_ad(248.0, 300.0)]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0)], SETTINGS)
    assert ads[0]['start'] == pytest.approx(60.0 - SNAP_GAP_SECONDS)
    ads = [_ad(248.5, 300.0)]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0)], SETTINGS)
    assert ads[0]['start'] == 248.5


@pytest.mark.parametrize('cue, anchors', [
    (_cue(60.0, 68.0, role='start', cue_type='ad_break_start'), True),
    (_cue(60.0, 68.0, conf=0.79), False),
    (_cue(60.0, 68.0, role='end'), False),
    (_cue(60.0, 68.0, role='non_ad', cue_type='show_intro'), False),
    (AudioSegmentSignal(60.0, 68.0, 'audio_cue', 0.95, {'source': 'spectral'}), False),
])
def test_cue_eligibility(cue, anchors):
    ads = [_ad(100.0, 160.0)]
    out = anchor_cue_blocks(ads, [cue], SETTINGS)
    if anchors:
        assert ads[0]['start'] < 60.0
    else:
        assert out == []
        assert _spans(ads) == [(100.0, 160.0)]


def test_gap_within_reach_joined_and_beyond_reach_not():
    ads = [_ad(100.0, 160.0), _ad(250.0, 300.0), _ad(600.0, 650.0)]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0)], SETTINGS)
    assert _spans(ads) == [(pytest.approx(59.95), 250.0), (250.0, 300.0), (600.0, 650.0)]
    assert ads[0]['cue_block']['original_end'] == 160.0
    assert 'cue_block' not in ads[1]
    assert JOIN_FLAG in ads[0]['validation']['flags']


def test_joined_markers_stay_separate_and_merge_at_cut_time():
    ads = [_ad(100.0, 160.0, sponsor='Acme'), _ad(250.0, 300.0, sponsor='Beta')]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0)], SETTINGS)
    assert [a['sponsor'] for a in ads] == ['Acme', 'Beta']
    merged = merge_cut_spans(ads)
    assert len(merged) == 1 and merged[0][:2] == [pytest.approx(59.95), 300.0]
    applied = AudioProcessor().compute_applied_cuts(ads, 3600.0)
    assert [(c['start'], c['end']) for c in applied] == [(pytest.approx(59.95), 300.0)]


def test_measured_episode_becomes_one_continuous_cut():
    ads = [_ad(1771.8, 1911.3), _ad(2055.0, 2169.8)]
    anchor_cue_blocks(ads, [_cue(1700.3, 1708.9)], SETTINGS)
    applied = AudioProcessor().compute_applied_cuts(ads, 3600.0)
    assert len(applied) == 1
    assert applied[0]['start'] == pytest.approx(1700.25)
    assert applied[0]['end'] == pytest.approx(2169.8)


def test_cue_inside_a_marker_only_joins():
    ads = [_ad(60.0, 100.0, detection_stage='cue_match'), _ad(150.0, 200.0)]
    out = anchor_cue_blocks(ads, [_cue(60.0, 68.0)], SETTINGS)
    assert len(out) == 1 and out[0]['anchored'] is False
    assert out[0]['old_start'] == out[0]['new_start'] == 60.0
    assert _spans(ads) == [(60.0, 150.0), (150.0, 200.0)]
    assert 'cue_snap' not in ads[0]


def test_joining_is_idempotent():
    ads = [_ad(100.0, 160.0), _ad(250.0, 300.0)]
    cues = [_cue(60.0, 68.0)]
    anchor_cue_blocks(ads, cues, SETTINGS)
    snapshot = [dict(a) for a in ads]
    anchor_cue_blocks(ads, cues, SETTINGS)
    assert ads == snapshot


@pytest.mark.parametrize('barrier', [
    {'start': 80.0, 'end': 90.0},
])
def test_protected_span_between_cue_and_marker_blocks_anchor(barrier):
    ads = [_ad(100.0, 160.0)]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0)], SETTINGS, protected=[barrier])
    assert _spans(ads) == [(100.0, 160.0)]


@pytest.mark.parametrize('between, protected', [
    ([_ad(250.0, 300.0), _ad(330.0, 380.0)], [{'start': 300.0, 'end': 325.0}]),
    ([_ad(170.0, 240.0, action_applied='keep', was_cut=False), _ad(250.0, 300.0)], []),
    ([_ad(170.0, 240.0, reviewer_verdict='reject', source='reviewer', was_cut=False),
      _ad(250.0, 300.0)], []),
], ids=['protected_span', 'keep_like_marker', 'reviewer_rejected_marker'])
def test_barrier_in_gap_stops_join(between, protected):
    ads = [_ad(100.0, 160.0), *between]
    before = _spans(ads[1:])
    anchor_cue_blocks(ads, [_cue(60.0, 68.0)], SETTINGS, protected=protected)
    assert _spans(ads[1:]) == before
    first_end = 250.0 if protected else 160.0
    assert _spans(ads[:1]) == [(pytest.approx(59.95), first_end)]


def test_confident_show_cue_stops_anchor_and_join():
    show = _cue(80.0, 90.0, role='non_ad', cue_type='show_intro', template_id=9)
    ads = [_ad(100.0, 160.0)]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0), show], SETTINGS)
    assert _spans(ads) == [(100.0, 160.0)]
    ads = [_ad(100.0, 160.0), _ad(250.0, 300.0)]
    show = _cue(200.0, 210.0, role='non_ad', cue_type='show_outro', template_id=9)
    anchor_cue_blocks(ads, [_cue(60.0, 68.0), show], SETTINGS)
    assert ads[0]['end'] == 160.0


def test_low_confidence_show_cue_does_not_stop():
    show = _cue(200.0, 210.0, conf=0.5, role='non_ad', cue_type='show_outro', template_id=9)
    ads = [_ad(100.0, 160.0), _ad(250.0, 300.0)]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0), show], SETTINGS)
    assert ads[0]['end'] == 250.0


def test_another_start_cue_in_the_gap_ends_the_block_and_starts_its_own():
    ads = [_ad(100.0, 160.0), _ad(260.0, 300.0)]
    second = _cue(200.0, 208.0, template_id=8)
    out = anchor_cue_blocks(ads, [_cue(60.0, 68.0), second], SETTINGS)
    assert len(out) == 2
    assert _spans(ads) == [(pytest.approx(59.95), 160.0), (pytest.approx(199.95), 300.0)]


def test_another_cue_between_cue_and_first_marker_blocks_that_anchor():
    ads = [_ad(150.0, 200.0)]
    out = anchor_cue_blocks(ads, [_cue(60.0, 68.0), _cue(100.0, 108.0, template_id=8)], SETTINGS)
    assert len(out) == 1
    assert ads[0]['start'] == pytest.approx(99.95)
    assert ads[0]['cue_snap']['start']['template_id'] == 8


def test_end_role_cue_in_the_gap_stops_join():
    ads = [_ad(100.0, 160.0), _ad(250.0, 300.0)]
    end_cue = _cue(200.0, 205.0, role='end', cue_type='ad_break_end', template_id=8)
    anchor_cue_blocks(ads, [_cue(60.0, 68.0), end_cue], SETTINGS)
    assert ads[0]['end'] == 160.0


def test_duplicate_match_of_the_same_cue_does_not_stop():
    ads = [_ad(100.0, 160.0)]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0), _cue(60.2, 68.1, template_id=8)], SETTINGS)
    assert ads[0]['start'] == pytest.approx(59.95)


def test_held_marker_in_gap_is_untouched_and_stops_the_join():
    held = _ad(170.0, 240.0, held_for_review=True, was_cut=False)
    ads = [_ad(100.0, 160.0), held, _ad(250.0, 300.0)]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0)], SETTINGS)
    assert (held['start'], held['end']) == (170.0, 240.0)
    assert 'cue_snap' not in held and 'cue_block' not in held
    assert ads[0]['end'] == 160.0
    assert (ads[2]['start'], ads[2]['end']) == (250.0, 300.0)


def test_held_marker_between_cue_and_first_cut_blocks_the_anchor():
    held = _ad(80.0, 95.0, held_for_review=True, was_cut=False)
    ads = [held, _ad(100.0, 160.0)]
    out = anchor_cue_blocks(ads, [_cue(60.0, 68.0)], SETTINGS)
    assert out == []
    assert (ads[1]['start'], ads[1]['end']) == (100.0, 160.0)


def test_held_marker_is_never_the_anchor_target():
    held = _ad(100.0, 160.0, held_for_review=True, was_cut=False)
    anchor_cue_blocks([held], [_cue(60.0, 68.0)], SETTINGS)
    assert (held['start'], held['end']) == (100.0, 160.0)


def test_user_confirmed_marker_keeps_its_approved_edges():
    confirmed = _ad(100.0, 160.0, validation={'flags': [], 'user_confirmed': True})
    later = _ad(250.0, 300.0)
    anchor_cue_blocks([confirmed, later], [_cue(60.0, 68.0)], SETTINGS)
    assert (confirmed['start'], confirmed['end']) == (100.0, 160.0)


def test_two_blocks_are_independent():
    ads = [_ad(100.0, 160.0), _ad(200.0, 240.0), _ad(1000.0, 1060.0), _ad(1100.0, 1150.0)]
    cues = [_cue(60.0, 68.0), _cue(940.0, 948.0, template_id=8)]
    out = anchor_cue_blocks(ads, cues, SETTINGS)
    assert [b['gaps_joined'] for b in out] == [1, 1]
    assert _spans(ads) == [(pytest.approx(59.95), 200.0), (200.0, 240.0),
                           (pytest.approx(939.95), 1100.0), (1100.0, 1150.0)]


def test_edit_invalidates_edge_provenance_and_reviewer_locks():
    ad = _ad(100.0, 160.0, quote_aligned_start=True, quote_start=100.0, word_timed_end=160.0,
             reviewer_locked_start=100.0, reviewer_locked_end=160.0, end_extended_by_content=True)
    later = _ad(250.0, 300.0)
    anchor_cue_blocks([ad, later], [_cue(60.0, 68.0)], SETTINGS)
    for key in ('quote_aligned_start', 'quote_start', 'word_timed_end', 'reviewer_locked_start',
                'reviewer_locked_end', 'end_extended_by_content'):
        assert key not in ad


def test_sync_copies_the_edit_onto_a_separate_master():
    cut = _ad(100.0, 160.0, reviewer_locked_start=100.0)
    master = _ad(100.0, 160.0, reviewer_locked_start=100.0)
    anchor_cue_blocks([cut, _ad(250.0, 300.0)], [_cue(60.0, 68.0)], SETTINGS)
    sync_block_edit(cut, master)
    assert (master['start'], master['end']) == (cut['start'], cut['end'])
    assert master['cue_snap']['start']['block_anchor'] is True
    assert master['cue_snap'] is not cut['cue_snap']
    assert '_skip_pattern_learning' not in master
    assert 'reviewer_locked_start' not in master
    assert {ANCHOR_FLAG, JOIN_FLAG} <= set(master['validation']['flags'])


def test_ordinary_snap_record_already_at_the_cue_is_left_alone():
    ad = _ad(59.95, 160.0, cue_snap={'start': {'cue_start': 60.0}})
    anchor_cue_blocks([ad], [_cue(60.0, 68.0)], SETTINGS)
    assert ad['start'] == 59.95 and ad['cue_snap'] == {'start': {'cue_start': 60.0}}


def test_anchor_never_moves_a_start_later():
    ad = _ad(62.0, 160.0)
    anchor_cue_blocks([ad], [_cue(60.0, 68.0)], {**SETTINGS, 'cut_matches': False})
    assert ad['start'] == 62.0


def test_sync_keys_cover_every_field_a_block_edit_writes():
    cases = [([_ad(100.0, 160.0), _ad(250.0, 300.0)], _cue(60.0, 68.0)),
             ([_ad(60.0, 100.0), _ad(150.0, 200.0)], _cue(60.0, 68.0))]
    rich = dict(quote_aligned_start=True, quote_start=100.0, quote_aligned_end=True, quote_end=160.0,
                word_timed_start=100.0, word_timed_end=160.0, reviewer_locked_start=100.0,
                reviewer_locked_end=160.0, end_extended_by_content=True, tail_splice_snap={'x': 1})
    for ads, cue in cases:
        ads[0].update(rich)
        before = [copy.deepcopy(a) for a in ads]
        anchor_cue_blocks(ads, [cue], SETTINGS)
        for old, new in zip(before, ads, strict=True):
            touched = {k for k in set(old) | set(new) if old.get(k) != new.get(k)}
            assert touched - {'validation'} <= set(_SYNC_KEYS)


def test_learning_bounds_use_the_original_read():
    anchored = [_ad(100.0, 160.0)]
    anchor_cue_blocks(anchored, [_cue(60.0, 68.0)], SETTINGS)
    assert learning_bounds(anchored[0]) == (100.0, 160.0)

    extended = [_ad(60.0, 100.0), _ad(150.0, 200.0)]
    anchor_cue_blocks(extended, [_cue(60.0, 68.0)], SETTINGS)
    assert extended[0]['end'] == 150.0
    assert learning_bounds(extended[0]) == (60.0, 100.0)

    both = [_ad(100.0, 160.0), _ad(250.0, 300.0)]
    anchor_cue_blocks(both, [_cue(60.0, 68.0)], SETTINGS)
    assert (both[0]['start'], both[0]['end']) == (pytest.approx(59.95), 250.0)
    assert learning_bounds(both[0]) == (100.0, 160.0)


def test_learning_bounds_survive_the_saved_json_round_trip():
    ads = [_ad(100.0, 160.0), _ad(250.0, 300.0)]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0)], SETTINGS)
    loaded = parse_ad_markers(json.dumps(ads))
    assert learning_bounds(loaded[0]) == (100.0, 160.0)


def test_learning_bounds_ignore_the_record_once_an_edge_was_edited():
    ads = [_ad(100.0, 160.0), _ad(250.0, 300.0)]
    anchor_cue_blocks(ads, [_cue(60.0, 68.0)], SETTINGS)
    ads[0]['start'], ads[0]['end'] = 120.0, 240.0
    assert learning_bounds(ads[0]) == (120.0, 240.0)


def test_learning_bounds_unchanged_without_a_block_record():
    ad = _ad(100.0, 160.0, cue_snap={'start': {'original': 110.0, 'shift_seconds': -10.0}})
    assert learning_bounds(ad) == (100.0, 160.0)
