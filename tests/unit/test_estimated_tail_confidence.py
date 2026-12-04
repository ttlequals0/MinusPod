"""A pattern edge yields only to a confident LLM detection.

Both paths below route a detection's audio past a pattern edge into the
pattern marker, where it is cut on the pattern's confidence. They are driven
through process_transcript and the validator so the wiring is covered too.
"""
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('estimated_tail_confidence_test_')

from ad_detector import AdDetector, WindowResult
from ad_validator import AdValidator, Decision
from text_pattern_matcher import TextMatch

SEGMENTS = [
    {'start': 90.0, 'end': 100.0, 'text': 'and that is the story so far'},
    {'start': 100.0, 'end': 135.0, 'text': 'this episode is brought to you by Acme'},
    {'start': 135.0, 'end': 142.0, 'text': 'and by Globex, play responsibly'},
    {'start': 142.0, 'end': 177.7, 'text': 'back to the conversation'},
    {'start': 177.7, 'end': 184.0, 'text': 'a word from our sponsor Acme'},
    {'start': 184.0, 'end': 231.8, 'text': 'Acme makes widgets, visit acme dot com'},
    {'start': 231.8, 'end': 300.0, 'text': 'back to the conversation'},
]


def _detect(match, claude_ads):
    detector = AdDetector(api_key='test-key')
    detector.db = None
    detector.audio_fingerprinter = None
    detector.pattern_service = None
    detector.text_pattern_matcher = type('Matcher', (), {
        'find_matches': lambda self, *a, **k: [match]})()
    claude_ads = [dict(ad, sponsor='Acme', category='sponsor',
                       reason='Sponsor read') for ad in claude_ads]
    with (patch.object(detector, 'initialize_client'),
          patch.object(detector, '_resolve_segment_action_map', return_value=None),
          patch.object(detector, 'detect_ads', return_value={
              'ads': claude_ads, 'status': 'success'})):
        result = detector.process_transcript(
            SEGMENTS, podcast_name='Example Podcast', episode_title='Episode',
            slug='example-podcast', episode_id='a1b2c3d4e5f6',
            keep_content=False)
    return result['ads']


def _cut_spans(markers):
    return _cut_and_held(markers)[0]


def _cut_and_held(markers):
    result = AdValidator(3600.0, SEGMENTS, splice_veto_enabled=False).validate(markers)
    cut = [(ad['start'], ad['end']) for ad in result.ads
           if ad['validation']['decision'] == Decision.ACCEPT.value
           and not ad.get('held_for_review')]
    held = [(ad['start'], ad['end']) for ad in result.ads if ad.get('held_for_review')]
    return cut, held


def _estimated_end_match(defined):
    # Intro matched 177.7-184.0; the end 221.3 is start + avg_duration.
    return TextMatch(pattern_id=6, start=177.7, end=221.3, confidence=0.9,
                     sponsor='Acme', category='sponsor', defined=defined,
                     span_estimated=True, text_start=177.7, text_end=184.0)


# The defined pattern's guessed span (177.7-221.3) is held like an auto pattern's (the
# estimate hold for user and community patterns), so only what a detection at cut confidence
# measured inside it is cut. The tail past the guessed end (221.3-231.8) is judged on the
# detection's own confidence: below 0.9 it neither joins the marker nor is kept as a remainder.


@pytest.mark.parametrize('confidence', [0.6, 0.75])
def test_a_weak_tail_past_a_defined_patterns_guessed_end_is_not_cut(confidence):
    markers = _detect(_estimated_end_match(defined=True),
                      [{'start': 189.9, 'end': 231.8, 'confidence': confidence}])

    # Folded in, the weak tail would widen the held marker to 231.8.
    assert _cut_and_held(markers) == ([], [(177.7, 221.3)])


def test_a_measured_tail_below_the_bar_is_cut_only_inside_the_guess():
    markers = _detect(_estimated_end_match(defined=True),
                      [{'start': 189.9, 'end': 231.8, 'confidence': 0.89}])

    # The detection measured 189.9-221.3 inside the guess at cut confidence; its tail past
    # the guessed end needs 0.9 and is dropped.
    assert _cut_and_held(markers) == ([(189.9, 221.3)], [(177.7, 189.9)])


def test_a_confident_tail_past_a_defined_patterns_guessed_end_is_cut():
    markers = _detect(_estimated_end_match(defined=True),
                      [{'start': 189.9, 'end': 231.8, 'confidence': 0.95}])

    # The detection's own span is cut, its tail included; the phrase and guess before it,
    # which nothing measured, stay held.
    assert _cut_and_held(markers) == ([(189.9, 231.8)], [(177.7, 189.9)])


def test_a_confident_tail_past_an_auto_patterns_guessed_end_is_cut():
    markers = _detect(_estimated_end_match(defined=False),
                      [{'start': 189.9, 'end': 231.8, 'confidence': 0.99}])

    assert _cut_spans(markers) == [(189.9, 231.8)]


def _matched_end_match(defined):
    return TextMatch(pattern_id=8, start=100.0, end=135.0, confidence=0.9,
                     sponsor='Acme', category='sponsor', defined=defined)


@pytest.mark.parametrize('defined', [False, True])
def test_a_weak_neighbour_straddling_a_matched_pattern_end_is_not_cut(defined):
    markers = _detect(_matched_end_match(defined), [
        {'start': 100.0, 'end': 130.0, 'confidence': 0.95},
        {'start': 130.0, 'end': 142.0, 'confidence': 0.6}])

    assert _cut_spans(markers) == [(100.0, 135.0)]


def test_a_confident_neighbour_straddling_a_matched_pattern_end_is_cut():
    markers = _detect(_matched_end_match(False), [
        {'start': 100.0, 'end': 130.0, 'confidence': 0.95},
        {'start': 130.0, 'end': 142.0, 'confidence': 0.95}])

    assert _cut_spans(markers) == [(100.0, 142.0)]


def _window_pass(results):
    detector = AdDetector(api_key='test-key')
    windows = [{'start': r.window_start, 'end': r.window_end,
                'segments': [{'start': r.window_start + 1.0,
                              'end': r.window_start + 5.0, 'text': 'w'}]}
               for r in results]
    with patch.object(detector, '_run_windows', return_value=results):
        final_ads, *_ = detector._run_detection_pass(
            windows, pass_label='Detection', pass_name='ad_detection_1',
            model='x', system_prompt='x',
            description_section='x', podcast_name='p', episode_title='e',
            audio_analysis=None, progress_callback=None, progress_base=0,
            progress_range=100, slug='s', episode_id='1',
            window_label_prefix='Window', validate_timestamps=False)
    return final_ads


def _window(idx, start, end, ads):
    return WindowResult(window_idx=idx, window_start=start, window_end=end,
                        ads=[dict(ad, category='sponsor', reason='Sponsor read')
                             for ad in ads],
                        raw_response='r', failed=False, last_error=None)


def test_a_detection_pass_keeps_one_windows_touching_ads_apart():
    final = _window_pass([_window(0, 0.0, 60.0, [
        {'start': 10.0, 'end': 30.0, 'confidence': 0.95},
        {'start': 30.0, 'end': 45.0, 'confidence': 0.6}])])

    assert [(ad['start'], ad['end'], ad['confidence']) for ad in final] == [
        (10.0, 30.0, 0.95), (30.0, 45.0, 0.6)]


def test_a_detection_pass_still_merges_one_ad_seen_by_two_windows():
    final = _window_pass([
        _window(0, 0.0, 60.0, [{'start': 40.0, 'end': 57.5, 'confidence': 0.8}]),
        _window(1, 50.0, 110.0, [{'start': 60.0, 'end': 90.0, 'confidence': 0.95}])])

    assert [(ad['start'], ad['end']) for ad in final] == [(40.0, 90.0)]


@pytest.mark.parametrize('llm', [(90.0, 100.0), (88.0, 98.0), (80.0, 125.0)])
def test_a_weak_detection_before_a_pattern_start_leaves_the_marker_a_pattern(llm):
    markers = _detect(_matched_end_match(False),
                      [{'start': llm[0], 'end': llm[1], 'confidence': 0.6}])
    result = AdValidator(3600.0, SEGMENTS, splice_veto_enabled=False).validate(markers)

    assert [(ad['start'], ad['end'], ad['detection_stage'], ad.get('pattern_id'))
            for ad in result.ads] == [(llm[0], 135.0, 'text_pattern', 8)]
