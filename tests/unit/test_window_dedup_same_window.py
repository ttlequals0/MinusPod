"""Window dedup keeps two separate ads that one window reported side by side."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from ad_detector.boundaries import deduplicate_window_ads


def _ad(start, end, confidence=0.9, reason='Sponsor read.'):
    return {'start': start, 'end': end, 'confidence': confidence,
            'reason': reason, 'category': 'sponsor'}


def test_back_to_back_ads_from_one_window_stay_separate():
    first = _ad(189.9, 212.4, 0.99, 'Acme read after the ad-break cue.')
    second = _ad(212.8, 231.8, 0.83, 'Globex quiz with the gambling disclaimer.')

    merged = deduplicate_window_ads([first, second], window_ids=[0, 0])

    assert [(ad['start'], ad['end']) for ad in merged] == [(189.9, 212.4), (212.8, 231.8)]
    assert merged[1]['confidence'] == 0.83
    assert merged[1]['reason'] == 'Globex quiz with the gambling disclaimer.'


def test_touching_ads_from_one_window_stay_separate():
    merged = deduplicate_window_ads([_ad(100.0, 130.0), _ad(130.0, 150.0)],
                                    window_ids=[2, 2])

    assert len(merged) == 2


def test_the_same_ad_seen_by_two_windows_still_merges_across_a_gap():
    tail_of_window_0 = _ad(590.0, 598.0, 0.8)
    window_1 = _ad(600.5, 640.0, 0.95)

    merged = deduplicate_window_ads([tail_of_window_0, window_1], window_ids=[0, 1])

    assert len(merged) == 1
    assert (merged[0]['start'], merged[0]['end']) == (590.0, 640.0)


def test_overlapping_ads_from_one_window_still_merge():
    merged = deduplicate_window_ads([_ad(100.0, 130.0), _ad(125.0, 150.0)],
                                    window_ids=[0, 0])

    assert len(merged) == 1
    assert (merged[0]['start'], merged[0]['end']) == (100.0, 150.0)


def test_a_cross_window_merge_keeps_a_later_neighbour_its_window_split_off():
    window_0 = _ad(100.0, 130.0)
    window_1_same_ad = _ad(101.0, 131.0)
    window_1_next_ad = _ad(132.0, 150.0)

    merged = deduplicate_window_ads(
        [window_0, window_1_same_ad, window_1_next_ad], window_ids=[0, 1, 1])

    assert [(ad['start'], ad['end']) for ad in merged] == [(100.0, 131.0), (132.0, 150.0)]


def test_window_ids_follow_their_ads_through_the_sort():
    later_window_1 = _ad(212.8, 231.8)
    earlier_window_1 = _ad(189.9, 212.4)
    earlier_window_0 = _ad(180.0, 186.0)

    merged = deduplicate_window_ads(
        [later_window_1, earlier_window_0, earlier_window_1], window_ids=[1, 0, 1])

    assert [(ad['start'], ad['end']) for ad in merged] == [(180.0, 212.4), (212.8, 231.8)]


def test_without_window_ids_gapped_neighbours_merge_as_before():
    merged = deduplicate_window_ads([_ad(189.9, 212.4), _ad(212.8, 231.8)])

    assert len(merged) == 1
    assert (merged[0]['start'], merged[0]['end']) == (189.9, 231.8)
