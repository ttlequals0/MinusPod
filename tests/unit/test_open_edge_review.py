"""A one-edge pattern match goes to the reviewer for its open edge and is held, never cut short."""
import json

import httpx
import openai
import pytest

from tests.app_bootstrap import bootstrap

bootstrap('open_edge_review_test_')

from ad_detector import AdDetector
from ad_reviewer import ReviewVerdict, split_open_edge_pool, split_resurrection_pool
from ad_validator import AdValidator
from config import (HOLD_REASON_ESTIMATED_PATTERN, HOLD_REASON_REVIEWER_REJECT_CONFLICT,
                    is_pending_review)
from main_app import processing
from main_app.pipeline import common, detect, review
from tests.unit.pipeline_test_utils import stub_clear_fallback
from tests.unit.reviewer_test_utils import _meta, _resp, _reviewer, _worded
from utils.markers import drop_closed_open_edge, member_spans, note_fold

SLUG, EPISODE = 'example-podcast', 'a1b2c3d4e5f6'
MIN_CUT = 0.80


def _segments():
    return [_worded(0.0, 53.3, 'we talk about the show for a while before the break'),
            _worded(53.3, 78.48, 'this episode is brought to you by acme widgets the best widgets'),
            _worded(78.48, 83.84, 'visit acme dot example and use code save'),
            _worded(83.84, 120.0, 'and now back to the interview we were having')]


def _marker(open_edge='start', **extra):
    start, end = (78.48, 83.84) if open_edge == 'start' else (53.3, 58.0)
    return {'start': start, 'end': end, 'confidence': 0.9, 'sponsor': 'Acme',
            'reason': 'Acme (pattern #7, closing line "visit acme dot example" 81%)',
            'detection_stage': 'text_pattern', 'pattern_id': 7,
            'pattern_open_edge': open_edge, **extra}


def _validated(*markers):
    """The validator and confidence gate output for the markers: (cuts, all markers)."""
    ads = AdValidator(3600.0, _segments(), splice_veto_enabled=False).validate(list(markers)).ads
    cuts, _ = detect._gate_validation_by_confidence(SLUG, EPISODE, ads, MIN_CUT)
    return cuts, ads


def _proxy_422():
    request = httpx.Request('POST', 'http://example.com/v1/chat/completions')
    return openai.UnprocessableEntityError(
        'Error code: 422', response=httpx.Response(422, request=request),
        body={'error': {'message': 'Unprocessable request', 'type': 'invalid_request_error'}})


@pytest.fixture
def reviewer(monkeypatch):
    built = _reviewer()
    monkeypatch.setattr(review, '_ad_review_enabled', lambda db: True)
    monkeypatch.setattr(review, '_build_reviewer', lambda db, detector: built)
    stub_clear_fallback(monkeypatch)
    monkeypatch.setattr(common, '_publish_status', lambda *args: None)
    monkeypatch.setattr(processing.storage, 'save_combined_ads', lambda *args: None)
    return built


def _answer(reviewer, *ads):
    reviewer._llm_client.messages_create.return_value = _resp(json.dumps(list(ads)))


def _run(cuts, ads):
    return review._run_ad_reviewer(
        SLUG, EPISODE, 1, list(cuts), ads, _segments(), 'Example Podcast', 'Episode',
        '', '', MIN_CUT, 1, 'test-model')


def _reply(start, end):
    return {'start': start, 'end': end, 'is_ad': True, 'reason': 'Acme read', 'confidence': 0.9}


def test_open_edge_pool_selects_the_held_one_edge_match():
    cuts, ads = _validated(_marker())
    assert cuts == []
    assert split_open_edge_pool(ads) == ads


def test_open_edge_pool_leaves_out_everything_else():
    _, ads = _validated(_marker(), _marker(start=200.0, end=206.0, pattern_open_edge=None))
    held = ads[0]
    assert split_open_edge_pool(ads) == [held]
    assert split_open_edge_pool([dict(held, hold_reason='no_cue_evidence')]) == []
    assert split_open_edge_pool([dict(held, was_cut=True)]) == []


def test_the_resurrection_band_is_not_loosened_for_it():
    cuts, ads = _validated(_marker())
    assert split_resurrection_pool(ads, cuts, MIN_CUT) == []


@pytest.mark.parametrize('open_edge, said', [
    ('start', 'closing line'), ('end', 'opening line')])
def test_prompt_tells_the_reviewer_which_edge_is_unknown(reviewer, open_edge, said):
    ad = _validated(_marker(open_edge))[1][0]
    prompt = reviewer._build_user_prompt(
        ad=ad, segments=_segments(), episode_meta=_meta(), pool='accepted')
    assert f'Only the {said}' in prompt
    assert f'{open_edge} is unknown' in prompt


def test_prompt_for_an_ordinary_ad_has_no_open_edge_wording(reviewer):
    ad = {'start': 53.3, 'end': 83.84, 'confidence': 0.9, 'detection_stage': 'claude'}
    prompt = reviewer._build_user_prompt(
        ad=ad, segments=_segments(), episode_meta=_meta(), pool='accepted')
    assert 'is unknown' not in prompt


def test_adjust_to_the_full_ad_cuts_it(reviewer):
    cuts, ads = _validated(_marker())
    _answer(reviewer, _reply(53.3, 83.84))
    new_cuts, markers = _run(cuts, ads)
    assert [(c['start'], c['end']) for c in new_cuts] == [(53.3, 83.84)]
    (marker,) = markers
    assert (marker['start'], marker['end']) == (53.3, 83.84)
    assert marker['was_cut'] is True and not marker.get('held_for_review')
    assert 'hold_reason' not in marker and 'pattern_open_edge' not in marker
    assert 'pattern_open_edge' not in new_cuts[0]
    flags = marker['validation']['flags']
    assert marker['validation']['decision'] == 'ACCEPT'
    assert not any(f.endswith('one edge unplaced') for f in flags)
    assert not any(f.startswith('INFO: Held for review') for f in flags)


def test_adjust_that_stays_too_short_is_held(reviewer):
    cuts, ads = _validated(_marker())
    _answer(reviewer, _reply(77.5, 83.84))
    new_cuts, (marker,) = _run(cuts, ads)
    assert new_cuts == []
    assert marker['was_cut'] is False and is_pending_review(marker)
    assert marker['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN


def test_reject_is_not_cut(reviewer):
    cuts, ads = _validated(_marker())
    reviewer._llm_client.messages_create.return_value = _resp('[]')
    new_cuts, (marker,) = _run(cuts, ads)
    assert new_cuts == []
    assert marker['was_cut'] is False
    assert marker['hold_reason'] == HOLD_REASON_REVIEWER_REJECT_CONFLICT


def test_confirm_without_a_change_is_held(reviewer):
    cuts, ads = _validated(_marker())
    _answer(reviewer, _reply(78.48, 83.84))
    new_cuts, (marker,) = _run(cuts, ads)
    assert new_cuts == []
    assert marker['was_cut'] is False and is_pending_review(marker)
    assert marker['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN


def test_reviewer_failure_is_held(reviewer, monkeypatch):
    monkeypatch.setattr('ad_reviewer.call_llm_for_window',
                        lambda **kwargs: (None, _proxy_422()))
    cuts, ads = _validated(_marker())
    new_cuts, (marker,) = _run(cuts, ads)
    assert new_cuts == []
    assert marker['was_cut'] is False and is_pending_review(marker)
    assert marker['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN


def test_disabled_reviewer_leaves_it_held(monkeypatch):
    monkeypatch.setattr(review, '_ad_review_enabled', lambda db: False)
    cuts, ads = _validated(_marker())
    new_cuts, markers = _run(cuts, ads)
    assert new_cuts == []
    (marker,) = markers
    assert marker['was_cut'] is False and is_pending_review(marker)
    assert marker['hold_reason'] == HOLD_REASON_ESTIMATED_PATTERN


def test_the_open_start_cannot_run_back_across_an_earlier_cut(reviewer):
    earlier = {'start': 20.0, 'end': 52.0, 'confidence': 0.95, 'detection_stage': 'claude',
               'was_cut': True, 'validation': {'user_confirmed': True}}
    cuts, ads = _validated(_marker())
    _answer(reviewer, _reply(40.0, 83.84))
    new_cuts, _ = _run([earlier, *cuts], [earlier, *ads])
    released = next(c for c in new_cuts if c is not earlier)
    assert (released['start'], released['end']) == (52.0, 83.84)
    assert (earlier['start'], earlier['end']) == (20.0, 52.0)


def test_the_open_start_stops_at_an_earlier_cut_the_reviewer_just_widened(reviewer):
    earlier = {'start': 20.0, 'end': 45.0, 'confidence': 0.95, 'detection_stage': 'claude',
               'was_cut': True}
    cuts, ads = _validated(_marker())
    reviewer._llm_client.messages_create.side_effect = [
        _resp(json.dumps([_reply(20.0, 52.0)])), _resp(json.dumps([_reply(40.0, 83.84)]))]
    new_cuts, _ = _run([earlier, *cuts], [earlier, *ads])
    spans = sorted((c['start'], c['end']) for c in new_cuts)
    assert spans == [(20.0, 52.0), (52.0, 83.84)]


def test_the_open_end_cannot_run_forward_across_a_later_cut(reviewer):
    later = {'start': 70.0, 'end': 90.0, 'confidence': 0.95, 'detection_stage': 'claude',
             'was_cut': True, 'validation': {'user_confirmed': True}}
    cuts, ads = _validated(_marker('end'))
    _answer(reviewer, _reply(53.3, 85.0))
    new_cuts, _ = _run([*cuts, later], [*ads, later])
    released = next(c for c in new_cuts if c is not later)
    assert (released['start'], released['end']) == (53.3, 70.0)


def _phrase_marker(**extra):
    return _marker(text_start=78.48, text_end=83.84, **extra)


def test_member_record_keeps_the_open_edge():
    ad = _phrase_marker()
    assert member_spans(ad)[0]['pattern_open_edge'] == 'start'
    note_fold(ad, {'start': 80.0, 'end': 83.0, 'confidence': 0.9,
                   'detection_stage': 'claude', 'reason': 'ad read'})
    text = next(m for m in ad['merged_member_spans'] if m['stage'] == 'text_pattern')
    assert text['pattern_open_edge'] == 'start'


@pytest.mark.parametrize('open_edge, start, end, kept', [
    ('start', 78.48, 83.84, True), ('start', 53.3, 83.84, False),
    ('end', 53.3, 58.0, True), ('end', 53.3, 70.0, False)])
def test_open_edge_clears_once_a_merge_moves_that_edge(open_edge, start, end, kept):
    ad = _marker(open_edge, text_start=78.48 if open_edge == 'start' else 53.3,
                 text_end=83.84 if open_edge == 'start' else 58.0)
    ad.update(start=start, end=end)
    drop_closed_open_edge(ad)
    assert ('pattern_open_edge' in ad) is kept


def test_an_llm_read_that_covers_the_phrase_closes_the_open_edge():
    llm = {'start': 53.3, 'end': 83.84, 'confidence': 0.9, 'detection_stage': 'claude',
           'reason': 'Acme read', 'category': 'sponsor'}
    merged = AdDetector.__new__(AdDetector)._merge_detection_results(
        [llm, _phrase_marker(category='sponsor')], _segments(), action_map=None)
    (marker,) = merged
    assert (marker['start'], marker['end']) == (53.3, 83.84)
    assert 'pattern_open_edge' not in marker


def test_a_marker_the_merge_leaves_alone_keeps_its_open_edge():
    (marker,) = AdDetector.__new__(AdDetector)._merge_detection_results(
        [_phrase_marker(category='sponsor')], _segments(), action_map=None)
    assert marker['pattern_open_edge'] == 'start'


def _reject_verdict(**extra):
    return ReviewVerdict(pool='accepted', pass_num=1, verdict='reject',
                         original_start=78.48, original_end=83.84, **extra)


def test_a_plain_reject_drops_the_validator_hold():
    marker = _validated(_marker())[1][0]
    review._apply_reviewer_verdict_to_ad(marker, _reject_verdict())
    assert marker['was_cut'] is False and not is_pending_review(marker)
    assert 'hold_reason' not in marker and marker['source'] == 'reviewer'
    assert 'pattern_open_edge' not in marker
    assert not any(f.startswith('INFO: Held for review') for f in marker['validation']['flags'])


def test_a_reject_the_floor_holds_stays_a_conflict_hold():
    marker = _validated(_marker())[1][0]
    review._apply_reviewer_verdict_to_ad(
        marker, _reject_verdict(reject_hold_reason=HOLD_REASON_REVIEWER_REJECT_CONFLICT))
    assert is_pending_review(marker)
    assert marker['hold_reason'] == HOLD_REASON_REVIEWER_REJECT_CONFLICT
