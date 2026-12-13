"""A reviewer trim the clamp rules overrule is held for review instead of cut."""
from tests.app_bootstrap import bootstrap

bootstrap('reviewer_overruled_trim_test_')

import json
import ad_reviewer
from ad_reviewer import overruled_trim_holds
from utils.markers import carve_fragment
from config import OVERRULED_TRIM_KEY, is_pending_review, pass2_may_autoapprove, pass2_may_release
from main_app.pipeline import review
from utils.markers import DAI_PROBE_SPANS, EDGE_TOLERANCE, parse_ad_markers, reviewer_hold_stands, usable_reviewer_proposal
from tests.unit.reviewer_test_utils import _LLMResp, _meta, _reviewer, _worded

LOG_NAME = 'ad_reviewer'


def _speech(start, end, words_per_s=3):
    """Continuous chunks of timed speech, ten seconds each."""
    chunks = []
    for lo in range(int(start), int(end), 10):
        hi = min(lo + 10, end)
        chunks.append(_worded(float(lo), float(hi), ' '.join(['word'] * int((hi - lo) * words_per_s))))
    return chunks


def _dai_ad(start=0.0, end=270.0):
    return {'start': start, 'end': end, 'confidence': 0.95, 'detection_stage': 'dai_differential',
            'category': 'sponsor', 'dai_core_spans': [{'start': start, 'end': end}],
            DAI_PROBE_SPANS: [{'start': start + 0.5, 'end': start + 4.5}]}


def _plain_ad(start, end):
    return {'start': start, 'end': end, 'confidence': 0.95, 'detection_stage': 'claude',
            'category': 'sponsor', 'sponsor': 'Acme'}


def _review(monkeypatch, ad, proposed, segments, pass_num=1):
    monkeypatch.setattr(
        'ad_reviewer.call_llm_for_window',
        lambda **kwargs: (_LLMResp(
            f'[{{"start": {proposed[0]}, "end": {proposed[1]}, "is_ad": true, "confidence": 0.94}}]'), None))
    return _reviewer().review(
        accepted_ads=[ad], resurrection_eligible=[], segments=segments,
        episode_meta=_meta(), pass_num=pass_num, pass_model='test-model')


def test_dai_floor_overrule_cuts_agreed_part_and_holds_the_rest(monkeypatch, caplog):
    ad = _dai_ad()
    with caplog.at_level('INFO', logger=LOG_NAME):
        result = _review(monkeypatch, ad, (0.0, 176.9), _speech(0, 270))
    verdict = result.verdicts[0]
    assert verdict.verdict == 'adjust'
    assert (verdict.adjusted_start, verdict.adjusted_end) == (0.0, 176.9)
    assert [(a['start'], a['end']) for a in result.accepted_after_review] == [(0.0, 176.9)]
    assert verdict.overruled_spans == ((176.9, 270.0),)
    assert verdict.overruled_trim
    assert 'holding 176.9-270.0s (93.1s)' in caplog.text


def test_overruled_hold_shape():
    ad = _dai_ad()
    verdict = ad_reviewer.ReviewVerdict(
        pool='accepted', pass_num=1, verdict='adjust', original_start=0.0, original_end=270.0,
        adjusted_start=0.0, adjusted_end=176.9, overruled_spans=((176.9, 270.0),),
        overruled_trim=True)
    held, = overruled_trim_holds(ad, verdict)
    assert (held['start'], held['end']) == (176.9, 270.0)
    assert held['hold_reason'] == 'reviewer_boundary_conflict'
    assert held['held_for_review'] and not held['was_cut'] and is_pending_review(held)
    # The verdict's adjusted bounds; they do not overlap the hold, so approving it is a whole-span confirm.
    assert (held['reviewer_proposed_start'], held['reviewer_proposed_end']) == (0.0, 176.9)
    assert usable_reviewer_proposal(held, 176.9, 270.0, 60.0) is None
    assert held[OVERRULED_TRIM_KEY] is True
    assert not pass2_may_autoapprove(held)
    assert not pass2_may_release(held)
    assert ad['end'] == 270.0 and OVERRULED_TRIM_KEY not in ad


def test_ordinary_boundary_conflict_hold_stays_releasable():
    hold = {'hold_reason': 'reviewer_boundary_conflict'}
    assert pass2_may_autoapprove(hold) and pass2_may_release(hold)


def test_merge_adds_the_hold_beside_the_trimmed_marker(monkeypatch):
    ad = _dai_ad()
    result = _review(monkeypatch, ad, (0.0, 176.9), _speech(0, 270))
    master = [ad]
    review._merge_reviewer_result(result, master)
    assert [(m['start'], m['end'], bool(m.get('held_for_review'))) for m in master] == [
        (0.0, 176.9, False), (176.9, 270.0, True)]


def test_start_edge_overrule(monkeypatch):
    ad = _dai_ad(0.0, 270.0)
    result = _review(monkeypatch, ad, (93.1, 270.0), _speech(0, 270))
    verdict = result.verdicts[0]
    assert verdict.overruled_spans == ((0.0, 93.1),)
    assert (verdict.adjusted_start, verdict.adjusted_end) == (93.1, 270.0)


def test_both_edges_overrule(monkeypatch):
    ad = _dai_ad(0.0, 270.0)
    result = _review(monkeypatch, ad, (50.0, 200.0), _speech(0, 270))
    verdict = result.verdicts[0]
    assert verdict.overruled_spans == ((0.0, 50.0), (200.0, 270.0))
    assert (verdict.adjusted_start, verdict.adjusted_end) == (50.0, 200.0)
    holds = overruled_trim_holds(ad, verdict)
    assert [(h['start'], h['end']) for h in holds] == [(0.0, 50.0), (200.0, 270.0)]


def test_plain_trim_inside_the_cap_is_unchanged(monkeypatch):
    ad = _plain_ad(100.0, 200.0)
    result = _review(monkeypatch, ad, (100.0, 150.0), _speech(0, 270))
    verdict = result.verdicts[0]
    assert verdict.overruled_spans == ()
    assert (verdict.adjusted_start, verdict.adjusted_end) == (100.0, 150.0)


def test_overruled_audio_with_few_words_is_not_held(monkeypatch):
    segments = _speech(0, 176.9) + [_worded(180.0, 270.0, 'one two three four five')]
    ad = _dai_ad()
    result = _review(monkeypatch, ad, (0.0, 176.9), segments)
    assert result.verdicts[0].overruled_spans == ()


def test_overruled_audio_of_ten_seconds_or_less_is_not_held():
    spans = ad_reviewer._overruled_spans((0.0, 186.9), (0.0, 176.9), _speech(0, 270))
    assert spans == ()
    spans = ad_reviewer._overruled_spans((0.0, 187.0), (0.0, 176.9), _speech(0, 270))
    assert spans == ((176.9, 187.0),)


def test_overrule_without_a_worthwhile_agreed_cut_holds_the_whole_span(monkeypatch):
    ad = _dai_ad(0.0, 270.0)
    result = _review(monkeypatch, ad, (0.0, 5.0), _speech(0, 270))
    assert result.verdicts[0].boundary_conflict
    assert [h['hold_reason'] for h in result.held_by_boundary_conflict] == ['reviewer_boundary_conflict']
    assert not result.accepted_after_review
    held, = result.held_by_boundary_conflict
    assert held[OVERRULED_TRIM_KEY] is True
    assert not pass2_may_autoapprove(held) and not pass2_may_release(held)
    master = [ad]
    review._merge_reviewer_result(result, master)
    assert master[0][OVERRULED_TRIM_KEY] is True and len(master) == 1
    assert not pass2_may_autoapprove(master[0]) and not pass2_may_release(master[0])


def test_recovered_trim_the_clamp_widened_is_held(monkeypatch):
    ad = _dai_ad()
    reviewer = _reviewer()
    verdict = ad_reviewer.ReviewVerdict(
        pool='accepted', pass_num=1, verdict='confirmed', original_start=0.0, original_end=270.0,
        reasoning='This is an ad, trim the tail: the ad ends at 176.9', structured_is_ad=None)
    monkeypatch.setattr(reviewer, '_review_single', lambda **kw: (verdict, ad))
    monkeypatch.setattr(reviewer, '_recover_contradiction_trim', lambda *a, **k: (0.0, 176.9))
    monkeypatch.setattr(ad_reviewer, 'reasoning_affirms_ad', lambda r: True)
    monkeypatch.setattr(ad_reviewer, 'is_contradiction_hold', lambda *a, **k: False)
    result = reviewer.review(accepted_ads=[ad], resurrection_eligible=[], segments=_speech(0, 270),
                             episode_meta=_meta(), pass_num=1, pass_model='test-model')
    assert [(a['start'], a['end']) for a in result.accepted_after_review] == [(0.0, 176.9)]
    assert verdict.overruled_spans == ((176.9, 270.0),) and verdict.overruled_trim
    held, = overruled_trim_holds(ad, verdict)
    assert (held['start'], held['end']) == (176.9, 270.0)


def test_apply_verdict_returns_the_overruled_holds():
    ui_ad = _dai_ad()
    verdict = ad_reviewer.ReviewVerdict(
        pool='accepted', pass_num=2, verdict='adjust', original_start=0.0, original_end=270.0,
        adjusted_start=0.0, adjusted_end=176.9, overruled_spans=((176.9, 270.0),), overruled_trim=True)
    held = review._apply_reviewer_verdict_to_ad(ui_ad, verdict)
    assert [(h['start'], h['end']) for h in held] == [(176.9, 270.0)]
    assert (ui_ad['start'], ui_ad['end']) == (0.0, 176.9)


def test_hold_flag_survives_storage_carving_and_recut_checks():
    ad = _dai_ad()
    verdict = ad_reviewer.ReviewVerdict(
        pool='accepted', pass_num=1, verdict='adjust', original_start=0.0, original_end=270.0,
        adjusted_start=0.0, adjusted_end=176.9, overruled_spans=((176.9, 270.0),), overruled_trim=True)
    held, = overruled_trim_holds(ad, verdict)
    stored, = parse_ad_markers(json.dumps([held]))
    assert stored[OVERRULED_TRIM_KEY] is True
    piece = carve_fragment(stored, 180.0, 270.0)
    assert piece[OVERRULED_TRIM_KEY] is True
    auto = {'start': 176.9, 'end': 270.0, 'auto_filed': True, 'hold_reason': 'reviewer_boundary_conflict'}
    assert reviewer_hold_stands(stored, [auto])
    assert not reviewer_hold_stands({k: v for k, v in stored.items() if k != OVERRULED_TRIM_KEY}, [auto])


def test_untimed_segment_counts_pro_rata_by_overlap():
    seg = {'start': 0.0, 'end': 60.0, 'text': ' '.join(['w'] * 50)}
    assert ad_reviewer._words_in_span([seg], 0.0, 6.0) == 5
    assert ad_reviewer._words_in_span([seg], 54.0, 66.0) == 5
    assert ad_reviewer._words_in_span([seg], 0.0, 60.0) == 50
    assert ad_reviewer._words_in_span([seg], 70.0, 80.0) == 0


def test_pass2_overruled_spans_exclude_pass1_cuts():
    cuts = [{'start': 100.0, 'end': 150.0}, {'start': 190.0, 'end': 200.0}]
    assert review._outside_cuts(((120.0, 200.0),), cuts) == ((150.0, 190.0),)
    assert review._outside_cuts(((120.0, 200.0),), cuts[:1]) == ((150.0, 200.0),)
    assert review._outside_cuts(((120.0, 150.0 + EDGE_TOLERANCE / 2),), cuts[:1]) == ()
    assert review._outside_cuts(((300.0, 310.0),), cuts) == ((300.0, 310.0),)
