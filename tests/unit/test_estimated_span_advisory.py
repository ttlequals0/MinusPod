"""tests/unit/test_estimated_span_advisory.py"""
from tests.app_bootstrap import bootstrap
bootstrap('estimated_span_advisory_test_')

from unittest.mock import MagicMock

import pytest

from ad_detector import AdDetector, _corroborating_spans, _label_reach, dai_differential_ads
from ad_validator import AdValidator
from config import HOLD_REASON_ESTIMATED_PATTERN
from ad_detector.boundaries import get_uncovered_portions, tighten_pattern_regions
from text_pattern_matcher import TextPatternMatcher, AdPattern, TextMatch
from tests.unit.marker_test_utils import member_bases
from utils.markers import note_fold, note_merged_members

SEGMENTS = [{'start': s, 'end': s + 5.0, 'text': 'words ' * 12}
            for s in range(1970, 2100, 5)]


def test_estimated_pattern_span_does_not_clear_hold():
    # start=2040 (< last['end']=2043) forces a true overlap so the merge
    # reaches the stage-set corroboration check instead of the separate
    # (#541) adjacency-is-not-corroboration bypass for touching spans.
    ads = [
        {'start': 1976.0, 'end': 2043.0, 'confidence': 0.94,
         'detection_stage': 'text_pattern', 'pattern_id': 600,
         'span_estimated': True, 'sponsor': 'ShowOutro',
         'reason': 'ShowOutro (pattern #600)', 'category': 'sponsor'},
        {'start': 2040.0, 'end': 2084.0, 'confidence': 0.95,
         'detection_stage': 'dai_differential',
         'differential_uncorroborated': True, 'held_for_review': True,
         'reason': 'Audio differs across fetches', 'category': 'sponsor'},
    ]
    d = AdDetector.__new__(AdDetector)
    merged = d._merge_detection_results(ads, SEGMENTS, action_map=None)
    held = [m for m in merged if m.get('held_for_review')]
    assert held, "estimated span must not corroborate the differential hold"


def test_estimated_pattern_stage_promotion_does_not_corroborate_hold():
    # Three-member fold promotes last's stage to text_pattern before the held
    # differential arrives; that promoted stage must still count as advisory.
    ads = [
        {'start': 2000.0, 'end': 2044.0, 'confidence': 0.9,
         'detection_stage': 'claude', 'reason': 'ad read', 'category': 'sponsor'},
        {'start': 2005.0, 'end': 2043.0, 'confidence': 0.85,
         'detection_stage': 'text_pattern', 'pattern_id': 600,
         'span_estimated': True, 'sponsor': 'Acme',
         'reason': 'Acme (pattern #600)', 'category': 'sponsor'},
        {'start': 2040.0, 'end': 2084.0, 'confidence': 0.95,
         'detection_stage': 'dai_differential',
         'differential_uncorroborated': True, 'held_for_review': True,
         'reason': 'Audio differs across fetches', 'category': 'sponsor'},
    ]
    d = AdDetector.__new__(AdDetector)
    merged = d._merge_detection_results(ads, None, action_map=None)
    assert len(merged) == 1
    assert merged[0].get('held_for_review')
    assert merged[0].get('differential_uncorroborated')


CLAUDE_MEMBER = {'start': 649.4, 'end': 921.1, 'confidence': 0.9,
                 'detection_stage': 'claude', 'reason': 'ad read'}


def _estimated_member(start=831.75):
    return {'start': start, 'end': 999.65, 'confidence': 0.85,
            'detection_stage': 'text_pattern', 'pattern_id': 600,
            'span_estimated': True, 'text_start': 831.75, 'text_end': 860.0,
            'sponsor': 'Acme', 'reason': 'Acme (pattern #600)'}


@pytest.mark.parametrize('ads,members', [
    pytest.param([CLAUDE_MEMBER, _estimated_member()],
                 [{'start': 649.4, 'end': 921.1, 'stage': 'claude'},
                  {'start': 831.75, 'end': 860.0, 'stage': 'text_pattern'}],
                 id='claude_first'),
    pytest.param([_estimated_member(start=649.4), CLAUDE_MEMBER],
                 [{'start': 831.75, 'end': 860.0, 'stage': 'text_pattern'},
                  {'start': 649.4, 'end': 921.1, 'stage': 'claude'}],
                 id='estimate_first'),
])
def test_folded_marker_records_only_the_matched_text(ads, members):
    # The accumulator may start as either member; the estimated tail never
    # becomes protected audio the reviewer has to keep.
    d = AdDetector.__new__(AdDetector)

    merged = d._merge_detection_results([dict(a) for a in ads], None,
                                        action_map=None)

    assert len(merged) == 1
    assert member_bases(merged[0]['merged_member_spans']) == members


def test_estimate_moved_by_a_snap_still_narrows_to_its_text():
    # A snap moved the end 0.4s; the estimated tail is still not evidence.
    ad = dict(_estimated_member(), end=1000.05)

    note_fold(ad, {'start': 1100.0, 'end': 1200.0, 'confidence': 0.9,
                   'detection_stage': 'claude'})

    assert member_bases(ad['merged_member_spans'][0]) == {
        'start': 831.75, 'end': 860.0, 'stage': 'text_pattern'}


def test_tightening_moves_the_span_but_not_the_label_reach():
    # Snapping to LLM bounds only moves the bounds: the flag still gates
    # corroboration, and the label still reaches only the matched text.
    region = {'start': 501.1, 'end': 601.1, 'pattern_id': 614}
    marker = {'start': 501.1, 'end': 601.1, 'pattern_id': 614,
              'detection_stage': 'text_pattern', 'span_estimated': True,
              'text_start': 501.1, 'text_end': 510.0}
    claude = [{'start': 501.1, 'end': 539.2, 'confidence': 0.98,
               'category': 'sponsor'}]

    tighten_pattern_regions(claude, [region], [marker], None)

    assert (marker['start'], marker['end']) == (501.1, 539.2)
    assert marker['span_estimated'] is True
    assert _label_reach(marker) == pytest.approx(8.9)


@pytest.mark.parametrize('pattern_first', [False, True])
def test_bundled_llm_bound_stops_estimated_pattern_tail(pattern_first):
    claude = {'start': 100.0, 'end': 222.0, 'confidence': 0.98,
              'category': 'sponsor', 'detection_stage': 'claude',
              'reason': 'Two ad reads'}
    marker = {'start': 185.0, 'end': 295.0, 'confidence': 0.85,
              'category': 'sponsor', 'detection_stage': 'text_pattern',
              'pattern_id': 600, 'span_estimated': True,
              'text_start': 185.0, 'text_end': 222.0,
              'reason': 'Matched second ad'}
    region = {'start': 185.0, 'end': 295.0, 'pattern_id': 600,
              'category': 'sponsor'}

    tighten_pattern_regions([claude], [region], [marker], None)
    uncovered = get_uncovered_portions(claude, [region])
    candidates = [marker, *uncovered] if pattern_first else [*uncovered, marker]
    merged = AdDetector.__new__(AdDetector)._merge_detection_results(
        candidates, action_map=None)

    assert (marker['start'], marker['end']) == (185.0, 222.0)
    assert (region['start'], region['end']) == (185.0, 222.0)
    assert [(m['start'], m['end']) for m in merged] == [(100.0, 222.0)]
    assert member_bases(merged[0]['merged_member_spans']) == [
        {'start': 100.0, 'end': 222.0, 'stage': 'claude'},
        {'start': 185.0, 'end': 222.0, 'stage': 'text_pattern'},
    ]


def test_bundled_llm_bound_stops_estimated_pattern_head():
    marker = {'start': 100.0, 'end': 222.0, 'pattern_id': 600,
              'span_estimated': True, 'text_start': 185.0,
              'text_end': 222.0}
    region = {'start': 100.0, 'end': 222.0, 'pattern_id': 600}
    claude = [{'start': 150.0, 'end': 250.0, 'confidence': 0.98,
               'category': 'sponsor'}]

    tighten_pattern_regions(claude, [region], [marker], None)

    assert (marker['start'], marker['end']) == (150.0, 222.0)
    assert (region['start'], region['end']) == (150.0, 222.0)


@pytest.mark.parametrize('claude,text_end', [
    ([], 222.0),
    ([{'start': 225.0, 'end': 260.0, 'confidence': 0.98,
       'category': 'sponsor'}], 222.0),
    ([{'start': 100.0, 'end': 222.0, 'confidence': 0.98,
       'category': 'sponsor'},
      {'start': 184.0, 'end': 223.0, 'confidence': 0.98,
       'category': 'sponsor'}], 222.0),
    ([{'start': 100.0, 'end': 191.0, 'confidence': 0.98,
       'category': 'sponsor'}], 191.0),
])
def test_estimated_pattern_stays_advisory_without_full_anchor(claude, text_end):
    marker = {'start': 185.0, 'end': 295.0, 'pattern_id': 600,
              'span_estimated': True, 'text_start': 185.0,
              'text_end': text_end}
    region = {'start': 185.0, 'end': 295.0, 'pattern_id': 600}

    tighten_pattern_regions(claude, [region], [marker], None)

    assert marker['end'] == 295.0
    assert region['end'] == 295.0


def test_estimated_pattern_without_in_span_text_stays_advisory():
    marker = {'start': 185.0, 'end': 295.0, 'pattern_id': 600,
              'span_estimated': True, 'text_start': 100.0,
              'text_end': 120.0}
    region = {'start': 185.0, 'end': 295.0, 'pattern_id': 600}
    claude = [{'start': 100.0, 'end': 220.0, 'confidence': 0.98,
               'category': 'sponsor'}]

    tighten_pattern_regions(claude, [region], [marker], None)

    assert marker['end'] == 295.0
    assert region['end'] == 295.0


def test_label_reach_is_clipped_to_the_entry_span():
    # Text bounds recorded outside the span claim no audio at all.
    entry = {'start': 831.75, 'end': 999.65, 'span_estimated': True,
             'text_start': 700.0, 'text_end': 800.0}

    assert _label_reach(entry) == 0.0


def test_merge_matches_propagates_estimated_span_conservatively():
    # Grounded 100-140 match (wins as "best") folds with an estimated 60-145
    # one; span_estimated must survive from the losing member too.
    matcher = TextPatternMatcher.__new__(TextPatternMatcher)
    grounded = TextMatch(pattern_id=1, start=100.0, end=140.0, confidence=0.95,
                          sponsor='Acme', match_type='outro',
                          span_estimated=False, text_start=100.0, text_end=140.0)
    estimated = TextMatch(pattern_id=2, start=60.0, end=145.0, confidence=0.9,
                           sponsor='Acme', match_type='outro',
                           span_estimated=True)

    merged = matcher._merge_matches([grounded, estimated])

    assert len(merged) == 1
    result = merged[0]
    assert (result.start, result.end) == (60.0, 145.0)
    assert result.span_estimated is True
    assert (result.text_start, result.text_end) == (100.0, 140.0)


class TestOutroAnchoredSpanEstimation:
    """_find_phrase_matches (the outro-anchored branch touched by this task)
    must stamp span_estimated at construction time, not only when a test
    hand-sets the flag on a directly constructed TextMatch."""

    def _matcher(self):
        matcher = TextPatternMatcher.__new__(TextPatternMatcher)
        matcher._patterns = []
        matcher._pattern_vectors = None
        matcher._vectorizer = None
        matcher._pattern_buckets = {}
        return matcher

    def _pattern(self):
        return AdPattern(
            id=600, text_template='outro', intro_variants=[],
            outro_variants=['thanks for listening to the show'],
            sponsor='ShowOutro', scope='global', avg_duration=60.0,
        )

    def test_outro_without_paired_intro_is_estimated(self):
        matcher = self._matcher()
        matcher._fuzzy_find = MagicMock(
            return_value=(500, 95, 'thanks for listening to the show'))
        matcher._char_pos_to_time = MagicMock(return_value=(140.0, 145.0))
        matcher._scan_for_intro = MagicMock(return_value=None)

        matches = matcher._find_phrase_matches('a' * 600, [], [], [self._pattern()])

        assert len(matches) == 1
        assert matches[0].span_estimated is True

    def test_outro_with_paired_intro_is_not_estimated(self):
        matcher = self._matcher()
        matcher._fuzzy_find = MagicMock(
            return_value=(500, 95, 'thanks for listening to the show'))
        matcher._char_pos_to_time = MagicMock(return_value=(140.0, 145.0))
        matcher._scan_for_intro = MagicMock(return_value=100.0)

        matches = matcher._find_phrase_matches('a' * 600, [], [], [self._pattern()])

        assert len(matches) == 1
        assert matches[0].span_estimated is False


def test_content_match_span_estimated_stays_false():
    # _score_windows (match_type='content') is a separate construction site
    # from the intro/outro phrase path; it never estimates a boundary, so
    # its matches must keep the dataclass default of span_estimated=False.
    from sklearn.feature_extraction.text import TfidfVectorizer

    ad_copy = (
        "this episode is brought to you by acme mattress the best "
        "mattress for deep sleep visit acme dot com slash podcast "
        "for twenty percent off your first order"
    )
    filler = (
        "the hosts talk about the news of the week and answer listener "
        "questions about many different unrelated topics and stories "
    )
    full_text = filler + ad_copy + " " + filler
    segments = [{'start': 0.0, 'end': 600.0}]
    segment_map = [(0, len(full_text), 0)]

    matcher = TextPatternMatcher.__new__(TextPatternMatcher)
    vectorizer = TfidfVectorizer(
        ngram_range=(1, 3), min_df=1, stop_words='english', lowercase=True)
    vectorizer.fit([ad_copy])
    matcher._vectorizer = vectorizer

    pattern = AdPattern(id=1, text_template=ad_copy, intro_variants=[],
                        outro_variants=[], sponsor='Acme', scope='global')
    target_vectors = vectorizer.transform([pattern.text_template])

    matches = []
    matcher._score_windows(full_text, segment_map, segments, matches,
                           [pattern], target_vectors, 180, 60)

    assert matches, "expected the ad-copy window to match its own pattern"
    assert all(m.span_estimated is False for m in matches)


def _unplaced_pattern_ad(start=1976.0, end=2043.0):
    return {'start': start, 'end': end, 'confidence': 0.94,
            'detection_stage': 'text_pattern', 'pattern_id': 600, 'pattern_defined': True,
            'pattern_edge_unplaced': True, 'has_unplaced_pattern_member': True, 'sponsor': 'Acme',
            'reason': 'Acme (pattern #600)', 'category': 'sponsor'}


def test_pattern_match_with_an_unplaced_edge_marks_its_ad():
    d = AdDetector.__new__(AdDetector)
    d.pattern_service = None
    all_ads, regions = [], []
    for match in (TextMatch(pattern_id=7, start=78.4, end=122.6, confidence=0.9,
                            match_type='content', end_unplaced=True),
                  TextMatch(pattern_id=8, start=200.0, end=230.0, confidence=0.9,
                            match_type='content')):
        d._add_pattern_match(match, 'text_pattern', 'content', all_ads, regions, 'ep1')

    assert all_ads[0]['pattern_edge_unplaced'] is True
    assert all_ads[0]['has_unplaced_pattern_member'] is True
    assert all_ads[0]['span_estimated'] is False
    assert not {'pattern_edge_unplaced', 'has_unplaced_pattern_member'} & set(all_ads[1])


def test_unplaced_member_is_recorded_on_the_merged_marker():
    ad = _unplaced_pattern_ad()
    note_fold(ad, {'start': 2000.0, 'end': 2030.0, 'confidence': 0.9,
                   'detection_stage': 'claude', 'reason': 'ad read'})

    text, claude = ad['merged_member_spans']
    assert (text['stage'], text['pattern_edge_unplaced']) == ('text_pattern', True)
    assert 'pattern_edge_unplaced' not in claude
    assert ad['pattern_edge_unplaced'] is True


def _differential(start=2040.0, end=2084.0, corroborating=()):
    regions = {'regions': [{'kind': 'differential', 'corr': 0.1, 'start_s': start, 'end_s': end}]}
    (ad,) = dai_differential_ads(regions, [], corroborating_spans=list(corroborating))
    return ad


def test_unplaced_pattern_does_not_corroborate_a_differential():
    # The hull shows a read is near, not that the differing audio is that read.
    hull = _unplaced_pattern_ad()
    assert _differential(corroborating=_corroborating_spans([hull])).get('differential_uncorroborated')
    assert not _differential(corroborating=_corroborating_spans(
        [dict(hull, pattern_edge_unplaced=False)])).get('differential_uncorroborated')

    merged = AdDetector.__new__(AdDetector)._merge_detection_results(
        [hull, _differential()], SEGMENTS, action_map=None)
    assert [m.get('differential_uncorroborated') for m in merged] == [True]
    assert not any(a.get('validation', {}).get('decision') == 'ACCEPT'
                   for a in AdValidator(3600.0, SEGMENTS, splice_veto_enabled=False).validate(merged).ads)


def test_estimated_pattern_span_does_not_corroborate_a_differential():
    # Like an unplaced edge, an end filled in from the pattern's duration shows a read is near.
    estimated = dict(_unplaced_pattern_ad(), pattern_edge_unplaced=False,
                     has_unplaced_pattern_member=False, span_estimated=True)
    assert _differential(
        corroborating=_corroborating_spans([estimated])).get('differential_uncorroborated')


def test_unplaced_pattern_stage_promotion_does_not_corroborate_hold():
    # The unplaced pattern promotes the LLM marker's stage; the promoted stage must stay
    # advisory when the held differential folds in after it.
    ads = [
        {'start': 2000.0, 'end': 2044.0, 'confidence': 0.9,
         'detection_stage': 'claude', 'reason': 'ad read', 'category': 'sponsor'},
        _unplaced_pattern_ad(2005.0, 2043.0),
        {'start': 2040.0, 'end': 2084.0, 'confidence': 0.95,
         'detection_stage': 'dai_differential',
         'differential_uncorroborated': True, 'held_for_review': True,
         'reason': 'Audio differs across fetches', 'category': 'sponsor'},
    ]
    (merged,) = AdDetector.__new__(AdDetector)._merge_detection_results(
        ads, None, action_map=None)
    assert merged.get('held_for_review') and merged.get('differential_uncorroborated')


def test_differential_under_an_unplaced_hull_is_not_cut_with_the_read_beside_it():
    # Hull 570-680 holding an LLM read at 600-653.6, a differential at 572-596 beside it.
    hull = _unplaced_pattern_ad(570.0, 680.0)
    note_merged_members(hull, {'start': 600.0, 'end': 653.6, 'confidence': 0.95,
                               'detection_stage': 'claude', 'reason': 'Acme read'})
    differential = _differential(572.0, 596.0, _corroborating_spans([hull]))
    merged = AdDetector.__new__(AdDetector)._merge_detection_results(
        [hull, differential], [], action_map=None)

    result = AdValidator(3600.0, [], splice_veto_enabled=False).validate(merged)

    # The overlap folds the held differential into the hull's marker, so the read is held
    # with it: nothing is cut, the differing audio least of all.
    assert [(a['start'], a['end'], a['validation']['decision'], a['hold_reason'])
            for a in result.ads] == [
        (572.0, 653.6, 'REVIEW', 'differential_uncorroborated'),
        (653.6, 680.0, 'REVIEW', HOLD_REASON_ESTIMATED_PATTERN)]


def _validated(ads):
    """(start, end, decision) after the detector merge and validation."""
    merged = AdDetector.__new__(AdDetector)._merge_detection_results(
        [dict(a) for a in ads], [], action_map=None)
    return [(a['start'], a['end'], a['validation']['decision'])
            for a in AdValidator(3600.0, [], splice_veto_enabled=False).validate(merged).ads]


def _beside(stage, start, end):
    """A measured marker of another sponsor next to the hull."""
    ad = {'start': start, 'end': end, 'confidence': 0.95, 'detection_stage': stage,
          'sponsor': 'Other', 'reason': 'Other read', 'category': 'sponsor'}
    if stage == 'text_pattern':
        ad['pattern_id'] = 8
    if stage == 'fingerprint':
        ad.update(pattern_id=9, fingerprint_match_start=start, fingerprint_match_end=end)
    return ad


@pytest.mark.parametrize('placed_is_target', [True, False])
def test_placed_read_folded_with_an_unplaced_hull_is_cut_in_either_order(placed_is_target):
    placed, hull = _beside('text_pattern', 540.0, 590.0), _unplaced_pattern_ad(570.0, 680.0)
    target, other = (placed, hull) if placed_is_target else (hull, placed)
    note_merged_members(target, other)
    target.update(start=540.0, end=680.0)

    result = AdValidator(3600.0, [], splice_veto_enabled=False).validate([target])

    assert [(a['start'], a['end'], a['validation']['decision']) for a in result.ads] == [
        (540.0, 590.0, 'ACCEPT'), (590.0, 680.0, 'REVIEW')]
    placed_member = next(m for m in target['merged_member_spans'] if m['pattern_id'] == 8)
    assert 'pattern_edge_unplaced' not in placed_member


@pytest.mark.parametrize('stage', ['claude', 'text_pattern', 'fingerprint'])
def test_measured_marker_absorbing_an_unplaced_hull_is_cut_only_where_it_measured(stage):
    assert _validated([_beside(stage, 530.0, 568.0), _unplaced_pattern_ad(570.0, 680.0)]) == [
        (530.0, 568.0, 'ACCEPT'), (568.0, 680.0, 'REVIEW')]
    assert _validated([_beside(stage, 540.0, 590.0), _unplaced_pattern_ad(570.0, 680.0)]) == [
        (540.0, 590.0, 'ACCEPT'), (590.0, 680.0, 'REVIEW')]


@pytest.mark.parametrize('defined', [False, True])
def test_duration_estimated_end_is_held_whoever_wrote_the_pattern(defined):
    # An intro match ends at start + avg_duration: a guess, whether a user, the community or
    # the LLM wrote the pattern. The LLM measured the read at 600-640; the rest of the guess
    # is held, not cut.
    d = AdDetector.__new__(AdDetector)
    d.pattern_service = None
    all_ads, regions = [], []
    d._add_pattern_match(
        TextMatch(pattern_id=7, start=600.0, end=690.0, confidence=0.9, match_type='intro',
                  defined=defined, span_estimated=True, text_start=600.0, text_end=606.0),
        'text_pattern', 'intro', all_ads, regions, 'ep1')
    read = {'start': 600.0, 'end': 640.0, 'confidence': 0.95, 'detection_stage': 'claude',
            'reason': 'Acme read', 'category': 'sponsor'}
    merged = d._merge_detection_results([read, *all_ads], [], action_map=None)

    result = AdValidator(3600.0, [], splice_veto_enabled=False).validate(merged)

    assert [(a['start'], a['end'], a['validation']['decision'], a.get('hold_reason'))
            for a in result.ads] == [(600.0, 640.0, 'ACCEPT', None),
                                     (640.0, 690.0, 'REVIEW', HOLD_REASON_ESTIMATED_PATTERN)]


def _estimate(defined, pattern_id=7, sponsor='Acme', start=600.0, end=690.0, text_end=608.0):
    """An intro match's marker: the intro text is measured, the end is start + avg_duration."""
    d = AdDetector.__new__(AdDetector)
    d.pattern_service = None
    ads = []
    d._add_pattern_match(
        TextMatch(pattern_id=pattern_id, start=start, end=end, confidence=0.9, sponsor=sponsor,
                  match_type='intro', defined=defined, span_estimated=True,
                  text_start=start, text_end=text_end),
        'text_pattern', 'intro', ads, [], 'ep1')
    return ads[0]


@pytest.mark.parametrize('defined', [False, True])
def test_estimate_text_does_not_stand_in_for_the_read_measured_behind_it(defined):
    assert _validated([_estimate(defined), _beside('claude', 640.0, 700.0)]) == [
        (600.0, 640.0, 'REVIEW'), (640.0, 700.0, 'ACCEPT')]


@pytest.mark.parametrize('defined', [False, True])
def test_two_estimates_on_one_generic_phrase_cut_nothing(defined):
    # "This episode is brought to you by" matched two sponsors' intros on the same read.
    ads = [_estimate(defined, 7, 'Acme'), _estimate(defined, 8, 'Other')]
    assert {decision for *_, decision in _validated(ads)} == {'REVIEW'}


@pytest.mark.parametrize('defined', [False, True])
def test_estimate_folded_under_a_fingerprint_is_held_past_it(defined):
    assert _validated([_beside('fingerprint', 590.0, 630.0), _estimate(defined)]) == [
        (590.0, 630.0, 'ACCEPT'), (630.0, 690.0, 'REVIEW')]


@pytest.mark.parametrize('defined', [False, True])
def test_estimate_merged_across_a_gap_after_a_read_is_held_past_it(defined):
    # The intro text 2 s after the read is cut with it; the guess past the text is not.
    assert _validated([_beside('claude', 560.0, 598.0), _estimate(defined)]) == [
        (560.0, 608.0, 'ACCEPT'), (608.0, 690.0, 'REVIEW')]


def _probe_segments(timing):
    """30 s segments; the one at 600 s is 25 s of show talk ending in an intro line.

    timing: 'none', 'aligned' (word times on every segment), 'unaligned' (word times whose
    first word is not in the segment's text, so the words do not align), 'intro_only' (word
    times on the intro segment alone) or 'blank' (aligned, plus an untimed empty segment under
    the intro line).
    """
    texts = {570.0: 'show talk about the weather and the game last night',
             600.0: 'more show talk about the game then this episode is brought to you by Acme',
             630.0: 'Other makes the best running shoes for every season',
             660.0: 'visit other dot com and use code show for twenty percent off',
             690.0: 'back to the show and the game last night'}
    segments = []
    for start, text in texts.items():
        seg = {'start': start, 'end': start + 30.0, 'text': text}
        if timing in ('aligned', 'unaligned', 'blank') or (timing == 'intro_only'
                                                             and start == 600.0):
            tokens = text.split()
            step = 30.0 / len(tokens)
            seg['words'] = [{'word': w, 'start': start + i * step, 'end': start + (i + 1) * step}
                            for i, w in enumerate(tokens)]
            if timing == 'unaligned':
                seg['words'][0]['word'] = 'elsewhere'
        segments.append(seg)
    if timing == 'blank':
        segments.insert(2, {'start': 626.0, 'end': 629.0, 'text': ''})
    return segments


def _lone_estimate(start, end, text_start, text_end, defined=False):
    """An intro match: its text is measured, its end is start + avg_duration."""
    d = AdDetector.__new__(AdDetector)
    d.pattern_service = None
    ads = []
    d._add_pattern_match(
        TextMatch(pattern_id=7, start=start, end=end, confidence=0.9, sponsor='Acme',
                  match_type='intro', defined=defined, span_estimated=True,
                  text_start=text_start, text_end=text_end),
        'text_pattern', 'intro', ads, [], 'ep1')
    return ads[0]


SEGMENT_TEXT = ((600.0, 690.0, 600.0, 630.0), [(600.0, 630.0, 'REVIEW'), (630.0, 690.0, 'ACCEPT')])
TIMED_LINE = ((625.0, 715.0, 625.0, 630.0), [(625.0, 690.0, 'ACCEPT'), (690.0, 715.0, 'REVIEW')])


@pytest.mark.parametrize('timing, estimate, expected', [
    # The intro line's segment is all the text bounds can say: 25 s of it is show talk.
    ('none', *SEGMENT_TEXT),
    # Words that do not align leave the matcher the segment's edges, as without word times.
    ('unaligned', *SEGMENT_TEXT),
    # Word times bound the line itself, which joins the read after it. Neither an untimed
    # segment that starts where the line ends nor an empty one under it changes that.
    ('aligned', *TIMED_LINE),
    ('intro_only', *TIMED_LINE),
    ('blank', *TIMED_LINE),
])
@pytest.mark.parametrize('defined', [False, True])
def test_estimate_text_joins_a_measured_cut_only_by_its_timed_words(
        timing, estimate, expected, defined):
    segments = _probe_segments(timing)
    read = {'start': 630.0, 'end': 690.0, 'confidence': 0.95, 'detection_stage': 'claude',
            'sponsor': 'Other', 'reason': 'Other read', 'category': 'sponsor'}
    merged = AdDetector.__new__(AdDetector)._merge_detection_results(
        [_lone_estimate(*estimate, defined=defined), read], segments, action_map=None)
    result = AdValidator(3600.0, segments, splice_veto_enabled=False).validate(merged)
    assert [(a['start'], a['end'], a['validation']['decision']) for a in result.ads] == expected
