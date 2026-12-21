"""Stage 2.6 markers from upstream transcript gaps and their merge-time hold release."""
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from ad_detector import AdDetector, transcript_differential_ads
from ad_validator import AdValidator
from config import HOLD_REASON_TRANSCRIPT_DIFFERENTIAL, is_pending_review
from utils.markers import TRANSCRIPT_SPAN

SPAN = {'start': 100.0, 'end': 160.0, 'words': 150, 'offset_confirmed': False,
        'text_preview': 'this episode is brought to you by'}


def _held_marker(**overrides):
    return transcript_differential_ads([dict(SPAN, **overrides)])[0]


def _claude(start, end, confidence=0.9):
    return {'start': start, 'end': end, 'confidence': confidence,
            'reason': 'Sponsor read for Acme', 'sponsor': 'Acme',
            'detection_stage': 'claude', 'category': 'sponsor'}


def _merge(ads):
    return AdDetector(api_key='test-key')._merge_detection_results(ads)


def test_uncorroborated_span_is_held_with_the_stage_keys():
    ad = _held_marker()
    assert (ad['start'], ad['end']) == (100.0, 160.0)
    assert ad['confidence'] == 0.6
    assert ad['sponsor'] is None
    assert ad['detection_stage'] == 'transcript_differential'
    assert ad['category'] == 'sponsor'
    assert ad['reason'] == 'Upstream transcript omits this span'
    assert ad['held_for_review'] is True
    assert ad['was_cut'] is False
    assert ad['hold_reason'] == HOLD_REASON_TRANSCRIPT_DIFFERENTIAL
    assert ad['transcript_differential_uncorroborated'] is True
    assert ad[TRANSCRIPT_SPAN] == {'start': 100.0, 'end': 160.0, 'words': 150,
                                   'offset_confirmed': False}
    assert is_pending_review(ad) is True


def test_offset_confirmed_raises_confidence_only():
    ad = _held_marker(offset_confirmed=True)
    assert ad['confidence'] == 0.75
    assert ad['held_for_review'] is True
    assert ad[TRANSCRIPT_SPAN]['offset_confirmed'] is True


def test_false_positive_region_excluded_and_empty_inputs():
    assert transcript_differential_ads([SPAN], [(95.0, 165.0)]) == []
    assert transcript_differential_ads(None) == []
    assert transcript_differential_ads([]) == []


def test_merge_releases_hold_on_llm_overlap():
    merged = _merge([_held_marker(), _claude(98.0, 150.0)])
    assert len(merged) == 1
    ad = merged[0]
    assert ad.get('held_for_review') is not True
    assert 'hold_reason' not in ad
    assert 'transcript_differential_uncorroborated' not in ad
    assert ad['detection_stage'] == 'claude'
    assert ad[TRANSCRIPT_SPAN]['start'] == 100.0
    assert ad['category'] == 'sponsor'
    assert (ad['start'], ad['end']) == (98.0, 150.0)
    assert ad['confidence'] == 0.9


def test_merge_releases_hold_when_transcript_marker_sorts_first():
    fp = {'start': 105.0, 'end': 170.0, 'confidence': 0.95, 'reason': 'Fingerprint match',
          'detection_stage': 'fingerprint'}
    merged = _merge([fp, _held_marker()])
    assert len(merged) == 1
    assert merged[0].get('held_for_review') is not True
    assert merged[0]['detection_stage'] == 'fingerprint'
    assert merged[0][TRANSCRIPT_SPAN]['end'] == 160.0


def test_merge_keeps_hold_below_half_of_the_span():
    claude = _claude(140.0, 200.0)
    merged = _merge([_held_marker(), claude])
    assert len(merged) == 2
    held = next(m for m in merged if m['detection_stage'] == 'transcript_differential')
    llm = next(m for m in merged if m['detection_stage'] == 'claude')
    assert held['held_for_review'] is True
    assert held['hold_reason'] == HOLD_REASON_TRANSCRIPT_DIFFERENTIAL
    assert (llm['start'], llm['end']) == (140.0, 200.0)
    assert llm.get('held_for_review') is not True


def test_adjacent_marker_does_not_release():
    merged = _merge([_held_marker(), _claude(161.0, 200.0)])
    assert len(merged) == 2
    assert merged[0]['held_for_review'] is True


def test_held_cross_fetch_marker_is_not_a_releasing_stage():
    dai = {'start': 100.0, 'end': 160.0, 'confidence': 0.95, 'reason': 'Audio differs',
           'detection_stage': 'dai_differential', 'held_for_review': True, 'was_cut': False,
           'hold_reason': 'differential_uncorroborated', 'differential_uncorroborated': True}
    merged = _merge([dai, _held_marker()])
    assert all(m['held_for_review'] for m in merged)
    assert any(m.get('transcript_differential_uncorroborated') for m in merged)


def test_process_transcript_runs_stage_after_cross_fetch():
    detector = AdDetector(api_key='test-key')
    with patch.object(detector, 'initialize_client'), \
         patch.object(detector, 'detect_ads',
                      return_value={'ads': [], 'status': 'success',
                                    'raw_response': '', 'model': 'm'}):
        result = detector.process_transcript(
            [{'start': 0.0, 'end': 300.0, 'text': 'hello'}],
            slug='s', episode_id='e1', skip_patterns=True,
            transcript_spans=[SPAN], keep_content=False)
    assert result['detection_stats']['transcript_differential_matches'] == 1
    ads = result['ads']
    assert len(ads) == 1
    assert ads[0]['detection_stage'] == 'transcript_differential'
    assert ads[0]['held_for_review'] is True


def _pattern(start, end, **fields):
    base = dict(start=start, end=end, confidence=0.95, sponsor=None, pattern_id=1,
                category=None, defined=False, match_type='exact', span_estimated=False,
                text_start=None, text_end=None, absorbed_ids=[])
    return SimpleNamespace(**(base | fields))


def _detect(patterns, llm_ads, action_map=None):
    detector = AdDetector(api_key='test-key')
    detector.text_pattern_matcher = MagicMock()
    detector.text_pattern_matcher.find_matches.return_value = patterns
    with patch.object(detector, 'initialize_client'), \
         patch.object(detector, 'detect_ads',
                      return_value={'ads': llm_ads, 'status': 'success',
                                    'raw_response': '', 'model': 'm'}):
        return detector.process_transcript(
            [{'start': 0.0, 'end': 300.0, 'text': 'hello'}], slug='s', episode_id='e1',
            transcript_spans=[SPAN], keep_content=False, action_map=action_map)['ads']


def test_keep_action_split_leaves_the_gap_remainder_held():
    ads = _detect([_pattern(95.0, 150.0, category='intro')], [],
                  action_map={'intro': 'keep', 'sponsor': 'remove'})
    gaps = [m for m in ads if m['detection_stage'] == 'transcript_differential']
    assert gaps and all(m['held_for_review'] for m in gaps)
    validated = AdValidator(600.0, [], episode_description='',
                            transcript_spans=[SPAN]).validate(gaps).ads
    assert all(a.get('hold_reason') == HOLD_REASON_TRANSCRIPT_DIFFERENTIAL for a in validated)


def test_dropped_estimated_pattern_does_not_widen_a_precise_llm_ad():
    estimated = _pattern(98.0, 165.0, span_estimated=True, text_start=151.0, text_end=157.0)
    claude = dict(_claude(150.0, 158.0, confidence=0.95),
                  word_timed_start=150.0, word_timed_end=158.0)
    ads = _detect([estimated], [claude])
    llm = next(m for m in ads if m['detection_stage'] == 'claude')
    assert (llm['start'], llm['end']) == (150.0, 158.0)
    assert any(m['detection_stage'] == 'transcript_differential' and m['held_for_review']
               for m in ads)


def _gap(start, end):
    return _held_marker(start=start, end=end)


def _text_pattern(start, end):
    return {'start': start, 'end': end, 'confidence': 0.9, 'reason': 'Pattern match',
            'detection_stage': 'text_pattern', 'pattern_id': 7, 'category': 'sponsor'}


def test_gap_before_detection_does_not_widen_start():
    merged = _merge([_gap(1110.0, 1180.0), _text_pattern(1140.0, 1230.0)])
    assert len(merged) == 1
    assert (merged[0]['start'], merged[0]['end']) == (1140.0, 1230.0)


def test_gap_after_detection_start_does_not_widen_end():
    merged = _merge([_gap(1200.0, 1260.0), _text_pattern(1160.0, 1230.0)])
    assert len(merged) == 1
    assert (merged[0]['start'], merged[0]['end']) == (1160.0, 1230.0)


def test_gap_fold_releases_the_hold():
    for gap, det in ((_gap(1110.0, 1180.0), _text_pattern(1140.0, 1230.0)),
                     (_gap(1200.0, 1260.0), _text_pattern(1160.0, 1230.0))):
        merged = _merge([gap, det])
        assert len(merged) == 1
        assert merged[0].get('held_for_review') is not True
        assert 'transcript_differential_uncorroborated' not in merged[0]


def test_dai_differential_marker_still_widens_edges():
    dai = {'start': 1110.0, 'end': 1180.0, 'confidence': 0.95, 'reason': 'Audio differs',
           'detection_stage': 'dai_differential', 'held_for_review': True, 'was_cut': False,
           'hold_reason': 'differential_uncorroborated', 'differential_uncorroborated': True}
    merged = _merge([dai, _text_pattern(1160.0, 1230.0)])
    assert len(merged) == 1
    assert (merged[0]['start'], merged[0]['end']) == (1110.0, 1230.0)


GAP_START, GAP_END = 2943.3, 3108.1
PIECES = [(2954.2, 2980.0), (2981.6, 3013.5), (3014.8, 3042.4), (3042.5, 3108.1)]


def _assert_released(merged):
    assert not any(m.get('held_for_review') or m.get('transcript_differential_uncorroborated')
                   for m in merged)
    assert len(merged) == 1
    assert (merged[0]['start'], merged[0]['end']) == (2954.2, 3108.1)
    assert merged[0]['detection_stage'] == 'claude'


def test_adjacent_llm_pieces_together_release_the_gap():
    ads = [_gap(GAP_START, GAP_END)] + [_claude(s, e, 0.97) for s, e in PIECES]
    _assert_released(_merge(ads))


def test_whole_block_and_pieces_release_the_gap_in_any_order():
    pieces = [_claude(s, e, 0.97) for s, e in PIECES]
    whole = _claude(2954.2, 3108.1, 0.97)
    for ads in ([_gap(GAP_START, GAP_END), *pieces, whole],
                [_gap(GAP_START, GAP_END), whole, *pieces],
                [whole, *pieces, _gap(GAP_START, GAP_END)]):
        _assert_released(_merge(ads))


def test_pieces_covering_under_half_keep_the_gap_held():
    ads = [_gap(GAP_START, GAP_END), _claude(*PIECES[0]), _claude(*PIECES[1])]
    merged = _merge(ads)
    held = [m for m in merged if m['detection_stage'] == 'transcript_differential']
    assert len(held) == 1 and held[0]['held_for_review'] is True
    assert 'claude' not in (held[0].get('merged_stages') or [])


def test_pieces_mostly_outside_the_gap_do_not_add_up():
    ads = [_gap(GAP_START, GAP_END)] + [
        _claude(2900.0, 2960.0), _claude(2961.0, 3000.0 - 20.0), _claude(3070.0, 3200.0)]
    held = [m for m in _merge(ads) if m['detection_stage'] == 'transcript_differential']
    assert len(held) == 1 and held[0]['held_for_review'] is True


def test_other_stages_do_not_release_a_gap_by_union():
    dai = [{'start': s, 'end': e, 'confidence': 0.95, 'reason': 'Audio differs',
            'detection_stage': 'dai_differential'} for s, e in PIECES]
    held = [m for m in _merge([_gap(GAP_START, GAP_END), *dai])
            if m['detection_stage'] == 'transcript_differential']
    assert len(held) == 1 and held[0]['held_for_review'] is True


def test_overlapping_transcript_gap_does_not_release_a_gap():
    merged = _merge([_gap(GAP_START, GAP_END), _gap(2954.2, 3108.1)])
    assert all(m['held_for_review'] for m in merged)


def _dai(start, end):
    return {'start': start, 'end': end, 'confidence': 0.95, 'reason': 'Audio differs',
            'detection_stage': 'dai_differential'}


def _assert_no_stuck_gap(merged):
    for m in merged:
        if m.get('transcript_differential_uncorroborated'):
            assert not set(m.get('merged_stages') or []) - {'transcript_differential'}


def test_dai_regions_over_llm_pieces_still_release_the_gap():
    pieces = [_claude(s, e, 0.97) for s, e in PIECES]
    shapes = {
        'one region over the block': [_dai(2954.0, 3108.1)],
        'a region per ad': [_dai(s - 0.2, e + 0.2) for s, e in PIECES],
        'regions starting before the first ad': [_dai(2944.0, 3050.0), _dai(3050.0, 3108.1)],
        'region and whole block': [_dai(2954.0, 3108.1), _claude(2954.2, 3108.1, 0.97)],
    }
    for name, dai in shapes.items():
        merged = _merge([_gap(GAP_START, GAP_END), *pieces, *dai])
        _assert_no_stuck_gap(merged)
        assert not any(m.get('held_for_review') for m in merged), name
        assert len(merged) == 1, name


def test_dai_region_alone_does_not_release_the_gap():
    merged = _merge([_gap(GAP_START, GAP_END), _dai(2954.0, 3108.1)])
    held = [m for m in merged if m.get('transcript_differential_uncorroborated')]
    assert len(held) == 1 and held[0]['held_for_review'] is True
    _assert_no_stuck_gap(merged)


def test_dai_region_and_small_llm_ad_keep_the_gap_held():
    merged = _merge([_gap(GAP_START, GAP_END), _dai(2954.0, 3108.1), _claude(*PIECES[0])])
    held = [m for m in merged if m.get('transcript_differential_uncorroborated')]
    assert len(held) == 1 and held[0]['held_for_review'] is True
    _assert_no_stuck_gap(merged)


def test_same_sponsor_pass_does_not_fold_a_held_gap_into_a_detection():
    from ad_detector.boundaries import merge_same_sponsor_ads
    segments = [{'start': 2943.3, 'end': 3108.1, 'text': 'Get it at acme.com today'}]
    held = _gap(GAP_START, GAP_END)
    other = dict(_claude(2954.2, 3000.0), reason='Acme read')
    out = merge_same_sponsor_ads([held, other], segments)
    assert len(out) == 2
    assert out[0]['held_for_review'] is True
    assert 'claude' not in (out[0].get('merged_stages') or [])


PREROLL = (0.0, 139.8)
PREROLL_ADS = [(0.1, 30.1), (30.4, 62.2), (62.7, 88.3), (90.0, 131.4)]
ENDBLOCK = (2765.2, 2946.2)
ENDBLOCK_ADS = [(2772.3, 2831.8), (2832.7, 2890.0), (2892.7, 2939.0), (2939.7, 2946.2)]


def _boundary_passes(markers):
    from ad_detector.boundaries import merge_ads_across_short_content_gaps, merge_same_sponsor_ads
    lo, hi = min(m['start'] for m in markers), max(m['end'] for m in markers)
    segments = [{'start': lo, 'end': hi, 'text': 'Get it at acme.com or globex.com today'}]
    out = merge_same_sponsor_ads(markers, segments)
    return merge_ads_across_short_content_gaps(out, segments)


def test_back_to_back_llm_ads_release_gaps_with_and_without_dai_regions():
    for (g_start, g_end), ads in ((PREROLL, PREROLL_ADS), (ENDBLOCK, ENDBLOCK_ADS)):
        llm = [_claude(s, e, 0.96) for s, e in ads]
        dai = [_dai(max(g_start, s - 0.3), e + 0.3) for s, e in ads]
        for extra in ([], dai, [_dai(ads[0][0], ads[-1][1])]):
            merged = _merge([_gap(g_start, g_end), *llm, *extra])
            _assert_no_stuck_gap(merged)
            assert len(merged) == 1, (g_start, extra)
            marker = merged[0]
            assert not marker.get('held_for_review')
            assert not marker.get('transcript_differential_uncorroborated')
            assert marker['start'] <= ads[0][0] + 0.01 and marker['end'] >= ads[-1][1] - 0.01
            after = _boundary_passes(merged)
            assert len(after) == 1 and not after[0].get('held_for_review')


def test_boundary_passes_leave_a_released_gap_one_marker_after_a_dai_merge():
    for (g_start, g_end), ads in ((PREROLL, PREROLL_ADS), (ENDBLOCK, ENDBLOCK_ADS)):
        ads_in = [_gap(g_start, g_end), *[_claude(s, e, 0.96) for s, e in ads],
                  *[_dai(s, e) for s, e in ads]]
        after = _boundary_passes(_merge(ads_in))
        assert len(after) == 1
        assert not after[0].get('held_for_review')
        assert not after[0].get('transcript_differential_uncorroborated')


def _diff_held(ad):
    return dict(ad, held_for_review=True, was_cut=False, hold_reason='differential_uncorroborated',
                differential_uncorroborated=True)


def test_releasing_one_hold_flag_keeps_the_other_hold():
    from ad_detector import _set_hold
    marker = _diff_held(_held_marker())
    marker['hold_reason'] = HOLD_REASON_TRANSCRIPT_DIFFERENTIAL
    _set_hold(marker, 'transcript_differential_uncorroborated', False)
    assert marker['held_for_review'] is True and marker['was_cut'] is False
    assert marker['hold_reason'] == 'differential_uncorroborated'
    _set_hold(marker, 'differential_uncorroborated', False)
    assert not {'held_for_review', 'hold_reason', 'was_cut'} & set(marker)


def test_gap_released_into_a_marker_with_a_differential_hold_keeps_that_hold():
    later = _diff_held(_claude(150.0, 205.0))
    earlier = _diff_held(_claude(90.0, 160.0))
    for ads in ([_gap(100.0, 200.0), later], [earlier, _gap(100.0, 200.0)]):
        merged = _merge(ads)
        assert len(merged) == 1
        assert merged[0]['differential_uncorroborated'] is True
        assert is_pending_review(merged[0]) is True
        assert 'transcript_differential_uncorroborated' not in merged[0]


def test_gap_does_not_fold_into_a_neighbour_that_corroborates_nothing():
    weak = {'start': 101.0, 'end': 102.0, 'confidence': 0.9, 'reason': 'Other language',
            'detection_stage': 'language', 'category': 'sponsor'}
    merged = _merge([_gap(100.0, 200.0), weak, _claude(106.0, 136.0), _claude(165.0, 195.0)])
    weak_out = [m for m in merged if m['detection_stage'] == 'language']
    assert len(weak_out) == 1
    assert (weak_out[0]['start'], weak_out[0]['end']) == (101.0, 102.0)
    assert TRANSCRIPT_SPAN not in weak_out[0]
    assert sorted((m['start'], m['end']) for m in merged if m['detection_stage'] == 'claude') == [
        (106.0, 136.0), (165.0, 195.0)]


def test_released_gap_not_covered_by_its_detections_stays_held():
    weak = {'start': 101.0, 'end': 102.0, 'confidence': 0.9, 'reason': 'Other language',
            'detection_stage': 'language', 'category': 'sponsor'}
    merged = _merge([_gap(100.0, 200.0), weak, _claude(106.0, 136.0), _claude(165.0, 195.0)])
    held = [m for m in merged if m.get('transcript_differential_uncorroborated')]
    assert len(held) == 1 and (held[0]['start'], held[0]['end']) == (100.0, 200.0)
    assert held[0]['held_for_review'] is True


def test_released_gap_covered_by_its_detections_stands_down():
    weak = {'start': 101.0, 'end': 199.0, 'confidence': 0.9, 'reason': 'Other language',
            'detection_stage': 'language', 'category': 'sponsor'}
    merged = _merge([_gap(100.0, 200.0), weak, _claude(110.0, 150.0), _claude(160.0, 195.0)])
    assert not any(m.get('held_for_review') for m in merged)
    assert len(merged) == 1 and merged[0][TRANSCRIPT_SPAN]['start'] == 100.0


def test_released_gap_with_no_qualifying_overlap_stays_held():
    weak = {'start': 101.0, 'end': 102.0, 'confidence': 0.9, 'reason': 'Other language',
            'detection_stage': 'language', 'category': 'sponsor'}
    merged = _merge([_gap(100.0, 200.0), weak])
    held = [m for m in merged if m.get('transcript_differential_uncorroborated')]
    assert len(held) == 1 and (held[0]['start'], held[0]['end']) == (100.0, 200.0)


def test_zero_length_gap_is_not_released():
    gap = _held_marker(start=150.0, end=150.0)
    merged = _merge([gap, _claude(140.0, 160.0)])
    assert any(m.get('transcript_differential_uncorroborated') for m in merged)
