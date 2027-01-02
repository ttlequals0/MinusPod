"""Processed/original twin pairing through AdValidator.

validate() sorts, merges and drops ads, so positional keep_indices pairing could attach a surviving processed
ad to the wrong original twin (after A+B merge, C paired with B's original). Each original now travels
through validation as a reference on the processed dict.
"""
import threading
from contextlib import ExitStack
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('validate_vads_test_')
from audio_processor import AudioProcessor
from main_app.pipeline.verify import _drop_uncovered_pass2_ads, _gate_verification_ads_by_confidence, _recut_processed_audio, _validate_verification_ads
import main_app.processing as processing
from main_app.pipeline import detect, verify, recut
from main_app.pipeline import recut as recut_stage, finalize as finalize_stage, failure as failure_stage
import main_app.verification_reconciliation as vr
from main_app.pipeline import common, transcribe, signals, review, cuts, publish
import main_app.verification_reconciliation
from tests.unit.pass2_test_utils import _approval_db, _user_corrections


def _seg(start, end, text='spoken content here'):
    return {'start': start, 'end': end, 'text': text}


def _db():
    db = MagicMock()
    db.get_false_positive_corrections.return_value = []
    db.get_confirmed_corrections.return_value = []
    return db


def _segments(duration=600.0):
    # Continuous speech so _merge_close_ads only merges sub-5s gaps, not
    # silent gaps up to MAX_SILENT_GAP.
    return [_seg(t, t + 30.0) for t in range(0, int(duration), 30)]


def _run(processed, original, duration=600.0, keep_barriers_processed=None):
    return _validate_verification_ads(
        'show', 'ep1', processed, original, _segments(duration),
        ads_to_remove=[], episode_description=None,
        min_cut_confidence=0.8, db=_db(),
        processed_duration=duration,
        keep_barriers_processed=keep_barriers_processed,
    )


def test_merge_keeps_correct_twin_for_later_ad():
    # A and B sit 3s apart (< MERGE_GAP_THRESHOLD=5.0) and merge; C is far
    # away. Pre-fix, positional pairing matched merged-AB with A's original
    # and C with B's original. C must pair with C's own original.
    processed = [
        {'start': 100.0, 'end': 130.0, 'confidence': 0.9},
        {'start': 133.0, 'end': 160.0, 'confidence': 0.9},
        {'start': 400.0, 'end': 430.0, 'confidence': 0.9},
    ]
    original = [
        {'start': 1100.0, 'end': 1130.0, 'marker': 'A'},
        {'start': 1133.0, 'end': 1160.0, 'marker': 'B'},
        {'start': 1400.0, 'end': 1430.0, 'marker': 'C'},
    ]
    kept_proc, kept_orig = _run(processed, original)

    assert len(kept_proc) == len(kept_orig) == 2
    # Merged span keeps the surviving (first) ad's twin.
    assert kept_orig[0]['marker'] == 'A'
    # The far ad pairs with its own original, not B's.
    assert kept_proc[1]['start'] == 400.0
    assert kept_orig[1]['marker'] == 'C'


def test_merge_preserves_later_measured_split_fragment():
    processed = [
        {'start': 100.0, 'end': 102.0, 'confidence': 0.85},
        {'start': 106.0, 'end': 108.0, 'confidence': 0.85,
         '_measured_split_fragment': True},
    ]
    original = [
        {'start': 1100.0, 'end': 1102.0},
        {'start': 1106.0, 'end': 1108.0},
    ]

    kept_proc, kept_orig = _run(processed, original)

    assert kept_proc[0]['_measured_split_fragment'] is True
    # The twin's span grew with the merge, so it records the same members.
    assert kept_orig[0] == {
        'start': 1100.0,
        'end': 1108.0,
        '_measured_split_fragment': True,
        'merged_distinct_ads': True,
        'merged_protected_start': 1100.0,
        'merged_protected_end': 1108.0,
        'merged_member_spans': [
            {'start': 1100.0, 'end': 1102.0, 'stage': None},
            {'start': 1106.0, 'end': 1108.0, 'stage': None},
        ],
    }
    applied = AudioProcessor().compute_applied_cuts(kept_proc, 600.0)
    assert [(cut['start'], cut['end']) for cut in applied] == [(100.0, 108.0)]


def test_unsorted_input_pairs_by_identity_not_position():
    # validate() sorts by start; positional pairing against the unsorted
    # original list would swap the twins.
    processed = [
        {'start': 400.0, 'end': 430.0, 'confidence': 0.9},
        {'start': 100.0, 'end': 130.0, 'confidence': 0.9},
    ]
    original = [
        {'start': 1400.0, 'end': 1430.0, 'marker': 'late'},
        {'start': 1100.0, 'end': 1130.0, 'marker': 'early'},
    ]
    kept_proc, kept_orig = _run(processed, original)

    assert len(kept_proc) == len(kept_orig) == 2
    by_start = dict(zip([p['start'] for p in kept_proc],
                        [o['marker'] for o in kept_orig], strict=True))
    assert by_start[100.0] == 'early'
    assert by_start[400.0] == 'late'


def test_invalid_ad_drops_with_its_twin():
    # end <= start is dropped by validate(); its twin must drop too and the
    # lists stay equal length.
    processed = [
        {'start': 130.0, 'end': 130.0, 'confidence': 0.9},
        {'start': 400.0, 'end': 430.0, 'confidence': 0.9},
    ]
    original = [
        {'start': 1130.0, 'end': 1130.0, 'marker': 'degenerate'},
        {'start': 1400.0, 'end': 1430.0, 'marker': 'good'},
    ]
    kept_proc, kept_orig = _run(processed, original)

    assert len(kept_proc) == len(kept_orig) == 1
    assert kept_orig[0]['marker'] == 'good'


def test_pairing_key_never_leaks_into_outputs():
    processed = [
        {'start': 100.0, 'end': 130.0, 'confidence': 0.9},
        {'start': 400.0, 'end': 430.0, 'confidence': 0.9},
    ]
    original = [
        {'start': 1100.0, 'end': 1130.0},
        {'start': 1400.0, 'end': 1430.0},
    ]
    kept_proc, kept_orig = _run(processed, original)

    for ad in kept_proc + kept_orig + processed + original:
        assert '_orig_twin' not in ad


def test_kept_tail_blocks_trailing_ad_extension():
    processed = [
        {'start': 100.0, 'end': 140.0, 'confidence': 0.9,
         'category': 'sponsor'},
    ]
    original = [
        {'start': 1100.0, 'end': 1140.0, 'marker': 'removable'},
    ]
    kept_tail = [
        {'start': 145.0, 'end': 165.0, 'confidence': 0.9,
         'category': 'self_promo', 'action_applied': 'keep'},
    ]

    kept_proc, kept_orig = _run(
        processed, original, duration=170.0,
        keep_barriers_processed=kept_tail,
    )

    assert len(kept_proc) == len(kept_orig) == 1
    assert kept_proc[0]['end'] == 140.0
    assert kept_orig[0]['marker'] == 'removable'


def test_kept_range_between_candidates_blocks_their_merge():
    """The kept ranges reach the validator as kept_spans; a 3 s gap holding one does not merge."""
    processed = [
        {'start': 100.0, 'end': 130.0, 'confidence': 0.9, 'category': 'sponsor'},
        {'start': 133.0, 'end': 160.0, 'confidence': 0.9, 'category': 'sponsor'},
    ]
    original = [{'start': 1100.0, 'end': 1130.0}, {'start': 1133.0, 'end': 1160.0}]

    merged, _ = _run([dict(a) for a in processed], [dict(a) for a in original])
    assert [(a['start'], a['end']) for a in merged] == [(100.0, 160.0)]

    kept = [{'start': 130.5, 'end': 132.5, 'category': 'self_promo', 'action_applied': 'keep'}]
    apart, _ = _run([dict(a) for a in processed], [dict(a) for a in original],
                    keep_barriers_processed=kept)
    assert [(a['start'], a['end']) for a in apart] == [(100.0, 130.0), (133.0, 160.0)]


def test_recut_carries_kept_tail_to_applied_cut_computation():
    processor = MagicMock()
    processor.process_episode.return_value = None
    cuts = [
        {'start': 100.0, 'end': 140.0, 'action_applied': 'remove'},
    ]
    barriers = [
        {'start': 145.0, 'end': 165.0, 'action_applied': 'keep'},
    ]

    path, applied, ok = _recut_processed_audio(
        'show', 'ep1', '/tmp/nonexistent-pass2.mp3', cuts, processor,
        cut_barriers=barriers,
    )

    assert path == '/tmp/nonexistent-pass2.mp3'
    assert applied is None
    assert ok is False
    processor.process_episode.assert_called_once_with(
        '/tmp/nonexistent-pass2.mp3',
        [{'start': 100.0, 'end': 140.0, 'action_applied': 'remove',
          'beep': False}],
        cut_barriers=barriers, hard_barriers=None,
    )


def test_explicit_duration_is_validator_clamp_target():
    # Real file duration (520) is shorter than the last transcript segment
    # end (600): an ad overrunning the file must clamp to the real duration.
    processed = [{'start': 500.0, 'end': 590.0, 'confidence': 0.9}]
    original = [{'start': 1500.0, 'end': 1590.0, 'marker': 'tail'}]
    kept_proc, kept_orig = _validate_verification_ads(
        'show', 'ep1', processed, original, _segments(600.0),
        ads_to_remove=[], episode_description=None,
        min_cut_confidence=0.8, db=_db(), processed_duration=520.0,
    )
    assert len(kept_proc) == 1
    assert kept_proc[0]['end'] <= 520.0


def test_missing_duration_falls_back_to_last_segment_end():
    processed = [{'start': 500.0, 'end': 590.0, 'confidence': 0.9}]
    original = [{'start': 1500.0, 'end': 1590.0}]
    kept_proc, _ = _validate_verification_ads(
        'show', 'ep1', processed, original, _segments(600.0),
        ads_to_remove=[], episode_description=None,
        min_cut_confidence=0.8, db=_db(),
    )
    assert len(kept_proc) == 1
    assert kept_proc[0]['end'] <= 600.0


# ---------- Pass-2 gate held-for-review diversion ----------


def _held_proc(start, end, confidence=0.92, hold_reason='max_duration'):
    """Processed-coord ad with held_for_review set (as the validator would emit)."""
    return {
        'start': start, 'end': end,
        'confidence': confidence,
        'held_for_review': True,
        'hold_reason': hold_reason,
        'validation': {
            'decision': 'REVIEW',
            'adjusted_confidence': confidence,
        },
    }


def _plain_proc(start, end, confidence=0.92):
    """Processed-coord ad, not held."""
    return {
        'start': start, 'end': end,
        'confidence': confidence,
        'validation': {
            'decision': 'ACCEPT',
            'adjusted_confidence': confidence,
        },
    }


def _orig(start, end, marker='x'):
    return {'start': start, 'end': end, 'marker': marker}


def _held_marker(start, end, hold_reason='no_cue_evidence'):
    return {'start': start, 'end': end, 'held_for_review': True,
            'was_cut': False, 'hold_reason': hold_reason}


def test_held_pass2_ad_diverts_to_v_ads_held():
    """A held pass-2 ad must land in v_ads_held, NOT in v_ads_for_ui or v_ads_to_cut."""
    proc = [_held_proc(100.0, 160.0)]
    orig = [_orig(1100.0, 1160.0, 'held')]

    v_ads_to_cut, v_ads_for_ui, v_ads_held, _n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8,
    )

    assert v_ads_to_cut == []
    assert v_ads_for_ui == []
    assert len(v_ads_held) == 1
    held = v_ads_held[0]
    # Must be the original-coord twin
    assert held['marker'] == 'held'
    # was_cut must be False
    assert held.get('was_cut') is False
    # held fields must be propagated from the processed ad
    assert held.get('held_for_review') is True
    assert held.get('hold_reason') == 'max_duration'


def test_non_held_pass2_ad_behavior_unchanged():
    """A plain above-threshold pass-2 ad still goes to v_ads_to_cut and v_ads_for_ui;
    v_ads_held is empty. Byte-identical behavior when no held ads present."""
    proc = [_plain_proc(100.0, 160.0)]
    orig = [_orig(1100.0, 1160.0, 'plain')]

    v_ads_to_cut, v_ads_for_ui, v_ads_held, _n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8,
    )

    assert v_ads_held == []
    assert len(v_ads_to_cut) == 1
    assert len(v_ads_for_ui) == 1
    assert v_ads_for_ui[0]['marker'] == 'plain'
    assert v_ads_for_ui[0].get('was_cut') is True


def test_held_not_in_v_ads_for_ui():
    """v_ads_for_ui feeds the reviewer accepted pool and asset mapping;
    held ads must never appear there."""
    proc = [_held_proc(100.0, 160.0), _plain_proc(300.0, 360.0)]
    orig = [_orig(1100.0, 1160.0, 'held'), _orig(1300.0, 1360.0, 'plain')]

    _v_ads_to_cut, v_ads_for_ui, v_ads_held, _n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8,
    )

    ui_markers = [a['marker'] for a in v_ads_for_ui]
    assert 'held' not in ui_markers
    assert 'plain' in ui_markers
    held_markers = [a['marker'] for a in v_ads_held]
    assert 'held' in held_markers


def test_held_was_cut_is_false():
    """The original-coord twin in v_ads_held must have was_cut=False."""
    proc = [_held_proc(200.0, 280.0, confidence=0.95, hold_reason='no_cue_evidence')]
    orig = [_orig(1200.0, 1280.0, 'nocue')]

    _, _, v_ads_held, _n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8,
    )

    assert len(v_ads_held) == 1
    assert v_ads_held[0].get('was_cut') is False
    assert v_ads_held[0].get('hold_reason') == 'no_cue_evidence'


def test_below_threshold_non_held_not_in_v_ads_held():
    """A below-threshold REVIEW that is NOT held should not go to v_ads_held;
    it stays in neither cut list (was_cut=False), and v_ads_held is empty."""
    proc = [{
        'start': 100.0, 'end': 160.0,
        'confidence': 0.5,
        'validation': {'decision': 'REVIEW', 'adjusted_confidence': 0.5},
    }]
    orig = [_orig(1100.0, 1160.0, 'lowconf')]

    v_ads_to_cut, v_ads_for_ui, v_ads_held, _n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8,
    )

    assert v_ads_to_cut == []
    assert v_ads_for_ui == []
    assert v_ads_held == []


# ---------- Pass-2 cut inside a pass-1 held span ----------


def test_pass2_cut_inside_pass1_held_span_is_dropped():
    """A pass-2 ad whose original span overlaps a pass-1 held span is dropped (never cut, never re-held).

    The pass-1 held marker already protects the region; a second held marker would double-count the review."""
    proc = [_plain_proc(100.0, 160.0)]  # would-be cut
    orig = [_orig(120.0, 250.0, 'inside')]  # original coords overlap held 100-500
    pass1_held = [_held_marker(100.0, 500.0)]

    v_ads_to_cut, v_ads_for_ui, v_ads_held, _n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=pass1_held,
    )

    assert v_ads_to_cut == [], "Ad inside a held span must not be cut"
    assert v_ads_for_ui == [], "Diverted ad must not enter the UI/reviewer pool"
    assert v_ads_held == [], "Overlapping ad is dropped, not re-held (no double-count)"
    assert orig[0].get('was_cut') is False


def test_pass2_cut_outside_pass1_held_span_still_cut():
    """A pass-2 ad not overlapping any held span cuts normally."""
    proc = [_plain_proc(100.0, 160.0)]
    orig = [_orig(600.0, 660.0, 'outside')]
    pass1_held = [_held_marker(100.0, 500.0)]

    v_ads_to_cut, v_ads_for_ui, _v_ads_held, _n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=pass1_held,
    )

    assert len(v_ads_to_cut) == 1
    assert v_ads_for_ui[0]['marker'] == 'outside'

# ---------- Differential-hold corroboration (pass-2 auto-approve) ----------


def _diff_hold(start, end):
    return {'start': start, 'end': end, 'held_for_review': True,
            'was_cut': False, 'hold_reason': 'differential_uncorroborated',
            'differential_uncorroborated': True}


def test_corroborating_ad_stamps_hold_and_is_still_dropped():
    """A confident pass-2 ad mostly inside a differential hold, covering
    nearly all of it, stamps the hold for auto-approval. The ad itself is
    still dropped: pending audio is never cut mid-pipeline."""
    proc = [_plain_proc(100.0, 249.0)]
    orig = [_orig(4875.8, 5024.8, 'diff')]
    hold = _diff_hold(4875.8, 5025.8)

    v_ads_to_cut, v_ads_for_ui, v_ads_held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold],
    )

    assert v_ads_to_cut == []
    assert v_ads_for_ui == []
    assert v_ads_held == []
    assert n == 1
    assert hold['pass2_corroborated'] is True
    assert any('Pass-2' in f for f in hold['validation']['flags'])
    # The hold itself must remain pending until the auto-approve recut.
    assert hold['held_for_review'] is True
    assert hold['was_cut'] is False
    assert orig[0].get('was_cut') is False


def test_short_ad_in_long_hold_does_not_stamp():
    """A 15s detection inside a 300s hold covers too little of it."""
    proc = [_plain_proc(100.0, 115.0)]
    orig = [_orig(1100.0, 1115.0, 'short')]
    hold = _diff_hold(1000.0, 1300.0)

    _cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold],
    )

    assert n == 0
    assert 'pass2_corroborated' not in hold


def test_graze_does_not_stamp():
    proc = [_plain_proc(100.0, 200.0)]
    orig = [_orig(4400.0, 4500.0, 'graze')]
    hold = _diff_hold(4480.0, 4600.0)  # 20s of the 100s ad inside

    _cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold],
    )

    assert n == 0
    assert 'pass2_corroborated' not in hold


def test_low_confidence_does_not_stamp():
    proc = [_plain_proc(990.0, 1150.0, confidence=0.5)]
    orig = [_orig(990.0, 1150.0, 'lowconf')]
    hold = _diff_hold(990.0, 1150.0)

    _cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold],
    )

    assert n == 0
    assert 'pass2_corroborated' not in hold


def test_non_releasable_hold_never_stamped():
    """no_cue_evidence is deliberately excluded from
    PASS2_AUTOAPPROVE_HOLD_REASONS: pass-2 ads can never carry cue evidence,
    so auto-approving them would neutralize cue gating."""
    proc = [_plain_proc(990.0, 1150.0)]
    orig = [_orig(990.0, 1150.0, 'nocue')]
    hold = _held_marker(990.0, 1150.0, hold_reason='no_cue_evidence')

    v_ads_to_cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold],
    )

    assert v_ads_to_cut == []
    assert n == 0
    assert 'pass2_corroborated' not in hold


def test_pass2_corroborates_estimated_tail():
    """Pass 2 re-detecting the held remainder is corroboration: stamp and clip to it."""
    proc = [_plain_proc(3575.0, 3678.0)]
    orig = [_orig(3575.0, 3678.0, 'estimated')]
    hold = _held_marker(3573.2, 3680.7, hold_reason='estimated_pattern_bounds')

    v_ads_to_cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold],
    )

    assert v_ads_to_cut == []
    assert n == 1
    assert hold['pass2_corroborated'] is True
    assert hold['pass2_corroborated_span'] == {'start': 3575.0, 'end': 3678.0}


def test_pass2_low_confidence_does_not_corroborate_estimated_tail():
    """Pass-2 confidence below min_cut_confidence: no corroboration, hold stays open."""
    proc = [_plain_proc(3575.0, 3678.0, confidence=0.5)]
    orig = [_orig(3575.0, 3678.0, 'estimated')]
    hold = _held_marker(3573.2, 3680.7, hold_reason='estimated_pattern_bounds')

    _cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold],
    )

    assert n == 0
    assert 'pass2_corroborated' not in hold


def test_pass2_ad_inside_estimated_hold_approves_measured_part():
    """A confident pass-2 ad inside an estimated hold approves only its own span."""
    proc = [_plain_proc(2485.2, 2545.1, confidence=0.98)]
    orig = [_orig(2485.2, 2545.1, 'estimated')]
    hold = _held_marker(2457.8, 2545.3, hold_reason='estimated_pattern_bounds')

    v_ads_to_cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold],
    )

    assert v_ads_to_cut == []
    assert n == 1
    assert hold['pass2_corroborated'] is True
    assert hold['pass2_corroborated_span'] == {'start': 2485.2, 'end': 2545.1}


def test_low_confidence_pass2_ad_inside_estimated_hold_does_not_approve():
    proc = [_plain_proc(2485.2, 2545.1, confidence=0.5)]
    orig = [_orig(2485.2, 2545.1, 'estimated')]
    hold = _held_marker(2457.8, 2545.3, hold_reason='estimated_pattern_bounds')

    _cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold],
    )

    assert n == 0
    assert 'pass2_corroborated' not in hold


def test_pass2_ad_reaching_past_estimated_hold_does_not_approve():
    """20 s outside the hold leaves the ad under 90% inside it."""
    proc = [_plain_proc(2485.2, 2565.3, confidence=0.98)]
    orig = [_orig(2485.2, 2565.3, 'estimated')]
    hold = _held_marker(2457.8, 2545.3, hold_reason='estimated_pattern_bounds')
    overlaps = []

    cut, ui, held, n, candidates = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold], hold_overlaps=overlaps,
    )

    assert (cut, ui, held, n) == ([], [], [], 0)
    assert 'pass2_corroborated' not in hold
    # The part inside the hold goes to review; the part past it to the hold split.
    [(candidate, candidate_hold)] = candidates
    assert (candidate['start'], candidate['end']) == (2485.2, 2545.3)
    assert candidate_hold is hold
    assert [(p['start'], p['end'], o['marker']) for p, o in overlaps] == [
        (2485.2, 2565.3, 'estimated')]


def test_partial_coverage_still_blocks_differential_hold_approval():
    """The coverage exemption is for estimated holds only."""
    proc = [_plain_proc(2485.2, 2545.1, confidence=0.98)]
    orig = [_orig(2485.2, 2545.1, 'diff')]
    hold = _held_marker(2457.8, 2545.3, hold_reason='differential_uncorroborated')
    overlaps = []

    cut, ui, held, n, candidates = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold], hold_overlaps=overlaps,
    )

    assert (cut, ui, held, n) == ([], [], [], 0)
    assert 'pass2_corroborated' not in hold
    # Not approved on coverage: the supported span goes to review instead.
    [(candidate, candidate_hold)] = candidates
    assert (candidate['start'], candidate['end']) == (2485.2, 2545.3)
    assert candidate_hold is hold
    assert overlaps == []


def test_boundary_conflict_hold_is_stamped_by_a_corroborating_pass2_ad():
    """A reviewer trim that lost to a measured member is settled by pass 2
    re-finding the span on its own."""
    proc = [_plain_proc(990.0, 1150.0)]
    orig = [_orig(990.0, 1150.0, 'bconflict')]
    hold = _held_marker(990.0, 1150.0, hold_reason='reviewer_boundary_conflict')

    v_ads_to_cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold],
    )

    assert v_ads_to_cut == []
    assert n == 1
    assert hold['pass2_corroborated'] is True


def test_boundary_conflict_hold_is_not_stamped_by_the_rejected_trim():
    """The stored proposal is the trim that crossed a measured member, so a
    pass-2 ad agreeing with it must not release the hold: approving it would
    ship the member the hold protects."""
    proc = [_plain_proc(990.0, 1058.0)]
    orig = [_orig(990.0, 1058.0, 'bconflict')]
    hold = _held_marker(990.0, 1150.0, hold_reason='reviewer_boundary_conflict')
    hold['reviewer_proposed_start'] = 990.0
    hold['reviewer_proposed_end'] = 1060.0

    v_ads_to_cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold],
    )

    assert v_ads_to_cut == []
    assert n == 0
    assert 'pass2_corroborated' not in hold


def test_ad_overlapping_two_pending_markers_does_not_stamp():
    proc = [_plain_proc(1000.0, 1160.0)]
    orig = [_orig(1000.0, 1160.0, 'twohold')]
    hold = _diff_hold(1000.0, 1150.0)
    other = _held_marker(1140.0, 1200.0, hold_reason='no_cue_evidence')

    _cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold, other],
    )

    assert n == 0
    assert 'pass2_corroborated' not in hold


def test_two_corroborating_ads_stamp_once():
    proc = [_plain_proc(100.0, 240.0), _plain_proc(100.0, 245.0)]
    orig = [_orig(1000.0, 1140.0, 'a'), _orig(1000.0, 1145.0, 'b')]
    hold = _diff_hold(1000.0, 1150.0)

    _cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold],
    )

    assert n == 1
    assert hold['pass2_corroborated'] is True


def test_held_pass2_ad_still_diverts_never_stamps():
    proc = [_held_proc(990.0, 1150.0, hold_reason='no_cue_evidence')]
    orig = [_orig(990.0, 1150.0, 'heldover')]
    hold = _diff_hold(990.0, 1150.0)

    v_ads_to_cut, _ui, v_ads_held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold],
    )

    assert v_ads_to_cut == []
    assert len(v_ads_held) == 1
    assert n == 0
    assert 'pass2_corroborated' not in hold


def test_auto_approve_files_correction(monkeypatch):
    """The helper writes the same confirm correction the approve button
    writes. The recut that applies it is the caller's job."""
    db = MagicMock()
    db.get_false_positive_corrections.return_value = []
    db.get_confirmed_corrections.return_value = []
    db.get_original_segments.return_value = [{'start': 0.0, 'end': 30.0}]
    monkeypatch.setattr(processing, 'db', db)
    monkeypatch.setattr(processing, 'storage', MagicMock())

    hold = _diff_hold(4875.8, 5025.8)
    hold['pass2_corroborated'] = True
    other_pending = _held_marker(100.0, 160.0)  # not corroborated
    cut_marker = {'start': 0.0, 'end': 29.0, 'was_cut': True}

    n = verify._file_corroborated_hold_approvals(
        's', 'ep1', [cut_marker, other_pending, hold],
        corrections=_user_corrections('s', 'ep1'))

    assert n == 1
    kwargs = db.create_pattern_correction.call_args.kwargs
    assert kwargs['correction_type'] == 'confirm'
    assert kwargs['original_bounds'] == {'start': 4875.8, 'end': 5025.8}
    assert kwargs['corrected_bounds'] is None


def test_auto_approve_noop_without_stamped_holds(monkeypatch):
    db = MagicMock()
    monkeypatch.setattr(processing, 'db', db)

    n = verify._file_corroborated_hold_approvals(
        's', 'ep1', [_diff_hold(1.0, 50.0), _held_marker(100.0, 160.0)],
        corrections=_user_corrections('s', 'ep1'))

    assert n == 0
    db.create_pattern_correction.assert_not_called()


def test_auto_approve_swallows_filing_failure(monkeypatch):
    """A database failure while filing must not raise: the hold simply stays
    pending for a manual approval and the run finalizes normally."""
    db = MagicMock()
    db.get_false_positive_corrections.return_value = []
    db.get_confirmed_corrections.return_value = []
    db.get_original_segments.return_value = [{'start': 0.0, 'end': 30.0}]
    db.create_pattern_correction.side_effect = RuntimeError('boom')
    monkeypatch.setattr(processing, 'db', db)
    monkeypatch.setattr(processing, 'storage', MagicMock())

    hold = _diff_hold(4875.8, 5025.8)
    hold['pass2_corroborated'] = True

    n = verify._file_corroborated_hold_approvals('s', 'ep1', [hold], corrections=_user_corrections('s', 'ep1'))

    assert n == 0
    assert hold['held_for_review'] is True
    assert hold['was_cut'] is False


def test_auto_approve_dedupes_existing_confirm(monkeypatch):
    """An equivalent confirm already on file must not get a second row, but
    it still counts as approved so the caller recuts to apply it."""
    db = MagicMock()
    db.get_false_positive_corrections.return_value = []
    db.get_confirmed_corrections.return_value = [
        {'start': 4875.8, 'end': 5025.8}]
    db.get_original_segments.return_value = [{'start': 0.0, 'end': 30.0}]
    monkeypatch.setattr(processing, 'db', db)
    monkeypatch.setattr(processing, 'storage', MagicMock())

    hold = _diff_hold(4875.8, 5025.8)
    hold['pass2_corroborated'] = True

    n = verify._file_corroborated_hold_approvals(
        's', 'ep1', [hold],
        corrections=_user_corrections('s', 'ep1'))

    assert n == 1
    db.create_pattern_correction.assert_not_called()


def test_auto_approve_files_confirm_despite_grazing_stale_confirm(monkeypatch):
    """A stale confirm that merely grazes the hold covers too little to force-accept it at recut time.

    Typical after a reprocess fetched a copy with a shifted DAI timeline. Treating the graze as an equivalent
    confirm skips filing, so the recut re-holds the marker and the approval does nothing. Only a confirm
    covering at least half the hold counts as on file."""
    db = MagicMock()
    db.get_false_positive_corrections.return_value = []
    # Covers 32.6s of the 107.4s hold (30%): below the validator's
    # force-accept coverage, so it cannot approve the hold at recut time.
    db.get_confirmed_corrections.return_value = [
        {'start': 1723.1, 'end': 1783.1}]
    db.get_original_segments.return_value = [{'start': 0.0, 'end': 30.0}]
    monkeypatch.setattr(processing, 'db', db)
    monkeypatch.setattr(processing, 'storage', MagicMock())

    hold = _diff_hold(1648.3, 1755.7)
    hold['pass2_corroborated'] = True

    n = verify._file_corroborated_hold_approvals(
        's', 'ep1', [hold],
        corrections=_user_corrections('s', 'ep1'))

    assert n == 1
    kwargs = db.create_pattern_correction.call_args.kwargs
    assert kwargs['correction_type'] == 'confirm'
    assert kwargs['original_bounds'] == {'start': 1648.3, 'end': 1755.7}


def test_auto_approve_dedupes_confirm_covering_most_of_hold(monkeypatch):
    """A confirm covering well over half the hold would force-accept it at
    recut time, so it counts as already on file (no second row)."""
    db = MagicMock()
    db.get_false_positive_corrections.return_value = []
    # Covers 80s of the 107.4s hold (74%).
    db.get_confirmed_corrections.return_value = [
        {'start': 1660.0, 'end': 1740.0}]
    db.get_original_segments.return_value = [{'start': 0.0, 'end': 30.0}]
    monkeypatch.setattr(processing, 'db', db)
    monkeypatch.setattr(processing, 'storage', MagicMock())

    hold = _diff_hold(1648.3, 1755.7)
    hold['pass2_corroborated'] = True

    n = verify._file_corroborated_hold_approvals(
        's', 'ep1', [hold],
        corrections=_user_corrections('s', 'ep1'))

    assert n == 1
    db.create_pattern_correction.assert_not_called()


# ---------- Pass-2 auto-approve across all releasable hold reasons ----------


def _hold(start, end, reason):
    return {'start': start, 'end': end, 'held_for_review': True,
            'hold_reason': reason}


def test_reviewer_contradiction_hold_is_corroborated():
    hold = _hold(837.2, 1068.5, 'reviewer_contradiction')
    ad = {'start': 836.1, 'end': 1067.0}
    assert main_app.verification_reconciliation._corroborates_hold([hold], ad, 0.9, 0.8)


def test_no_splice_hold_is_corroborated():
    hold = _hold(999.1, 1066.9, 'no_splice_evidence')
    ad = {'start': 995.0, 'end': 1067.0}
    assert main_app.verification_reconciliation._corroborates_hold([hold], ad, 0.9, 0.8)


def test_no_cue_hold_is_never_corroborated():
    # Cue-gated feeds hold every pass-2 proposal by design; auto-approving
    # them would neutralize cue gating.
    hold = _hold(100.0, 160.0, 'no_cue_evidence')
    ad = {'start': 100.0, 'end': 160.0}
    assert not main_app.verification_reconciliation._corroborates_hold([hold], ad, 0.99, 0.8)


def test_padded_hold_tail_still_corroborates_and_records_span():
    """A 239.9s hold with a 24.3s alignment-padding tail scored 0.899 coverage and missed the old 0.9 bar.

    Under the 0.75 bar it stamps, and the corroborated sub-span (what pass 2 attested, clamped into the
    hold) is recorded for the trimmed auto-approve confirm."""
    proc = [_plain_proc(100.0, 317.9)]
    orig = [_orig(835.1, 1053.0, 'acme')]
    hold = _diff_hold(837.4, 1077.3)

    _cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold],
    )

    assert n == 1
    assert hold['pass2_corroborated'] is True
    assert hold['pass2_corroborated_span'] == {'start': 837.4, 'end': 1053.0}


# ---------- Differential hold stamps the whole measured block ----------


def _measured_diff_hold(start, end):
    hold = _diff_hold(start, end)
    hold['dai_core_spans'] = [{'start': start, 'end': end}]
    return hold


def test_differential_hold_corroborated_by_offset_ad_stamps_whole_block(monkeypatch):
    """A pass-2 ad that starts inside a measured block must not leave the block's head held."""
    proc = [_plain_proc(0.0, 51.5)]
    orig = [_orig(9.9, 61.4, 'acme')]
    hold = _measured_diff_hold(0.0, 60.21)

    _cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold])

    assert n == 1
    assert hold['pass2_corroborated_span'] == {'start': 0.0, 'end': 60.21}
    db = _approval_db(monkeypatch)
    filed = verify._file_corroborated_hold_approvals(
        's', 'ep1', [hold], corrections=_user_corrections('s', 'ep1'))
    assert filed == 1
    assert db.create_pattern_correction.call_args.kwargs['corrected_bounds'] is None


def test_non_differential_hold_keeps_intersection_with_pass2_ad():
    proc = [_plain_proc(0.0, 51.5)]
    orig = [_orig(9.9, 61.4, 'acme')]
    hold = _held_marker(0.0, 60.21, 'no_splice_evidence')
    hold['dai_core_spans'] = [{'start': 0.0, 'end': 60.21}]

    _cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold])

    assert n == 1
    assert hold['pass2_corroborated_span'] == {'start': 9.9, 'end': 60.21}


def test_differential_hold_below_coverage_thresholds_is_not_corroborated():
    proc = [_plain_proc(0.0, 20.0)]
    orig = [_orig(9.9, 30.0, 'acme')]
    hold = _measured_diff_hold(0.0, 60.21)

    _cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold])

    assert n == 0
    assert 'pass2_corroborated_span' not in hold


def test_differential_stamp_leaves_an_untouched_block_and_its_gap_held():
    hold = _diff_hold(0.0, 100.0)
    hold['dai_core_spans'] = [{'start': 0.0, 'end': 10.0}, {'start': 40.0, 'end': 100.0}]

    span = vr._stamped_span(hold, {'start': 45.0, 'end': 101.0})

    assert span == {'start': 40.0, 'end': 100.0}


# ---------- Reviewer-proposed sub-span agreement ----------


def _contradiction_hold(start, end, p_start, p_end):
    return {'start': start, 'end': end, 'held_for_review': True,
            'was_cut': False, 'hold_reason': 'reviewer_contradiction',
            'reviewer_proposed_start': p_start, 'reviewer_proposed_end': p_end}


def test_proposed_span_agreement_corroborates_despite_low_coverage():
    # example-podcast a1b2c3d4e5f6 Acme: hold 3872.9-3933.3, reviewer
    # proposed 3895.8-3929.9, pass 2 found the same span. Coverage of the
    # padded hold is 56 percent, but the two sub-spans agree exactly.
    proc = [_plain_proc(100.0, 134.1)]
    orig = [_orig(3895.8, 3929.9, 'acme')]
    hold = _contradiction_hold(3872.9, 3933.3, 3895.8, 3929.9)
    _cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold])
    assert n == 1
    assert hold['pass2_corroborated'] is True
    assert hold['pass2_corroborated_span'] == {'start': 3895.8, 'end': 3929.9}


def test_proposed_span_disagreement_does_not_corroborate():
    # Pass 2 found a different sub-span than the reviewer proposed: IoU low,
    # coverage low, stays held.
    proc = [_plain_proc(100.0, 120.0)]
    orig = [_orig(3873.0, 3893.0, 'other')]
    hold = _contradiction_hold(3872.9, 3933.3, 3895.8, 3929.9)
    _cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold])
    assert n == 0
    assert 'pass2_corroborated' not in hold


def test_auto_approve_files_trimmed_confirm(monkeypatch):
    """The auto-approve confirm carries corrected_bounds when the attested
    span is meaningfully narrower than the hold, mirroring a human trimmed
    approval, so the recut cuts only what pass 2 attested."""
    hold = _diff_hold(837.4, 1077.3)
    hold['pass2_corroborated'] = True
    hold['pass2_corroborated_span'] = {'start': 837.4, 'end': 1053.0}
    db = _approval_db(monkeypatch)

    approved = verify._file_corroborated_hold_approvals(
        'slug', 'ep', [hold],
        corrections=_user_corrections('slug', 'ep'))

    assert approved == 1
    kwargs = db.create_pattern_correction.call_args.kwargs
    assert kwargs['original_bounds'] == {'start': 837.4, 'end': 1077.3}
    assert kwargs['corrected_bounds'] == {'start': 837.4, 'end': 1053.0}


def test_auto_approve_full_coverage_files_untrimmed_confirm(monkeypatch):
    """When the attested span matches the hold (within slack), the confirm
    stays untrimmed, same as before."""
    hold = _diff_hold(4875.8, 5025.8)
    hold['pass2_corroborated'] = True
    hold['pass2_corroborated_span'] = {'start': 4875.9, 'end': 5025.8}
    db = _approval_db(monkeypatch)

    approved = verify._file_corroborated_hold_approvals(
        'slug', 'ep', [hold],
        corrections=_user_corrections('slug', 'ep'))

    assert approved == 1
    assert db.create_pattern_correction.call_args.kwargs['corrected_bounds'] is None


def test_auto_approve_files_one_confirm_for_duplicate_holds(monkeypatch):
    """Duplicate holds attested by one pass-2 span file a single confirm."""
    holds = []
    for _ in range(2):
        hold = _diff_hold(100.0, 200.0)
        hold['pass2_corroborated'] = True
        hold['pass2_corroborated_span'] = {'start': 120.0, 'end': 200.0}
        holds.append(hold)
    db = _approval_db(monkeypatch)

    assert verify._file_corroborated_hold_approvals(
        'slug', 'ep', holds,
        corrections=_user_corrections('slug', 'ep')) == 2
    assert db.create_pattern_correction.call_count == 1


def test_auto_approve_files_one_confirm_for_repeated_hold_object(monkeypatch):
    """The same hold dict listed twice files once."""
    hold = _diff_hold(100.0, 200.0)
    hold['pass2_corroborated'] = True
    db = _approval_db(monkeypatch)

    verify._file_corroborated_hold_approvals('slug', 'ep', [hold, hold], corrections=_user_corrections('slug', 'ep'))
    assert db.create_pattern_correction.call_count == 1


@pytest.mark.parametrize('order', [(0, 1), (1, 0)])
def test_auto_approve_files_reason_matched_confirm_per_hold_reason(monkeypatch, order):
    """Overlapping holds with different reasons each file their own confirm."""
    diff = _diff_hold(100.0, 200.0)
    rev = _diff_hold(105.0, 200.0)
    rev['hold_reason'] = 'reviewer_contradiction'
    pair = [diff, rev]
    for hold in pair:
        hold['pass2_corroborated'] = True
    db = _approval_db(monkeypatch)

    assert verify._file_corroborated_hold_approvals(
        'slug', 'ep', [pair[i] for i in order],
        corrections=_user_corrections('slug', 'ep')) == 2
    reasons = sorted(c.kwargs['source_hold_reason']
                     for c in db.create_pattern_correction.call_args_list)
    assert reasons == ['differential_uncorroborated', 'reviewer_contradiction']


def test_auto_approve_files_for_reviewer_hold_despite_other_reason_auto_confirm(monkeypatch):
    """An auto confirm on file for another reason does not cover a reviewer hold."""
    rev = _diff_hold(100.0, 200.0)
    rev['hold_reason'] = 'reviewer_contradiction'
    rev['pass2_corroborated'] = True
    db = _approval_db(monkeypatch)
    on_file = [{'start': 100.0, 'end': 200.0, 'auto_filed': True,
                'hold_reason': 'differential_uncorroborated'}]
    monkeypatch.setattr(detect, '_load_user_corrections',
                        lambda s, e, d: ([], on_file))

    verify._file_corroborated_hold_approvals('slug', 'ep', [rev], corrections=_user_corrections('slug', 'ep'))
    assert db.create_pattern_correction.call_count == 1

    on_file[0]['hold_reason'] = 'reviewer_contradiction'
    db.create_pattern_correction.reset_mock()
    verify._file_corroborated_hold_approvals('slug', 'ep', [rev], corrections=_user_corrections('slug', 'ep'))
    db.create_pattern_correction.assert_not_called()


def test_auto_approve_files_both_for_disjoint_holds(monkeypatch):
    """Disjoint corroborated holds each get their own confirm."""
    holds = []
    for start, end in ((100.0, 200.0), (500.0, 600.0)):
        hold = _diff_hold(start, end)
        hold['pass2_corroborated'] = True
        holds.append(hold)
    db = _approval_db(monkeypatch)

    assert verify._file_corroborated_hold_approvals(
        'slug', 'ep', holds,
        corrections=_user_corrections('slug', 'ep')) == 2
    assert db.create_pattern_correction.call_count == 2


def test_proposed_span_outside_hold_does_not_corroborate():
    # Reviewer relocated the ad entirely past the hold and pass 2 found the
    # relocated span while only touching the hold edge. Corroborating would
    # invert the stamped span and file a degenerate confirm.
    proc = [_plain_proc(100.0, 130.0)]
    orig = [_orig(160.0, 190.0, 'outside')]
    hold = _contradiction_hold(100.0, 160.0, 161.0, 190.0)
    _cut, _ui, _held, n, _rel = _gate_verification_ads_by_confidence(
        proc, orig, min_cut_confidence=0.8, pass1_held_markers=[hold])
    assert n == 0
    assert 'pass2_corroborated' not in hold


# ---------- One reprocess, one completion (folded approval recut) ----------

def test_approved_holds_are_cut_by_the_run_not_a_second_completion(monkeypatch):
    """The helper files approvals and never recuts, so the caller decides who
    finalizes. Two finalizes for one reprocess wrote two history rows."""
    recut = MagicMock()
    monkeypatch.setattr(recut_stage, '_recut_episode', recut)
    hold = _diff_hold(100.0, 200.0)
    hold['pass2_corroborated'] = True
    _approval_db(monkeypatch)

    assert verify._file_corroborated_hold_approvals(
        'slug', 'ep', [hold],
        corrections=_user_corrections('slug', 'ep')) == 1
    recut.assert_not_called()


def test_recut_splits_verification_out_of_its_total():
    """A recut cuts pass-1 and pass-2 spans together, and persistence adds the
    two counts back together, so the verification share comes out of the
    total. Adding it on top double-counted the pass-2 ads."""
    assert recut._split_recut_counts(8, 2) == (6, 2)
    # Total is what the row reports as ads_removed.
    first, verification = recut._split_recut_counts(8, 2)
    assert first + verification == 8


def test_recut_split_survives_a_verification_count_over_the_total():
    """Pass-2 spans the recut did not end up cutting must not drive the first
    pass count negative."""
    assert recut._split_recut_counts(3, 5) == (0, 3)
    assert recut._split_recut_counts(4, 0) == (4, 0)
    assert recut._split_recut_counts(4, None) == (4, 0)


# ---------- Per-feed ad-length override reaches the validator ----------


class _CapturedBuild(Exception):
    """Stops the caller once _build_validator's kwargs have been captured."""


def _capture_build(seen):
    def capture(*args, **kwargs):
        seen.update(kwargs)
        raise _CapturedBuild()
    return capture


def _feed_db():
    db = MagicMock()
    db.get_false_positive_corrections.return_value = []
    db.get_confirmed_corrections.return_value = []
    db.get_podcast_by_slug.return_value = {'id': 7}
    db.get_podcast_row.return_value = {'id': 7}
    return db


def test_pass1_validator_receives_podcast_id(monkeypatch):
    """The per-feed ad-length override only applies when the validator is built
    with the feed's id; a None podcast_id silently reads the global."""
    seen = {}
    monkeypatch.setattr(processing, 'db', _feed_db())
    monkeypatch.setattr(detect, '_build_validator', _capture_build(seen))
    monkeypatch.setattr(detect, '_refine_boundaries',
                        lambda ads, *a, **k: ads)
    monkeypatch.setattr(detect, '_apply_heuristic_rolls',
                        lambda *a, **k: None)

    ads = [{'start': 10.0, 'end': 40.0, 'confidence': 0.9, 'reason': 'x'}]
    with pytest.raises(_CapturedBuild):
        detect._refine_and_validate(
            'show', 'ep1', ads, _segments(), None, None, 600.0, 0.8, 'Show',
            podcast_id=7,
            corrections=([], []))

    assert seen.get('podcast_id') == 7


def test_pass2_validator_receives_podcast_id(monkeypatch):
    seen = {}
    monkeypatch.setattr(detect, '_build_validator', _capture_build(seen))

    with pytest.raises(_CapturedBuild):
        _validate_verification_ads(
            'show', 'ep1', [{'start': 10.0, 'end': 40.0, 'confidence': 0.9}],
            [{'start': 10.0, 'end': 40.0}], _segments(),
            ads_to_remove=[], episode_description=None,
            min_cut_confidence=0.8, db=_feed_db(), podcast_id=7)

    assert seen.get('podcast_id') == 7


def test_recut_validator_receives_podcast_id(monkeypatch):
    seen = {}
    db = _feed_db()
    db.get_episode.return_value = {
        'ad_markers_json': '[{"start": 10.0, "end": 40.0, "confidence": 0.9}]'}
    db.get_episode_audio_analysis.return_value = None
    db.get_episode_dai_differential.return_value = None
    monkeypatch.setattr(processing, 'db', db)
    monkeypatch.setattr(detect, '_build_validator', _capture_build(seen))

    with pytest.raises(_CapturedBuild):
        recut._build_recut_ad_list(
            'show', 'ep1', _segments(), 600.0, None, 0.8, podcast_id=7,
            corrections=_user_corrections('show', 'ep1'))

    assert seen.get('podcast_id') == 7


# ---------- Guards on the filing helper and the fold that applies it ----------


def test_drop_uncovered_handles_twinless_cut():
    """_drop_uncovered_pass2_ads must tolerate a cut dict with no id-twin in
    the processed/original map."""
    covered = {'start': 100.0, 'end': 150.0}
    filtered = {'start': 300.0, 'end': 305.0}
    v_ads_to_cut = [covered, filtered]

    _drop_uncovered_pass2_ads(
        's', 'e', v_ads_to_cut, [], [{'start': 100.0, 'end': 150.0}],
        [], [], total_duration=600.0,
    )

    assert v_ads_to_cut == [covered]
    assert filtered['was_cut'] is False


def test_drop_uncovered_maps_twinless_cuts_with_one_timestamp_map(monkeypatch):
    builds = []
    real = vr._build_timestamp_map
    monkeypatch.setattr(vr, '_build_timestamp_map', lambda cuts: builds.append(cuts) or real(cuts))
    filtered = [{'start': 300.0, 'end': 305.0}, {'start': 400.0, 'end': 405.0}]
    ledger = vr.Pass2Ledger()

    _drop_uncovered_pass2_ads(
        's', 'e', list(filtered), [], [], [], [], total_duration=600.0,
        pass1_cuts=[{'start': 50.0, 'end': 80.0}], ledger=ledger)

    assert len(builds) == 1
    beep = verify.get_replacement_duration()
    assert [(e[1], e[2]) for e in ledger._entries.values()] == [
        (300.0 + 30.0 - beep, 305.0 + 30.0 - beep), (400.0 + 30.0 - beep, 405.0 + 30.0 - beep)]


def test_drop_uncovered_removes_split_cut_ui_twin():
    covered = {'start': 100.0, 'end': 130.0}
    filtered = {'start': 150.0, 'end': 155.0}
    covered_ui = {'start': 1100.0, 'end': 1130.0}
    filtered_ui = {'start': 1150.0, 'end': 1155.0}
    v_ads_to_cut = [covered, filtered]
    v_ads_for_ui = [covered_ui, filtered_ui]

    _drop_uncovered_pass2_ads(
        's', 'e', v_ads_to_cut, v_ads_for_ui,
        [{'start': 100.0, 'end': 130.0}], [], [],
        total_duration=600.0,
    )

    assert v_ads_to_cut == [covered]
    assert v_ads_for_ui == [covered_ui]
    assert filtered['was_cut'] is False
    assert filtered_ui['was_cut'] is False


def test_filing_respects_human_reject(monkeypatch):
    """A span the user explicitly rejected must never be auto-filed."""
    db = MagicMock()
    db.get_false_positive_corrections.return_value = [
        {'start': 4880.0, 'end': 5020.0}]
    db.get_confirmed_corrections.return_value = []
    db.get_original_segments.return_value = [{'start': 0.0, 'end': 30.0}]
    monkeypatch.setattr(processing, 'db', db)
    monkeypatch.setattr(processing, 'storage', MagicMock())

    hold = _diff_hold(4875.8, 5025.8)
    hold['pass2_corroborated'] = True

    n = verify._file_corroborated_hold_approvals('s', 'ep1', [hold], corrections=_user_corrections('s', 'ep1'))

    assert n == 0
    db.create_pattern_correction.assert_not_called()
    assert hold['held_for_review'] is True


def test_filing_skips_without_retained_original(monkeypatch):
    """Missing retained original: nothing filed."""
    db = MagicMock()
    storage = MagicMock()
    storage.get_original_path.return_value.exists.return_value = False
    monkeypatch.setattr(processing, 'db', db)
    monkeypatch.setattr(processing, 'storage', storage)

    hold = _diff_hold(4875.8, 5025.8)
    hold['pass2_corroborated'] = True

    n = verify._file_corroborated_hold_approvals('s', 'ep1', [hold], corrections=_user_corrections('s', 'ep1'))

    assert n == 0
    db.create_pattern_correction.assert_not_called()


def _run_fold_branch(recut_result=True, recut_mutates=False):
    """Drive process_episode far enough to reach the approval-recut fold, returning the patched seams
    so a test can assert on the recut and the finalize after it.
    """
    segments = [{'start': 0.0, 'end': 30.0, 'text': 'spoken content here'}]
    ad = {'start': 5.0, 'end': 25.0, 'confidence': 0.9, 'reason': 'ad',
          'was_cut': True}

    with ExitStack() as stack:
        p = lambda *a, **k: stack.enter_context(patch.object(*a, **k))
        db = p(processing, 'db')
        p(processing, 'status_service')
        storage = p(processing, 'storage')
        audio_processor_mod = p(processing, 'audio_processor')
        p(processing.ad_detector, 'get_model', return_value='test-model')
        p(processing.ad_detector, 'get_verification_model', return_value='test-model')
        p(processing, 'start_episode_token_tracking')
        p(processing, 'get_available_memory_gb', return_value=None)
        p(finalize_stage, 'get_available_memory_gb', return_value=None)
        p(common, 'get_min_cut_confidence', return_value=0.8)
        p(transcribe, '_download_and_transcribe',
          return_value=('/tmp/fold.mp3', segments))
        p(signals, '_run_differential_fetch', return_value=None)
        p(signals, '_run_audio_analysis', return_value=None)
        p(processing, 'load_positional_prior', return_value=None)
        p(detect, '_detect_ads_first_pass', return_value=([ad], 1, {}))
        refine = p(detect, '_refine_and_validate',
                   return_value=([ad], [ad]))
        p(review, '_run_ad_reviewer',
          side_effect=lambda s, e, pid, cut, allads, *a, **k: (cut, allads))
        p(cuts, '_snap_terminal_starts',
          side_effect=lambda s, e, cut, *a, **k: cut)
        p(cuts, '_complete_cut_tails',
          side_effect=lambda s, e, cut, *a, **k: cut)
        ap_cls = p(processing, 'AudioProcessor')
        p(recut_stage, 'AudioProcessor', new=ap_cls)
        p(verify, '_run_verification_pass',
          return_value=(0, [], [], [], '/tmp/fold-cut.mp3', 0, True, 0))
        p(publish, '_generate_assets')
        p(verify, '_file_corroborated_hold_approvals', return_value=1)

        def _recut(*a, **k):
            if recut_mutates:
                k['progress']['mutated'] = True
            return recut_result

        recut = p(recut_stage, '_recut_episode', side_effect=_recut)
        finalize = p(finalize_stage, '_finalize_episode')
        failure = p(failure_stage, '_handle_processing_failure')
        p(processing.shutil, 'move')
        p(processing.os, 'unlink')
        p(processing.os.path, 'exists', return_value=False)

        db.get_episode.return_value = {}
        db.get_podcast_by_slug.return_value = {'id': 1, 'slug': 'fold-feed'}
        db.get_podcast_row.return_value = {'id': 1, 'slug': 'fold-feed'}
        db.get_setting.return_value = 'false'
        db.get_all_settings.return_value = {}
        db.resolve_segment_actions.return_value = {}
        audio_processor_mod.get_audio_duration.return_value = 30.0
        ap = ap_cls.return_value
        ap.process_episode.side_effect = (
            lambda audio_path, segs, cut_barriers=None, hard_barriers=None: ('/tmp/fold-cut.mp3', list(segs)))
        ap.get_audio_duration.return_value = 30.0
        storage.get_episode_path.return_value = '/tmp/fold-final.mp3'

        result = processing.process_episode(
            'fold-feed', 'ep1', 'https://example.com/ep1.mp3',
            cancel_event=threading.Event())

    return {'result': result, 'recut': recut, 'finalize': finalize,
            'failure': failure, 'refine': refine}


def test_fold_recut_runs_without_a_cancel_event():
    """A cancel here reaches the background wrapper's cleanup, which deletes
    the finished files."""
    m = _run_fold_branch()

    assert m['recut'].called
    assert m['recut'].call_args.kwargs.get('cancel_event') is None


def test_a_fold_recut_that_failed_before_touching_anything_still_finalizes():
    """The pass-1 plus pass-2 render is already complete when the approval
    recut runs; a recut that failed early must not throw that away."""
    m = _run_fold_branch(recut_result=False)

    assert m['result'] is True
    m['finalize'].assert_called_once()
    m['failure'].assert_not_called()


def test_a_fold_recut_that_failed_after_rewriting_owns_the_failure():
    """Once the recut has overwritten the markers and the audio, this run's
    render is gone; finalizing it would publish audio its markers contradict."""
    m = _run_fold_branch(recut_result=False, recut_mutates=True)

    assert m['result'] is False
    m['finalize'].assert_not_called()
    m['failure'].assert_called_once()


def test_successful_fold_recut_does_not_finalize_twice():
    m = _run_fold_branch(recut_result=True)

    assert m['result'] is True
    m['finalize'].assert_not_called()


def test_the_pipeline_hands_pass1_the_feeds_id():
    """The forwarding tests above cannot see whether the pipeline supplies it."""
    m = _run_fold_branch()

    assert m['refine'].call_args.kwargs['podcast_id'] == 1


def _reviewer_reject(start, end):
    return {'start': start, 'end': end, 'was_cut': False, 'source': 'reviewer',
            'reviewer_verdict': 'reject'}


def test_auto_approve_skips_hold_overlapping_reviewer_reject(monkeypatch):
    db = _approval_db(monkeypatch)
    hold = dict(_diff_hold(4875.8, 5025.8), pass2_corroborated=True)

    n = verify._file_corroborated_hold_approvals(
        's', 'ep1', [hold, _reviewer_reject(5000.0, 5030.0)],
        corrections=_user_corrections('s', 'ep1'))

    assert n == 0
    db.create_pattern_correction.assert_not_called()


def test_reviewed_release_over_a_reviewer_reject_is_not_filed(monkeypatch):
    db = _approval_db(monkeypatch)
    release = {'start': 1040.0, 'end': 1060.0}
    hold = {'start': 1000.0, 'end': 1100.0, 'held_for_review': True, 'was_cut': False,
            'hold_reason': 'reviewer_inconclusive_bounds', 'pass2_corroborated': True,
            'pass2_reviewed_release': dict(release), 'pass2_corroborated_span': dict(release)}

    n = verify._file_corroborated_hold_approvals(
        's', 'ep1', [hold, _reviewer_reject(1050.0, 1058.0)],
        corrections=_user_corrections('s', 'ep1'))

    assert n == 0
    db.create_pattern_correction.assert_not_called()


def test_auto_approve_trimmed_span_clear_of_reviewer_reject_files(monkeypatch):
    db = _approval_db(monkeypatch)
    hold = _diff_hold(4875.8, 5025.8)
    hold['pass2_corroborated'] = True
    hold['pass2_corroborated_span'] = {'start': 4875.8, 'end': 4990.0}

    n = verify._file_corroborated_hold_approvals(
        's', 'ep1', [hold, _reviewer_reject(5000.0, 5030.0)],
        corrections=_user_corrections('s', 'ep1'))

    assert n == 1
    assert db.create_pattern_correction.call_args.kwargs['corrected_bounds'] == {
        'start': 4875.8, 'end': 4990.0}


def test_auto_approve_span_touching_a_reviewer_reject_files(monkeypatch):
    db = _approval_db(monkeypatch)
    hold = _diff_hold(4875.8, 5025.8)
    hold['pass2_corroborated'] = True
    hold['pass2_corroborated_span'] = {'start': 4875.8, 'end': 5000.0}

    n = verify._file_corroborated_hold_approvals(
        's', 'ep1', [hold, _reviewer_reject(5000.0, 5030.0)],
        corrections=_user_corrections('s', 'ep1'))

    assert n == 1
    db.create_pattern_correction.assert_called_once()
    assert db.create_pattern_correction.call_args.kwargs['corrected_bounds'] == {
        'start': 4875.8, 'end': 5000.0}


def test_pass2_validation_uses_the_run_fp_snapshot_not_the_db():
    db = _db()
    db.get_false_positive_corrections.side_effect = AssertionError('read FPs from the DB')
    processed = [{'start': 100.0, 'end': 160.0, 'confidence': 0.9}]
    original = [{'start': 100.0, 'end': 160.0}]

    kept_proc, kept_orig = _validate_verification_ads(
        'show', 'ep1', processed, original, _segments(), ads_to_remove=[],
        episode_description=None, min_cut_confidence=0.8, db=db, processed_duration=600.0,
        false_positive_corrections=[{'start': 100.0, 'end': 160.0}])

    assert kept_proc == [] and kept_orig == []


def test_auto_approve_failure_after_filing_reports_the_filed_count(monkeypatch):
    db = _approval_db(monkeypatch)
    db.create_pattern_correction.side_effect = [None, RuntimeError('db locked')]
    holds = [dict(_diff_hold(100.0, 200.0), pass2_corroborated=True),
             dict(_diff_hold(400.0, 500.0), pass2_corroborated=True)]

    assert verify._file_corroborated_hold_approvals('s', 'ep1', holds, corrections=_user_corrections('s', 'ep1')) == 1
    assert db.create_pattern_correction.call_count == 2


def _show_cue_analysis(start, end):
    from audio_analysis.base import AudioAnalysisResult, AudioSegmentSignal
    result = AudioAnalysisResult()
    result.signals = [AudioSegmentSignal(
        start=start, end=end, signal_type='audio_cue', confidence=0.95,
        details={'source': 'template', 'role': 'non_ad', 'cue_type': 'show_outro'})]
    return result


def _merge_across_cue(analysis):
    # Pass-1 cut 100-200s removed with no replacement: original time is processed time + 100s.
    pass1_cuts = [{'start': 100.0, 'end': 200.0, 'replacement_duration': 0.0}]
    processed = [{'start': 380.0, 'end': 398.0, 'confidence': 0.9},
                 {'start': 402.0, 'end': 430.0, 'confidence': 0.9}]
    original = [{'start': 480.0, 'end': 498.0}, {'start': 502.0, 'end': 530.0}]
    kept_proc, _ = _validate_verification_ads(
        'show', 'ep1', processed, original, _segments(), ads_to_remove=pass1_cuts,
        episode_description=None, min_cut_confidence=0.8, db=_db(), processed_duration=600.0,
        audio_analysis_result=analysis)
    return [(ad['start'], ad['end']) for ad in kept_proc]


def test_pass2_merge_does_not_cross_a_show_cue_mapped_to_processed_time():
    assert _merge_across_cue(None) == [(380.0, 430.0)]
    assert _merge_across_cue(_show_cue_analysis(499.0, 500.5)) == [(380.0, 398.0), (402.0, 430.0)]


def test_pass2_ignores_a_show_cue_in_original_time_that_lands_elsewhere_when_processed():
    # Unmapped, 399-400.5s would sit in the gap; as original time it maps to 299-300.5s, far from it.
    assert _merge_across_cue(_show_cue_analysis(399.0, 400.5)) == [(380.0, 430.0)]


def test_show_cue_only_analysis_neither_corroborates_nor_snaps():
    analysis = verify._show_cues_in_processed_time(_show_cue_analysis(299.0, 300.5), [], 0.0)
    assert analysis and len(analysis['signals']) == 1
    from ad_validator import AdValidator
    settings = {'max_boundary_shift_s': 30.0, 'snap_lead_s': 5.0, 'snap_lag_s': 5.0, 'min_confidence': 0.5}
    validator = AdValidator(episode_duration=600.0, segments=[], cue_snap_settings=settings)
    ad = {'start': 301.0, 'end': 360.0}
    assert validator._audio_corroboration_source(ad) is None
    validator._audio_analysis = analysis
    validator._audio_cue_cache = None
    assert validator._audio_corroboration_source(ad) is None
    assert validator._snap_split_edges(ad, 298.0, 360.0, []) == (298.0, 360.0, {})


def _gate_one(hold, orig_ad):
    """Gate one pass-2 ad that overlaps a pass-1 hold; returns (corroborated count, release candidates)."""
    proc = [{'start': 0.0, 'end': 100.0, 'confidence': 0.95}]
    *_rest, corroborated, candidates = _gate_verification_ads_by_confidence(
        proc, [orig_ad], min_cut_confidence=0.8, pass1_held_markers=[hold])
    return corroborated, candidates


@pytest.mark.parametrize('stage', ['heuristic_preroll', 'heuristic_postroll'])
def test_heuristic_roll_guess_neither_corroborates_nor_releases(stage):
    hold = _hold(0.0, 100.0, 'reviewer_boundary_conflict')
    orig = {'start': 0.0, 'end': 100.0, 'detection_stage': stage}
    assert _gate_one(hold, orig) == (0, [])
    assert not hold.get('pass2_corroborated')


def test_roll_guess_member_alone_is_not_evidence_but_a_second_stage_is():
    members = [{'start': 0.0, 'end': 100.0, 'stage': 'heuristic_preroll'}]
    roll = {'start': 0.0, 'end': 100.0, 'merged_protected_start': 0.0, 'merged_protected_end': 100.0,
            'merged_member_spans': members}
    assert _gate_one(_hold(0.0, 100.0, 'reviewer_boundary_conflict'), roll) == (0, [])
    mixed = dict(roll, merged_member_spans=[*members, {'start': 0.0, 'end': 100.0, 'stage': 'claude'}])
    assert _gate_one(_hold(0.0, 100.0, 'reviewer_boundary_conflict'), mixed)[0] == 1


def test_roll_guess_makes_no_release_candidate_on_a_releasable_hold():
    def candidates(stage):
        hold = dict(_hold(1000.0, 1100.0, 'no_splice_evidence'), sponsor='Acme')
        orig = {'start': 1040.0, 'end': 1060.0, 'detection_stage': stage, 'sponsor': 'Acme'}
        proc = [{'start': 1040.0, 'end': 1060.0, 'confidence': 0.95}]
        return _gate_verification_ads_by_confidence(
            proc, [orig], min_cut_confidence=0.8, pass1_held_markers=[hold])[-1]

    assert candidates('claude')
    assert candidates('heuristic_postroll') == []


def test_other_stage_still_corroborates():
    hold = _hold(0.0, 100.0, 'reviewer_boundary_conflict')
    ad = {'start': 0.0, 'end': 100.0, 'detection_stage': 'claude'}
    assert main_app.verification_reconciliation._corroborates_hold([hold], ad, 0.9, 0.8)


def test_overruled_trim_hold_is_never_corroborated():
    hold = dict(_hold(0.0, 100.0, 'reviewer_boundary_conflict'), reviewer_overruled_trim=True)
    ad = {'start': 0.0, 'end': 100.0, 'detection_stage': 'claude'}
    assert not main_app.verification_reconciliation._corroborates_hold([hold], ad, 0.9, 0.8)


def _pass2_with_fp(fps):
    processed = [{'start': 100.0, 'end': 160.0, 'confidence': 0.95}]
    original = [{'start': 100.0, 'end': 160.0, 'marker': 'A'}]
    return _validate_verification_ads(
        'show', 'ep1', processed, original, _segments(), ads_to_remove=[],
        episode_description=None, min_cut_confidence=0.8, db=_db(),
        processed_duration=600.0, false_positive_corrections=fps)[0]


def test_pass2_keeps_released_seconds_of_a_not_ad_in_processed_time():
    fp = {'id': 2, 'start': 100.0, 'end': 190.0}
    assert _pass2_with_fp([fp]) == []
    assert len(_pass2_with_fp([dict(fp, released=[[100.0, 160.0]])])) == 1


def test_pass2_maps_released_seconds_through_pass1_cuts():
    cut = {'start': 20.0, 'end': 30.0, 'replacement_duration': 0.0}
    fp = {'id': 2, 'start': 110.0, 'end': 200.0, 'released': [[110.0, 170.0]]}
    with patch.object(verify, '_build_timestamp_map', wraps=verify._build_timestamp_map), \
            patch.object(detect, '_build_validator', wraps=detect._build_validator) as build:
        _validate_verification_ads(
            'show', 'ep1', [{'start': 100.0, 'end': 160.0, 'confidence': 0.95}],
            [{'start': 110.0, 'end': 170.0}], _segments(), ads_to_remove=[cut],
            episode_description=None, min_cut_confidence=0.8, db=_db(),
            processed_duration=590.0, false_positive_corrections=[fp])
    mapped = build.call_args.kwargs['false_positive_corrections'][0]
    assert mapped['id'] == 2
    assert (mapped['start'], mapped['end']) == (100.0, 190.0)
    assert mapped['released'] == [[100.0, 160.0]]
