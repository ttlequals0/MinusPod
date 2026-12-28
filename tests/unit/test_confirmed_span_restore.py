"""Saved user-confirmed intervals are cut even when no detection survives."""
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('confirmed_span_restore_test_')

from ad_validator import (AdValidator, ValidationResult, restore_uncovered_confirmed_spans,
                          user_trimmed_keep_ranges)
from config import is_pending_review
from main_app import processing
from main_app.pipeline import review
from main_app.pipeline import verify, recut
from tests.unit.marker_test_utils import _ad
from tests.unit.pipeline_test_utils import _run_pipeline
from tests.unit.recut_test_utils import ALL_REMOVE, _recut_render_call, run_action_recut
from tests.unit.reviewer_test_utils import InconclusiveError, _LLMResp, _reviewer

# 600 s keeps the validator's end-of-episode extension away from the fixtures.
DURATION = 600.0
SEGMENTS = [
    {'start': 0.0, 'end': 120.0, 'text': 'Opening discussion.'},
    {'start': 120.0, 'end': 160.0, 'text': 'A message from Acme.'},
    {'start': 160.0, 'end': 200.0, 'text': 'Discussion continues.'},
    {'start': 200.0, 'end': 300.0, 'text': 'More discussion follows.'},
]
CONFIRM = {'start': 120.0, 'end': 160.0, 'correction_type': 'confirm'}


def _candidate(start, end, confidence=0.98):
    return {'start': start, 'end': end, 'confidence': confidence,
            'detection_stage': 'claude', 'sponsor': 'Acme',
            'reason': 'Acme sponsor read', 'category': 'sponsor'}


def _run(monkeypatch, candidates, confirmed=(CONFIRM,), review_body='[]',
         review_error=None, false_positives=None):
    monkeypatch.setattr(review, '_build_reviewer', lambda db, detector: _reviewer())
    monkeypatch.setattr(
        'ad_reviewer.call_llm_for_window',
        lambda **kwargs: ((None, review_error) if review_error
                          else (_LLMResp(review_body), None)))
    with patch.object(processing.ad_detector, 'learn_from_detections',
                      return_value=0) as learning:
        run = _run_pipeline(
            candidates, {'sponsor': 'remove'}, segments=SEGMENTS,
            real_refine_reviewer=True, duration=DURATION,
            confirmed_corrections=[dict(c) for c in confirmed],
            false_positive_corrections=false_positives)
    assert run['result'] is True
    run['learning'] = learning
    cuts = run['local_ap'].process_episode.call_args.args[1]
    return run, sorted((c['start'], c['end']) for c in cuts)


def _saved(run):
    return run['storage'].save_combined_ads.call_args_list[-1].args[2]


def _restored(markers):
    return [m for m in markers if m.get('detection_stage') == 'manual']


def _learnable(run):
    """Markers handed to learning that the detector's own filter accepts."""
    return [ad for call in run['learning'].call_args_list for ad in call.args[0]
            if processing.ad_detector._ad_passes_learning_filters(ad, 0.0)]


def test_no_candidate_restores_confirmed_interval(monkeypatch):
    run, cuts = _run(monkeypatch, [])
    assert cuts == [(120.0, 160.0)]
    restored = _restored(run['local_ap'].process_episode.call_args.args[1])
    assert restored[0]['validation']['user_confirmed'] is True
    assert _learnable(run) == []


def test_confirmed_candidate_force_accepted_past_reviewer(monkeypatch):
    _, cuts = _run(monkeypatch, [_candidate(120.0, 160.0)])
    assert cuts == [(120.0, 160.0)]


def test_trimmed_confirm_restores_only_approved_span(monkeypatch):
    trimmed = dict(CONFIRM, confirmed_span={'start': 125.0, 'end': 155.0})
    _, cuts = _run(monkeypatch, [], confirmed=[trimmed])
    assert cuts == [(125.0, 155.0)]


def test_wide_candidate_rejected_by_reviewer_restores_interval(monkeypatch):
    run, cuts = _run(monkeypatch, [_candidate(110.0, 195.0)])
    assert cuts == [(120.0, 160.0)]
    assert _learnable(run) == []


def test_auto_filed_confirm_inside_a_reviewer_reject_is_not_cut(monkeypatch):
    _, cuts = _run(monkeypatch, [_candidate(110.0, 195.0)],
                   confirmed=[dict(CONFIRM, auto_filed=True)])
    assert cuts == []


def test_reviewer_trim_restores_uncovered_remainder(monkeypatch):
    body = '[{"start": 150.0, "end": 195.0, "is_ad": true, "confidence": 0.95}]'
    run, cuts = _run(monkeypatch, [_candidate(110.0, 195.0)], review_body=body)
    assert cuts == [(120.0, 150.0), (150.0, 195.0)]
    assert [(m['start'], m['end']) for m in _restored(_saved(run))] == [(120.0, 150.0)]


def test_accepted_candidate_adds_no_manual_marker(monkeypatch):
    body = '[{"start": 120.0, "end": 160.0, "is_ad": true, "confidence": 0.95}]'
    run, cuts = _run(monkeypatch, [_candidate(120.0, 160.0)], review_body=body)
    assert cuts == [(120.0, 160.0)]
    assert _restored(_saved(run)) == []


def test_partial_candidate_is_not_widened(monkeypatch):
    # The validator splits the candidate at the confirm start; the reviewer sees only 110-120.
    body = '[{"start": 110.0, "end": 120.0, "is_ad": true, "confidence": 0.95}]'
    run, cuts = _run(monkeypatch, [_candidate(110.0, 140.0)], review_body=body)
    assert cuts == [(110.0, 120.0), (120.0, 140.0), (140.0, 160.0)]
    saved = _saved(run)
    assert [(m['start'], m['end']) for m in _restored(saved)] == [(140.0, 160.0)]
    assert all(m['end'] <= 140.0 for m in saved if m.get('detection_stage') == 'claude')
    assert not any(m['start'] < 120.0 and m['end'] > 140.0 for m in saved)


def test_validator_rejected_wide_candidate_restores_once(monkeypatch):
    run, cuts = _run(monkeypatch, [_candidate(105.0, 195.0, confidence=0.2)])
    assert cuts == [(120.0, 160.0)]
    assert len(_restored(_saved(run))) == 1


def test_false_positive_wins(monkeypatch):
    fp = [{'start': 120.0, 'end': 160.0}]
    _, cuts = _run(monkeypatch, [], false_positives=fp)
    assert cuts == []


def test_partial_false_positive_is_excluded(monkeypatch):
    fp = [{'start': 150.0, 'end': 160.0}]
    _, cuts = _run(monkeypatch, [], false_positives=fp)
    assert cuts == [(120.0, 150.0)]


def test_saved_trim_keep_range_wins(monkeypatch):
    # A newer trimmed confirm keeps 140-160 in the audio.
    trimmed = {'start': 140.0, 'end': 170.0, 'correction_type': 'confirm',
               'confirmed_span': {'start': 160.0, 'end': 170.0}}
    _, cuts = _run(monkeypatch, [], confirmed=[trimmed, CONFIRM])
    assert cuts == [(120.0, 140.0), (160.0, 170.0)]


def test_held_marker_is_carved_around_restored_piece(monkeypatch):
    run, cuts = _run(monkeypatch, [_candidate(110.0, 195.0)],
                     review_error=InconclusiveError())
    assert cuts == [(120.0, 160.0)]
    held = [m for m in _saved(run) if is_pending_review(m)]
    assert sorted((m['start'], m['end']) for m in held) == [(110.0, 120.0), (160.0, 195.0)]


@pytest.mark.parametrize('exclusion, expected', [
    (100.0, [(120.0, 160.0)]), (130.0, [(130.0, 160.0)]), (200.0, [])])
def test_opening_exclusion_clips_confirm(monkeypatch, exclusion, expected):
    monkeypatch.setattr(processing, 'resolve_ad_detection_exclude_start_seconds',
                        lambda db, podcast_id: exclusion)
    monkeypatch.setattr(verify, 'resolve_ad_detection_exclude_start_seconds',
                        lambda db, podcast_id: exclusion)
    monkeypatch.setattr(recut, 'resolve_ad_detection_exclude_start_seconds',
                        lambda db, podcast_id: exclusion)
    _, cuts = _run(monkeypatch, [])
    assert cuts == expected


def test_recut_respects_opening_exclusion(monkeypatch):
    monkeypatch.setattr(processing, 'resolve_ad_detection_exclude_start_seconds',
                        lambda db, podcast_id: 40.0)
    monkeypatch.setattr(verify, 'resolve_ad_detection_exclude_start_seconds',
                        lambda db, podcast_id: 40.0)
    monkeypatch.setattr(recut, 'resolve_ad_detection_exclude_start_seconds',
                        lambda db, podcast_id: 40.0)
    confirm = {'start': 30.0, 'end': 50.0, 'correction_type': 'confirm'}
    cuts, _ = run_action_recut([], [], ALL_REMOVE, confirmed_corrections=[confirm])
    assert [(c['start'], c['end']) for c in cuts] == [(40.0, 50.0)]


def test_recut_restores_confirmed_interval():
    rejected = _ad(10.0, 50.0, 'claude', was_cut=False, category='sponsor',
                   validation={'decision': 'REJECT'})
    confirm = {'start': 30.0, 'end': 50.0, 'correction_type': 'confirm'}
    cuts, saved = run_action_recut([], [rejected], ALL_REMOVE, confirmed_corrections=[confirm])
    assert [(c['start'], c['end']) for c in cuts] == [(30.0, 50.0)]
    assert [(m['start'], m['end']) for m in _restored(saved)] == [(30.0, 50.0)]


def _restore(cuts, markers, confirmed, fps=(), duration=DURATION):
    return restore_uncovered_confirmed_spans(
        cuts, markers, list(confirmed), list(fps),
        user_trimmed_keep_ranges(list(confirmed)), duration)


def test_helper_fills_only_uncovered_pieces():
    cut = _ad(130.0, 140.0, was_cut=True)
    markers = [cut]
    result = _restore([cut], markers, [CONFIRM])
    assert [(a['start'], a['end']) for a in result] == [
        (120.0, 130.0), (130.0, 140.0), (140.0, 160.0)]
    assert cut['start'] == 130.0 and cut['end'] == 140.0
    assert len(markers) == 3
    restored = [a for a in result if a is not cut]
    assert all(a['_skip_pattern_learning'] and a['was_cut'] for a in restored)
    assert all(a['validation']['confirmed_span'] == {'start': a['start'], 'end': a['end']}
               for a in restored)


def test_helper_skips_slivers_and_clamps_to_duration():
    cuts = [_ad(120.5, 159.7, was_cut=True)]
    assert _restore(cuts, list(cuts), [CONFIRM]) == cuts
    result = _restore([], [], [CONFIRM], duration=145.0)
    assert [(a['start'], a['end']) for a in result] == [(120.0, 145.0)]


def test_helper_ignores_adjustments_and_auto_filed_confirms():
    adjust = dict(CONFIRM, correction_type='boundary_adjustment',
                  confirmed_span={'start': 120.0, 'end': 160.0})
    auto = dict(CONFIRM, auto_filed=True)
    assert _restore([], [], [adjust, auto]) == []


def test_helper_promotes_rejected_marker_with_same_bounds():
    rejected = _ad(120.0, 160.0, 'claude', was_cut=False,
                   validation={'decision': 'REJECT'})
    markers = [rejected]
    result = _restore([], markers, [CONFIRM])
    assert result == [rejected] and markers == [rejected]
    assert rejected['was_cut'] is True
    assert rejected['validation']['user_confirmed'] is True
    assert not processing.ad_detector._ad_passes_learning_filters(rejected, 0.0)


def test_helper_promote_resets_moved_edge_provenance():
    held = _ad(119.7, 160.3, was_cut=False, held_for_review=True, hold_reason='estimated',
               validation={'decision': 'REVIEW'}, quote_aligned_end=True, quote_end=160.3,
               word_timed_end=160.3, end_extended_by_content=True)
    result = _restore([], [held], [CONFIRM])
    assert result == [held] and (held['start'], held['end']) == (120.0, 160.0)
    for key in ('quote_aligned_end', 'quote_end', 'word_timed_end',
                'end_extended_by_content', 'held_for_review', 'hold_reason'):
        assert key not in held
    assert 'INFO: Restored over prior REVIEW' in held['validation']['flags']


def test_helper_logs_consumed_held_marker(caplog):
    held = _ad(125.0, 150.0, was_cut=False, held_for_review=True, hold_reason='estimated')
    markers = [held]
    with caplog.at_level('INFO', logger='ad_validator'):
        _restore([], markers, [CONFIRM])
    assert held not in markers
    assert any('consumed held marker 125.0s-150.0s (hold_reason=estimated)' in r.getMessage()
               for r in caplog.records)


def test_helper_keeps_keep_action_markers():
    kept = _ad(130.0, 140.0, was_cut=False, action_applied='keep')
    result = _restore([], [kept], [CONFIRM])
    assert [(a['start'], a['end']) for a in result] == [(120.0, 130.0), (140.0, 160.0)]


def test_helper_clips_piece_at_opening_exclusion():
    result = restore_uncovered_confirmed_spans(
        [], [], [CONFIRM], [], [], DURATION, exclude_start_seconds=130.0)
    assert [(a['start'], a['end']) for a in result] == [(130.0, 160.0)]
    assert result[0]['validation']['confirmed_span'] == {'start': 130.0, 'end': 160.0}
    assert restore_uncovered_confirmed_spans(
        [], [], [CONFIRM], [], [], DURATION, exclude_start_seconds=159.5) == []


def test_helper_promote_clips_stale_dai_core_and_members():
    marker = _ad(119.7, 160.3, 'claude', was_cut=False, validation={'decision': 'REJECT'},
                 dai_core_spans=[{'start': 105.0, 'end': 175.0}],
                 merged_protected_start=105.0, merged_protected_end=175.0,
                 merged_member_spans=[{'start': 105.0, 'end': 175.0, 'stage': 'claude'}])
    _restore([], [marker], [CONFIRM])
    assert (marker['start'], marker['end']) == (120.0, 160.0)
    assert marker['dai_core_spans'] == [{'start': 120.0, 'end': 160.0}]
    assert (marker['merged_protected_start'], marker['merged_protected_end']) == (120.0, 160.0)
    AdValidator(episode_duration=DURATION, segments=[])._clamp_boundaries(
        [marker], ValidationResult(ads=[]))
    assert (marker['start'], marker['end']) == (120.0, 160.0)


def test_helper_false_positive_majority_skips_confirm():
    assert _restore([], [], [CONFIRM], fps=[{'start': 120.0, 'end': 145.0}]) == []


def test_full_run_and_recut_agree_on_reviewer_reject_barriers(monkeypatch, tmp_path):
    # Neither confirm covers half of the whole reject, so it stands; each path lifts it
    # only on the fragments a user confirm covers.
    reject = dict(_candidate(100.0, 200.0), reviewer_verdict='reject', source='reviewer',
                  was_cut=False)
    confirmed = [{'start': 110.0, 'end': 140.0, 'correction_type': 'confirm'},
                 {'start': 140.0, 'end': 175.0, 'correction_type': 'confirm',
                  'confirmed_span': {'start': 140.0, 'end': 145.0}}]
    run, _cuts = _run(monkeypatch, [dict(reject)], confirmed=confirmed)
    full = run['local_ap'].process_episode.call_args.kwargs['hard_barriers']

    recut = _recut_render_call(tmp_path, [dict(reject)], [dict(c) for c in confirmed])

    def spans(barriers):
        return sorted((b['start'], b['end']) for b in barriers)
    assert spans(full) == [(100.0, 110.0), (145.0, 175.0), (175.0, 200.0)]
    assert spans(recut.kwargs['hard_barriers']) == spans(full)


def _confirm_at(audio_duration):
    return dict(CONFIRM, audio_duration=audio_duration)


def test_confirm_from_the_same_audio_still_restores_as_a_cut():
    result = _restore([], [], [_confirm_at(DURATION)])
    assert [(a['start'], a['end']) for a in result] == [(120.0, 160.0)]


def test_confirm_within_the_duration_tolerance_restores_as_a_cut():
    result = _restore([], [], [_confirm_at(DURATION + 0.5)])
    assert [(a['start'], a['end']) for a in result] == [(120.0, 160.0)]


def test_confirm_with_unknown_duration_restores_as_a_cut():
    assert len(_restore([], [], [_confirm_at(None)])) == 1
    assert len(_restore([], [], [_confirm_at(DURATION + 50.0)], duration=0.0)) == 1


def test_confirm_from_different_audio_is_held_not_cut():
    markers = []
    result = _restore([], markers, [_confirm_at(DURATION + 50.0)])
    assert result == []
    assert len(markers) == 1
    held = markers[0]
    assert (held['start'], held['end']) == (120.0, 160.0)
    assert held['held_for_review'] is True and held['was_cut'] is False
    assert held['hold_reason'] == 'confirm_audio_changed'
    assert held['hold_id']
    assert held['reason'] == 'User-confirmed ad from an earlier download; audio has changed'
    assert is_pending_review(held)


def test_changed_audio_hold_is_not_duplicated_and_leaves_an_existing_marker_alone():
    markers = []
    confirmed = [_confirm_at(DURATION + 50.0)]
    _restore([], markers, confirmed)
    _restore([], markers, confirmed)
    assert len(markers) == 1
    existing = _ad(120.0, 160.0, 'claude', was_cut=False, held_for_review=True, hold_reason='estimated')
    markers = [existing]
    assert _restore([], markers, confirmed) == []
    assert markers == [existing] and existing['hold_reason'] == 'estimated' and not existing['was_cut']


def test_changed_audio_confirm_does_not_hold_what_a_surviving_cut_covers():
    cut = _ad(120.0, 160.0, was_cut=True)
    markers = [cut]
    assert _restore([cut], markers, [_confirm_at(DURATION + 50.0)]) == [cut]
    assert markers == [cut]


def test_validator_ignores_stale_duration_confirm():
    stale = _confirm_at(DURATION + 50.0)
    candidate = _candidate(110.0, 170.0, confidence=0.2)
    validator = AdValidator(DURATION, SEGMENTS, confirmed_corrections=[stale], min_cut_confidence=0.8)
    result = validator.validate([candidate])
    assert len(result.ads) == 1
    ad = result.ads[0]
    assert ad['validation']['decision'] != 'ACCEPT'
    assert not ad['validation'].get('user_confirmed')
    assert (ad['start'], ad['end']) == (110.0, 170.0)


def test_recut_keeps_confirm_audio_changed_hold_until_fresh_confirm(tmp_path):
    held = {
        'start': 120.0, 'end': 160.0, 'detection_stage': 'manual', 'confidence': 1.0,
        'reason': 'User-confirmed ad from an earlier download; audio has changed',
        'was_cut': False, 'held_for_review': True, 'hold_reason': 'confirm_audio_changed',
        'validation': {'decision': 'REVIEW', 'adjusted_confidence': 1.0, 'flags': []},
    }
    stale = _confirm_at(DURATION + 50.0)
    stale_call = _recut_render_call(tmp_path, [dict(held)], [stale])
    assert stale_call.args[1] == []

    fresh = _confirm_at(DURATION)
    fresh_call = _recut_render_call(tmp_path, [dict(held)], [stale, fresh])
    assert [(c['start'], c['end']) for c in fresh_call.args[1]] == [(120.0, 160.0)]


def test_chapters_only_decisions_ignores_stale_confirm_on_confirm_audio_changed_hold():
    from api.episodes.runs import _marker_wants_cut
    from utils.markers import fresh_confirms

    held = {
        'start': 120.0, 'end': 160.0, 'was_cut': False, 'held_for_review': True,
        'hold_reason': 'confirm_audio_changed',
        'validation': {'decision': 'REVIEW', 'adjusted_confidence': 1.0, 'flags': []},
    }
    stale = _confirm_at(DURATION + 50.0)
    assert _marker_wants_cut(held, 'remove', [], fresh_confirms([stale], DURATION)) is False
    fresh = _confirm_at(DURATION)
    assert _marker_wants_cut(held, 'remove', [], fresh_confirms([stale, fresh], DURATION)) is True
