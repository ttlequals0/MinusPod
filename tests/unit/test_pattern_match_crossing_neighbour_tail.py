"""A full fingerprint match that overlaps only the tail of a neighbour of another category keeps its own marker.

The fixture is measured from a real episode: a dynamically inserted pre-roll
differential ran 0-90.05 s, because the ad-break jingle at 88.32-90.02 s lies
inside the differential region, and an LLM pre-roll read sat at 1.04-85.47 s.
The same jingle is the first ~1.7 s of the show's intro, which a user-made
fingerprint pattern matched in full at 88.276-132.096 s. Both categories
resolve to remove. The 1.77 s overlap was more than the 1.0 s seam the merge
tolerated, so the intro folded into the pre-roll marker and lost its stage,
category and pattern_id; the reviewer then trimmed the fold back to the jingle
and the intro stayed in the audio.
"""
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('pattern_match_tail_overlap_test_')

from ad_detector import AdDetector
from ad_reviewer import _skips_reviewer
from audio_analysis.base import AudioAnalysisResult, AudioSegmentSignal
from audio_fingerprinter import FingerprintMatch

SEGMENTS = [
    {'start': 1.04, 'end': 85.47, 'text': 'this episode is brought to you by Acme, visit acme.com'},
    {'start': 90.1, 'end': 132.0, 'text': 'theme music and voices from the archive'},
    {'start': 132.2, 'end': 900.0, 'text': 'today we talk about markets'},
]
REMOVE_INTRO = {'sponsor': 'remove', 'intro': 'remove'}
KEEP_INTRO = {'sponsor': 'remove', 'intro': 'keep'}
DAI_REGION = (0.0, 90.05)
INTRO_MATCH = (88.276, 132.096)
PRE_ROLL = {'start': 1.04, 'end': 85.47, 'confidence': 0.98,
            'category': 'sponsor', 'sponsor': 'Acme', 'reason': 'Pre-roll ads'}
INTRO_PATTERN_ID = 9


def _intro_fingerprint(partial=False):
    return FingerprintMatch(pattern_id=INTRO_PATTERN_ID, start=INTRO_MATCH[0], end=INTRO_MATCH[1],
                            confidence=0.99, category='intro', similarity=0.99,
                            coverage=0.4 if partial else 1.0, partial=partial)


def _analysis():
    analysis = AudioAnalysisResult()
    analysis.signals = [AudioSegmentSignal(
        start=88.32, end=90.02, signal_type='audio_cue', confidence=0.99,
        details={'template_id': 8, 'role': 'boundary', 'source': 'template',
                 'label': 'ad-break boundary'})]
    return analysis


def _detect(actions, fingerprints, llm_ads=(PRE_ROLL,)):
    detector = AdDetector(api_key='test-key')
    detector.db = None
    detector.pattern_service = None
    detector.audio_fingerprinter = type('Fingerprinter', (), {
        'is_available': lambda self: True,
        'find_matches': lambda self, *a, **k: list(fingerprints)})()
    detector.text_pattern_matcher = type('Matcher', (), {
        'find_matches': lambda self, *a, **k: []})()
    differential = {'status': 'ok', 'regions': [
        {'start_s': DAI_REGION[0], 'end_s': DAI_REGION[1], 'kind': 'differential', 'corr': 0.07}]}
    with (patch.object(detector, 'initialize_client'),
          patch.object(detector, '_resolve_segment_action_map', return_value=actions),
          patch.object(detector, 'detect_ads', return_value={
              'ads': [dict(ad) for ad in llm_ads], 'status': 'success'})):
        result = detector.process_transcript(
            SEGMENTS, podcast_name='Example Podcast', episode_title='Episode',
            slug='example-podcast', episode_id='a1b2c3d4e5f6', audio_path='/episode.mp3',
            audio_analysis=_analysis(), dai_differential=differential,
            keep_content=False, action_map=actions)
    return sorted(result['ads'], key=lambda m: m['start'])


def _own_intro_db():
    db = MagicMock()
    db.get_ad_pattern_by_id.return_value = {
        'id': INTRO_PATTERN_ID, 'is_active': 1, 'created_by': 'user', 'category': 'intro'}
    return db


def test_the_intro_keeps_its_own_marker_and_skips_the_reviewer():
    markers = _detect(REMOVE_INTRO, [_intro_fingerprint()])

    assert len(markers) == 2
    pre_roll, intro = markers
    assert (pre_roll['start'], pre_roll['end'], pre_roll['category']) == (0.0, 90.05, 'sponsor')
    assert (intro['start'], intro['end']) == INTRO_MATCH
    assert (intro['detection_stage'], intro['category'], intro['pattern_id']) == (
        'fingerprint', 'intro', INTRO_PATTERN_ID)
    assert _skips_reviewer(intro, _own_intro_db())
    assert not _skips_reviewer(pre_roll, _own_intro_db())


def test_a_kept_intro_is_split_off_as_before():
    markers = _detect(KEEP_INTRO, [_intro_fingerprint()])

    assert [(m['start'], m['end'], m.get('category')) for m in markers] == [
        (0.0, INTRO_MATCH[0], 'sponsor'), (*INTRO_MATCH, 'intro')]


def test_a_partial_match_still_folds_into_the_neighbour():
    markers = _detect(REMOVE_INTRO, [_intro_fingerprint(partial=True)])

    assert [(m['start'], m['end'], m.get('detection_stage')) for m in markers] == [
        (0.0, INTRO_MATCH[1], 'dai_differential')]


def _merge(ads, actions=REMOVE_INTRO):
    return AdDetector(api_key='test-key')._merge_detection_results(
        [dict(ad) for ad in ads], segments=SEGMENTS, action_map=actions)


def _fingerprint_marker(start, end, category='intro', partial=False):
    return {'start': start, 'end': end, 'confidence': 0.99, 'category': category,
            'detection_stage': 'fingerprint', 'pattern_id': INTRO_PATTERN_ID,
            'fingerprint_match_start': start, 'fingerprint_match_end': end,
            'fingerprint_partial': partial}


def _text_pattern_marker(start, end, category='intro', **over):
    return {'start': start, 'end': end, 'confidence': 0.9, 'category': category,
            'detection_stage': 'text_pattern', 'pattern_id': 3, 'span_estimated': False,
            **over}


def _llm_marker(start, end, category='sponsor'):
    return {'start': start, 'end': end, 'confidence': 0.98, 'category': category,
            'detection_stage': 'claude', 'reason': 'Pre-roll ads'}


def test_a_full_fingerprint_match_crossing_the_tail_of_a_neighbour_is_kept_apart():
    merged = _merge([_llm_marker(0.0, 90.05), _fingerprint_marker(88.276, 132.096)])

    assert [(m['start'], m['category'], m['detection_stage']) for m in merged] == [
        (0.0, 'sponsor', 'claude'), (88.276, 'intro', 'fingerprint')]


def test_a_neighbour_crossing_the_tail_of_a_full_fingerprint_match_is_kept_apart():
    merged = _merge([_fingerprint_marker(0.0, 44.0), _llm_marker(42.0, 120.0)])

    assert [(m['start'], m['category']) for m in merged] == [(0.0, 'intro'), (42.0, 'sponsor')]


@pytest.mark.parametrize('llm, pattern', [
    # Mostly inside the neighbour: both claim the same audio, the vote decides.
    ((0.0, 120.0), _fingerprint_marker(88.276, 132.096)),
    # Contained in the neighbour.
    ((0.0, 140.0), _fingerprint_marker(88.276, 132.096)),
    # Same start: the shorter span lies wholly in the other.
    ((88.276, 100.0), _fingerprint_marker(88.276, 132.096)),
    # Same category: one segment, as before.
    ((0.0, 90.05, 'intro'), _fingerprint_marker(88.276, 132.096)),
    # A partial audio match found part of the pattern, not its edges.
    ((0.0, 90.05), _fingerprint_marker(88.276, 132.096, partial=True)),
    # A fingerprint marker that does not say whether it is partial.
    ((0.0, 90.05), {k: v for k, v in _fingerprint_marker(88.276, 132.096).items()
                    if k != 'fingerprint_partial'}),
    # A full text-pattern match: its edges are placed from transcript words,
    # not measured closely enough to tell a tail from the same audio.
    ((0.0, 90.05), _text_pattern_marker(88.0, 131.8)),
    # An estimated text-pattern span measured neither edge.
    ((0.0, 90.05), _text_pattern_marker(88.0, 131.8, span_estimated=True)),
])
def test_overlaps_that_are_not_a_tail_crossing_full_match_still_fold(llm, pattern):
    assert len(_merge([_llm_marker(*llm), pattern])) == 1


# The seconds limit: both spans are long, so only PATTERN_TAIL_OVERLAP_MAX_SECONDS
# (5.0 s) decides. The ratio limit: the overlap stays under 5 s, so only
# PATTERN_TAIL_OVERLAP_MAX_RATIO (0.2 of the shorter span) decides.
@pytest.mark.parametrize('llm, pattern, kept_apart', [
    # 4.99 s of overlap, under a fifth of the 100 s match: a tail.
    ((0.0, 200.0), _fingerprint_marker(195.01, 295.01), True),
    # 5.01 s of overlap: more than a tail, whatever the spans' length.
    ((0.0, 200.0), _fingerprint_marker(194.99, 294.99), False),
    # 1.99 s of overlap on a 10 s match, under its fifth (2.0 s).
    ((0.0, 100.0), _fingerprint_marker(98.01, 108.01), True),
    # 2.01 s of overlap on a 10 s match: more than its fifth.
    ((0.0, 100.0), _fingerprint_marker(97.99, 107.99), False),
    # The neighbour is the shorter span: 1.99 s of its 10 s.
    ((0.0, 10.0), _fingerprint_marker(8.01, 60.0), True),
    # 2.01 s of its 10 s.
    ((0.0, 10.0), _fingerprint_marker(7.99, 60.0), False),
])
def test_the_tail_bound_edges(llm, pattern, kept_apart):
    merged = _merge([_llm_marker(*llm), pattern])

    assert len(merged) == (2 if kept_apart else 1)
