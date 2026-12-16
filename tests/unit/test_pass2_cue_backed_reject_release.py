"""Pass 2 may release a reviewer-reject hold with an edge on an ad-break cue template match.

The reject is one model's opinion against a measured cue. A confident pass-2
re-detection of the same span settles it; without the cue, or without pass 2,
the hold still waits for a person.
"""
from tests.app_bootstrap import bootstrap

bootstrap('pass2_cue_backed_reject_release_')

import pytest

from config import (
    HOLD_REASON_REVIEWER_REJECT_CONFLICT, OVERRULED_TRIM_KEY, is_pending_review,
    pass2_may_autoapprove, pass2_may_release)
from main_app.pipeline.verify import _gate_verification_ads_by_confidence
from tests.unit.pass2_test_utils import (
    _ad, _filed_confirms, _recut, _spans)

START, END = 928.89, 971.24


def _snap(cue_type='ad_break_boundary', source='template', edge='start', value=None):
    """A snap record as cue_boundary_snap writes it, landing the edge on value."""
    value = {'start': START, 'end': END}[edge] if value is None else value
    return {edge: {'original': round(value + 4.9, 3), 'shift_seconds': -4.9, 'template_id': 3,
                   'cue_start': 928.94, 'cue_end': 930.9, 'cue_confidence': 0.978,
                   'source': source, 'cue_type': cue_type}}


def _hold(**extra):
    return {'start': START, 'end': END, 'confidence': 0.98, 'reason': 'sponsor spot',
            'sponsor': 'Acme', 'category': 'sponsor', 'detection_stage': 'claude',
            'held_for_review': True, 'was_cut': False,
            'hold_reason': HOLD_REASON_REVIEWER_REJECT_CONFLICT,
            'reviewer_verdict': 'reject', 'source': 'reviewer',
            'cue_snap': _snap(), **extra}


def _gate(hold, start=929.0, end=971.2, confidence=0.99):
    return _gate_verification_ads_by_confidence(
        [_ad(start - 43.56, end - 43.56, confidence)], [_ad(start, end, confidence)],
        min_cut_confidence=0.85, pass1_held_markers=[hold])


@pytest.mark.parametrize('cue_snap', [
    _snap(edge='start'),
    _snap(edge='end'),
    _snap(cue_type='ad_break_start'),
    _snap(cue_type='ad_break_end', edge='end'),
    # A cross-fetch region fused with a cue keeps its string marker beside the edge records.
    {'source': 'differential_cue_fusion', **_snap()},
])
def test_an_edge_on_an_ad_break_cue_makes_a_reject_hold_releasable(cue_snap):
    hold = _hold(cue_snap=cue_snap)

    assert pass2_may_autoapprove(hold)
    assert pass2_may_release(hold)


@pytest.mark.parametrize('extra', [
    {'cue_snap': None},
    {'cue_snap': {}},
    {'cue_snap': _snap(cue_type='show_intro')},
    {'cue_snap': _snap(cue_type='show_outro')},
    {'cue_snap': _snap(cue_type='content_transition')},
    {'cue_snap': _snap(source='spectral')},
    {'cue_snap': _snap(cue_type=None)},
    {'cue_snap': {'start': None}},
    {'cue_snap': {'start': 'unexpected'}},
    {'cue_snap': {'source': 'differential_cue_fusion'}},
    # A later step moved the edge away from the cue it was snapped to.
    {'cue_snap': _snap(value=START - 30.0)},
    {'pass2_hold_remainder': True},
    {OVERRULED_TRIM_KEY: True},
    {'hold_reason': 'verification_miss'},
])
def test_other_holds_still_wait_for_a_person(extra):
    hold = _hold(**extra)

    assert not pass2_may_autoapprove(hold)
    assert not pass2_may_release(hold)


def test_pass2_finding_the_ad_again_releases_the_hold_and_the_recut_cuts_it(monkeypatch):
    hold = _hold()

    to_cut, for_ui, held, corroborated, candidates = _gate(hold)

    assert (to_cut, for_ui, held, candidates) == ([], [], [], [])
    assert corroborated == 1
    [filed] = _filed_confirms(monkeypatch, [hold])
    assert filed['source_hold_reason'] == HOLD_REASON_REVIEWER_REJECT_CONFLICT

    ads_to_remove, all_ads = _recut(monkeypatch, hold, filed)

    assert _spans(ads_to_remove) == [(START, END)]
    assert not any(is_pending_review(a) for a in all_ads)


@pytest.mark.parametrize('finding', [(929.0, 971.2), (932.0, 971.2)])
def test_a_released_hold_stays_cut_on_later_recuts(monkeypatch, finding):
    hold = _hold()
    _gate(hold, *finding)
    [filed] = _filed_confirms(monkeypatch, [hold])
    first, all_ads = _recut(monkeypatch, hold, filed)
    [released] = [a for a in all_ads if not is_pending_review(a)]
    assert first

    # The stored marker after the first recut: cut, with the reviewer's reject still on it.
    again, _all = _recut(monkeypatch, dict(released, was_cut=True), filed)

    assert _spans(again) == _spans(first)


@pytest.mark.parametrize('approved', [(START, END - 10.0), None], ids=['trimmed', 'whole'])
def test_audio_beyond_an_older_confirm_stays_held(monkeypatch, approved):
    # A reprocess widened the hold; the confirm on file is from the earlier, narrower one.
    hold = _hold(start=START, end=END + 40.0)
    older = {'original_bounds': {'start': START, 'end': END},
             'corrected_bounds': approved and {'start': approved[0], 'end': approved[1]},
             'source_hold_reason': HOLD_REASON_REVIEWER_REJECT_CONFLICT}
    start, end = approved or (START, END)

    ads_to_remove, all_ads = _recut(monkeypatch, hold, older)

    assert _spans(ads_to_remove) == [(start, end)]
    assert _spans(a for a in all_ads if is_pending_review(a)) == [(end, END + 40.0)]


def test_a_hold_closed_before_its_release_applied_stays_uncut(monkeypatch):
    hold = _hold()
    _gate(hold)
    [filed] = _filed_confirms(monkeypatch, [hold])
    hold.update(held_for_review=False, closed_hold_reason=hold.pop('hold_reason'))

    ads_to_remove, _all = _recut(monkeypatch, hold, filed)

    assert ads_to_remove == []


def test_an_outright_reject_is_not_lifted_by_an_auto_filed_confirm(monkeypatch):
    hold = _hold()
    _gate(hold)
    [filed] = _filed_confirms(monkeypatch, [hold])
    reject = _hold(held_for_review=False)
    del reject['hold_reason']

    ads_to_remove, _all = _recut(monkeypatch, reject, filed)

    assert ads_to_remove == []


def test_a_partial_finding_goes_to_review_instead_of_releasing_the_hold():
    hold = _hold()

    *_rest, corroborated, candidates = _gate(hold, 935.0, 950.0)

    assert corroborated == 0
    assert [(sub['start'], sub['end'], h is hold) for sub, h in candidates] == [(935.0, 950.0, True)]


def test_a_finding_below_the_cut_floor_does_not_approve_the_hold():
    hold = _hold()

    *_rest, corroborated, candidates = _gate(hold, confidence=0.80)

    assert (corroborated, candidates) == (0, [])
    assert not hold.get('pass2_corroborated')


def test_without_the_cue_pass2_leaves_the_hold_pending():
    hold = _hold(cue_snap=None)

    *_rest, corroborated, candidates = _gate(hold)

    assert (corroborated, candidates) == (0, [])
    assert is_pending_review(hold)
