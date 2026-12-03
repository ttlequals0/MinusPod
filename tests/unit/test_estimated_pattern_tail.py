"""A detection's measured audio past a duration-guessed pattern edge is kept."""
from tests.app_bootstrap import bootstrap
bootstrap('estimated_pattern_tail_test_')

from ad_detector import AdDetector
from ad_detector.boundaries import estimated_region_edges, get_uncovered_portions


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

    assert edges == [('end', 221.3)]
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

    assert edges == []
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

    assert edges == [('start', 216.4)]
    assert [(p['start'], p['end']) for p in uncovered] == [(206.0, 216.4)]


def test_a_gap_between_regions_is_filtered_as_before():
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

    assert estimated_region_edges([region, (300.0, 330.0)], [marker]) == []
