"""A detection's measured audio past a duration-guessed pattern edge is kept."""
import pytest

from tests.app_bootstrap import bootstrap
bootstrap('estimated_pattern_tail_test_')

from ad_detector import AdDetector
from ad_detector.boundaries import (
    GuessedEdges, estimated_region_edges, get_uncovered_portions,
    guessed_marker_edge, weak_detection_extends_pattern)


def _estimated_end_marker():
    # Intro matched 177.7-184.0; the end is start + avg_duration.
    marker = {'start': 177.7, 'end': 221.3, 'confidence': 0.9,
              'category': 'sponsor', 'detection_stage': 'text_pattern',
              'pattern_id': 6, 'span_estimated': True,
              'text_start': 177.7, 'text_end': 184.0,
              'reason': 'Matched intro'}
    region = {'start': 177.7, 'end': 221.3, 'pattern_id': 6,
              'category': 'sponsor'}
    return marker, region


def _claude(start, end, confidence=0.99):
    return {'start': start, 'end': end, 'confidence': confidence,
            'category': 'sponsor', 'reason': 'Two back-to-back sponsor reads'}


def test_a_short_tail_past_a_guessed_end_is_kept():
    marker, region = _estimated_end_marker()
    claude = _claude(189.9, 231.8)

    edges = estimated_region_edges([region], [marker])
    uncovered = get_uncovered_portions(claude, [region], estimated_edges=edges)

    assert edges == GuessedEdges(ends=[(221.3, 0.0)], starts=[])
    assert [(p['start'], p['end']) for p in uncovered] == [(221.3, 231.8)]
    assert uncovered[0]['confidence'] == 0.99


def test_the_kept_tail_extends_the_merged_marker_to_the_measured_end():
    marker, region = _estimated_end_marker()
    claude = _claude(189.9, 231.8)

    edges = estimated_region_edges([region], [marker])
    portions = get_uncovered_portions(claude, [region], estimated_edges=edges)
    for portion in portions:
        portion['detection_stage'] = 'claude'
    merged = AdDetector.__new__(AdDetector)._merge_detection_results(
        [marker, *portions], action_map=None)

    assert [(m['start'], m['end']) for m in merged] == [(177.7, 231.8)]


def test_without_guessed_edges_the_short_tail_is_dropped_as_before():
    marker, region = _estimated_end_marker()

    assert get_uncovered_portions(_claude(189.9, 231.8), [region]) == []


def test_a_short_tail_past_a_matched_end_is_still_dropped():
    marker, region = _estimated_end_marker()
    marker['text_end'] = 221.3  # outro matched too: the end is measured

    edges = estimated_region_edges([region], [marker])

    assert edges == GuessedEdges([], [])
    assert get_uncovered_portions(_claude(189.9, 231.8), [region],
                                  estimated_edges=edges) == []


def test_a_short_head_before_a_guessed_start_is_kept():
    # Outro matched 250.0-260.0; the start is end - avg_duration.
    marker = {'start': 216.4, 'end': 260.0, 'pattern_id': 7,
              'span_estimated': True, 'text_start': 250.0, 'text_end': 260.0}
    region = {'start': 216.4, 'end': 260.0, 'pattern_id': 7}

    edges = estimated_region_edges([region], [marker])
    uncovered = get_uncovered_portions(_claude(206.0, 258.0), [region],
                                       estimated_edges=edges)

    assert edges == GuessedEdges(ends=[], starts=[(216.4, 0.0)])
    assert [(p['start'], p['end']) for p in uncovered] == [(206.0, 216.4)]


def test_a_gap_after_a_guessed_end_is_kept_and_a_tail_past_a_matched_end_is_not():
    marker, region = _estimated_end_marker()
    second = {'start': 224.0, 'end': 260.0, 'pattern_id': 8}

    edges = estimated_region_edges([region, second], [marker])
    uncovered = get_uncovered_portions(_claude(189.9, 262.0), [region, second],
                                       estimated_edges=edges)

    # 221.3-224.0 starts at the guessed end, so it stays; the 2 s tail past the
    # matched second region does not.
    assert [(p['start'], p['end']) for p in uncovered] == [(221.3, 224.0)]


def test_regions_without_an_estimated_marker_have_no_guessed_edges():
    marker, region = _estimated_end_marker()
    marker['span_estimated'] = False

    assert estimated_region_edges([region, (300.0, 330.0)], [marker]) == GuessedEdges([], [])


def test_a_defined_patterns_guessed_end_yields_only_to_a_confident_detection():
    marker, region = _estimated_end_marker()
    marker['pattern_defined'] = region['pattern_defined'] = True

    edges = estimated_region_edges([region], [marker])

    assert edges == GuessedEdges(ends=[(221.3, 0.9)], starts=[])
    assert get_uncovered_portions(_claude(189.9, 231.8, 0.75), [region],
                                  estimated_edges=edges) == []
    assert [(p['start'], p['end']) for p in get_uncovered_portions(
        _claude(189.9, 231.8, 0.9), [region], estimated_edges=edges)] == [(221.3, 231.8)]


def test_text_recorded_past_the_span_guesses_no_edge():
    marker, region = _estimated_end_marker()
    marker['text_start'], marker['text_end'] = 230.0, 236.0

    assert guessed_marker_edge(marker) is None
    assert estimated_region_edges([region], [marker]) == GuessedEdges([], [])


def test_text_inside_both_edges_guesses_no_edge():
    marker, _ = _estimated_end_marker()
    marker['text_start'], marker['text_end'] = 190.0, 200.0

    assert guessed_marker_edge(marker) is None


def _pattern(start, end):
    return {'start': start, 'end': end, 'confidence': 0.9,
            'detection_stage': 'text_pattern', 'pattern_id': 8,
            'category': 'sponsor', 'reason': 'Pattern #8'}


def _llm(start, end, confidence, end_text=None):
    return {'start': start, 'end': end, 'confidence': confidence,
            'detection_stage': 'claude', 'category': 'sponsor',
            'reason': 'Sponsor read', 'end_text': end_text}


def test_a_weak_detection_past_a_pattern_edge_is_detected_on_either_side():
    pattern = _pattern(100.0, 135.0)

    assert weak_detection_extends_pattern(pattern, _llm(130.0, 142.0, 0.6))
    assert weak_detection_extends_pattern(_llm(95.0, 110.0, 0.6), pattern)
    assert not weak_detection_extends_pattern(pattern, _llm(130.0, 142.0, 0.9))
    assert not weak_detection_extends_pattern(pattern, _llm(110.0, 130.0, 0.6))


def test_the_fold_keeps_a_weak_extension_as_its_own_marker():
    merged = AdDetector.__new__(AdDetector)._merge_detection_results(
        [_pattern(100.0, 135.0), _llm(130.0, 142.0, 0.6)], action_map=None)

    assert [(m['start'], m['end'], m['confidence']) for m in merged] == [
        (100.0, 135.0, 0.9), (130.0, 142.0, 0.6)]


def test_the_fold_carries_the_end_text_of_the_member_that_moves_the_end():
    merged = AdDetector.__new__(AdDetector)._merge_detection_results(
        [_llm(189.9, 212.4, 0.99, 'acme dot com'),
         _llm(212.8, 231.8, 0.83, 'play responsibly')], action_map=None)

    assert [(m['start'], m['end']) for m in merged] == [(189.9, 231.8)]
    assert merged[0]['end_text'] == 'play responsibly'


def test_a_defined_patterns_guessed_start_yields_only_to_a_confident_detection():
    # Outro matched 250.0-260.0; the start is end - avg_duration.
    marker = {'start': 216.4, 'end': 260.0, 'pattern_id': 7, 'pattern_defined': True,
              'span_estimated': True, 'text_start': 250.0, 'text_end': 260.0}
    region = {'start': 216.4, 'end': 260.0, 'pattern_id': 7, 'pattern_defined': True}

    edges = estimated_region_edges([region], [marker])

    assert get_uncovered_portions(_claude(206.0, 258.0, 0.75), [region],
                                  estimated_edges=edges) == []
    assert [(p['start'], p['end']) for p in get_uncovered_portions(
        _claude(206.0, 258.0, 0.9), [region], estimated_edges=edges)] == [(206.0, 216.4)]


def _fingerprint(start, end):
    return {'start': start, 'end': end, 'confidence': 0.95,
            'detection_stage': 'fingerprint', 'pattern_id': 3,
            'category': 'sponsor', 'reason': 'Fingerprint #3'}


def test_a_weak_detection_past_a_fingerprint_edge_stays_its_own_marker():
    merged = AdDetector.__new__(AdDetector)._merge_detection_results(
        [_fingerprint(100.0, 130.0), _llm(125.0, 140.0, 0.6)], action_map=None)

    assert [(m['start'], m['end'], m['detection_stage']) for m in merged] == [
        (100.0, 130.0, 'fingerprint'), (125.0, 140.0, 'claude')]


@pytest.mark.parametrize('pattern, llm', [
    (_pattern(100.0, 135.0), _llm(90.0, 170.0, 0.6)),
    (_fingerprint(100.0, 130.0), _llm(95.0, 160.0, 0.6)),
])
def test_a_weak_detection_containing_a_pattern_is_not_folded_into_it(pattern, llm):
    merged = AdDetector.__new__(AdDetector)._merge_detection_results(
        [pattern, llm], action_map=None)

    by_stage = {m['detection_stage']: m for m in merged}
    assert len(merged) == 2
    assert (by_stage[pattern['detection_stage']]['start'],
            by_stage[pattern['detection_stage']]['end'],
            by_stage[pattern['detection_stage']]['pattern_id']) == (
        pattern['start'], pattern['end'], pattern['pattern_id'])
    assert by_stage['claude']['confidence'] == 0.6
