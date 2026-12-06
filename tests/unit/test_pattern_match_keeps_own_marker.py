"""A pattern match next to a marker of another category keeps its own marker.

The fixture is measured from a real episode: a dynamically inserted pre-roll
(two differential regions ending at 90.84 s, an ad-break cue right after it,
an LLM pre-roll read ending at 91.0 s) is followed by the show's recurring
intro montage, which a user-made fingerprint pattern matches at
92.733-132.229 s (similarity 0.995, coverage 1.0). Both categories resolve to
remove on the feed. Folded together, the intro took the pre-roll's sponsor
label and differential stage and lost its pattern_id and match span.

The wiring tests drive process_transcript, the boundary refinement merges and
the validator, since each of them used to fold the two markers.
"""
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('pattern_match_own_marker_test_')

from ad_detector import AdDetector
from ad_detector.boundaries import (merge_ads_across_short_content_gaps,
                                    merge_same_sponsor_ads)
from ad_validator import AdValidator, Decision
from audio_analysis.base import AudioAnalysisResult, AudioSegmentSignal
from audio_fingerprinter import FingerprintMatch
from main_app.pipeline.detect import _refine_boundaries
from text_pattern_matcher import TextMatch

SEGMENTS = [
    {'start': 0.0, 'end': 91.0, 'text': 'one place for all you need, travel well'},
    {'start': 92.7, 'end': 132.2, 'text': 'theme music and voices from the archive'},
    {'start': 139.1, 'end': 221.8, 'text': 'today we talk about markets'},
    {'start': 221.8, 'end': 361.4, 'text': 'this episode is brought to you by Acme'},
    {'start': 361.4, 'end': 900.0, 'text': 'back to the conversation'},
]
ACTIONS = {'sponsor': 'remove', 'intro': 'remove'}
DAI_REGIONS = [(0.0, 50.42, 0.071), (50.42, 90.84, 0.079)]
INTRO_MATCH = (92.733, 132.229)
PRE_ROLL = {'start': 0.0, 'end': 91.0, 'confidence': 0.98,
            'category': 'sponsor', 'sponsor': 'Acme', 'reason': 'Pre-roll ads'}


def _intro_fingerprint(start=INTRO_MATCH[0], end=INTRO_MATCH[1], similarity=0.995):
    return FingerprintMatch(pattern_id=8, start=start, end=end, confidence=similarity,
                            category='intro', similarity=similarity, coverage=1.0)


def _intro_text_match():
    return TextMatch(pattern_id=3, start=92.7, end=132.2, confidence=0.9,
                     sponsor=None, category='intro', defined=True)


def _analysis(cue):
    analysis = AudioAnalysisResult()
    analysis.signals = [AudioSegmentSignal(
        start=90.98, end=92.68, signal_type='audio_cue', confidence=0.99,
        details={'template_id': 8, 'role': 'boundary', 'source': 'template',
                 'label': 'ad-break boundary'})] if cue else []
    return analysis


def _detect(claude_ads, fingerprints=(), text_matches=(), cue=True, dai=True):
    detector = AdDetector(api_key='test-key')
    detector.db = None
    detector.pattern_service = None
    detector.audio_fingerprinter = type('Fingerprinter', (), {
        'is_available': lambda self: True,
        'find_matches': lambda self, *a, **k: list(fingerprints)})()
    detector.text_pattern_matcher = type('Matcher', (), {
        'find_matches': lambda self, *a, **k: list(text_matches)})()
    differential = {'status': 'ok', 'regions': [
        {'start_s': start, 'end_s': end, 'kind': 'differential', 'corr': corr}
        for start, end, corr in DAI_REGIONS]} if dai else None
    with (patch.object(detector, 'initialize_client'),
          patch.object(detector, '_resolve_segment_action_map', return_value=ACTIONS),
          patch.object(detector, 'detect_ads', return_value={
              'ads': [dict(ad) for ad in claude_ads], 'status': 'success'})):
        result = detector.process_transcript(
            SEGMENTS, podcast_name='Example Podcast', episode_title='Episode',
            slug='example-podcast', episode_id='a1b2c3d4e5f6', audio_path='/episode.mp3',
            audio_analysis=_analysis(cue), dai_differential=differential,
            keep_content=False, action_map=ACTIONS)
    return result['ads']


def _validate(markers, cue=True, max_ad_duration_override=None):
    refined = _refine_boundaries([dict(m) for m in markers], SEGMENTS)
    return AdValidator(900.0, SEGMENTS, splice_veto_enabled=False,
                       max_ad_duration_override=max_ad_duration_override).validate(
        refined, audio_analysis=_analysis(cue).to_dict(), actions_map=ACTIONS).ads


def _cut(ads):
    return [(ad['start'], ad['end'], ad.get('category'), ad.get('pattern_id'))
            for ad in ads if ad['validation']['decision'] == Decision.ACCEPT.value
            and not ad.get('held_for_review')]


def _held(ads):
    return [(ad['start'], ad['end']) for ad in ads if ad.get('held_for_review')]


@pytest.mark.parametrize('cue', [True, False])
def test_an_intro_fingerprint_after_a_dai_pre_roll_is_cut_as_its_own_marker(cue):
    markers = _detect([PRE_ROLL], fingerprints=[_intro_fingerprint()], cue=cue)
    intro = next(m for m in markers if m['start'] == INTRO_MATCH[0])

    assert (intro['detection_stage'], intro['category'], intro['pattern_id']) == (
        'fingerprint', 'intro', 8)
    assert (intro['fingerprint_match_start'], intro['fingerprint_match_end']) == INTRO_MATCH
    assert _cut(_validate(markers, cue)) == [
        (0.0, 91.0, 'sponsor', None), (*INTRO_MATCH, 'intro', 8)]


def test_an_intro_text_pattern_after_a_pre_roll_is_cut_as_its_own_marker():
    markers = _detect([PRE_ROLL], text_matches=[_intro_text_match()])

    assert _cut(_validate(markers)) == [
        (0.0, 91.0, 'sponsor', None), (92.7, 132.2, 'intro', 3)]


def test_a_weak_detection_before_an_intro_pattern_is_judged_on_its_own():
    weak = dict(PRE_ROLL, start=50.0, confidence=0.6)
    ads = _validate(_detect([weak], fingerprints=[_intro_fingerprint()], dai=False))

    assert _cut(ads) == [(*INTRO_MATCH, 'intro', 8)]


def test_a_seam_overlap_still_keeps_the_markers_apart():
    markers = _detect([PRE_ROLL], fingerprints=[_intro_fingerprint(start=90.1)])

    assert _cut(_validate(markers)) == [
        (0.0, 91.0, 'sponsor', None), (90.1, INTRO_MATCH[1], 'intro', 8)]


def test_a_held_differential_keeps_its_hold_and_the_intro_is_cut_on_its_match():
    # The one case that cuts audio the fold used to keep: the filler-gap merge
    # folded the intro into the held differential, so the intro was held too.
    # It is now cut on its own match, as it is when no differential is there.
    ads = _validate(_detect([], fingerprints=[_intro_fingerprint()], cue=False), cue=False)

    assert _held(ads) == [(0.0, 90.84)]
    assert _cut(ads) == [(*INTRO_MATCH, 'intro', 8)]


def test_a_feed_cap_judges_each_piece_on_its_own_length():
    # The fold made one 132 s marker that a 120 s feed cap held. Each piece is
    # now cut on its own evidence, as it is when the other piece is absent.
    markers = _detect([PRE_ROLL], fingerprints=[_intro_fingerprint()], dai=False, cue=False)
    ads = _validate(markers, cue=False, max_ad_duration_override=120.0)

    assert _held(ads) == []
    assert _cut(ads) == [(0.0, 91.0, 'sponsor', None), (*INTRO_MATCH, 'intro', 8)]


def _merge(ads):
    return AdDetector(api_key='test-key')._merge_detection_results(
        ads, segments=SEGMENTS, action_map=ACTIONS)


def _fingerprint_marker(start, end, category='intro'):
    return {'start': start, 'end': end, 'confidence': 0.995, 'category': category,
            'detection_stage': 'fingerprint', 'pattern_id': 8,
            'fingerprint_match_start': start, 'fingerprint_match_end': end}


def _llm_marker(start, end, category='sponsor'):
    return {'start': start, 'end': end, 'confidence': 0.98, 'category': category,
            'detection_stage': 'claude', 'reason': 'Pre-roll ads'}


@pytest.mark.parametrize('pattern_start', [91.0, 90.0, 93.9])
def test_the_detection_merge_keeps_a_touching_pattern_of_another_category_apart(pattern_start):
    merged = _merge([_llm_marker(0.0, 91.0), _fingerprint_marker(pattern_start, 132.0)])

    assert [(m['start'], m['category'], m['detection_stage']) for m in merged] == [
        (0.0, 'sponsor', 'claude'), (pattern_start, 'intro', 'fingerprint')]


@pytest.mark.parametrize('llm, pattern', [
    # Real overlap: both claim the same audio, so they fold into one marker as before.
    ((0.0, 100.0, 'sponsor'), (92.7, 132.0, 'intro')),
    # Same category: one segment, as before.
    ((0.0, 91.0, 'sponsor'), (92.7, 132.0, 'sponsor')),
    # A marker naming no category conflicts with nothing.
    ((0.0, 91.0, None), (92.7, 132.0, 'intro')),
])
def test_the_detection_merge_still_folds_overlaps_and_same_category_neighbours(llm, pattern):
    merged = _merge([_llm_marker(*llm), _fingerprint_marker(*pattern)])

    assert len(merged) == 1


def test_the_boundary_merges_keep_a_pattern_of_another_category_apart():
    # The intro names the pre-roll's sponsor, so both passes would fold it.
    sponsor = dict(_llm_marker(0.0, 91.0), reason='Get it at acme.com today')
    intro = dict(_fingerprint_marker(92.7, 132.0), reason='Pattern #8')
    segments = [{'start': 0.0, 'end': 91.0, 'text': 'Get it at acme.com today'},
                {'start': 92.7, 'end': 132.0, 'text': 'theme music, brought to you by acme.com'}]

    for merge in (merge_ads_across_short_content_gaps, merge_same_sponsor_ads):
        assert [m['category'] for m in merge([dict(sponsor), dict(intro)], segments)] == [
            'sponsor', 'intro']


def test_the_validator_keeps_a_close_pattern_of_another_category_apart():
    ads = AdValidator(900.0, SEGMENTS, splice_veto_enabled=False).validate(
        [_llm_marker(0.0, 88.0), _fingerprint_marker(92.0, 132.0)], actions_map=ACTIONS).ads

    assert [(ad['start'], ad['end'], ad['category']) for ad in ads] == [
        (0.0, 88.0, 'sponsor'), (92.0, 132.0, 'intro')]


def test_a_pattern_before_a_neighbour_of_another_category_is_kept_apart_too():
    intro, sponsor = _fingerprint_marker(92.7, 132.0), _llm_marker(133.0, 200.0)
    segments = [{'start': 92.7, 'end': 132.0, 'text': 'theme music, brought to you by acme.com'},
                {'start': 133.0, 'end': 200.0, 'text': 'Get it at acme.com today'}]

    assert [m['category'] for m in _merge([dict(intro), dict(sponsor)])] == ['intro', 'sponsor']
    for merge in (merge_ads_across_short_content_gaps, merge_same_sponsor_ads):
        assert [m['category'] for m in merge([dict(intro), dict(sponsor)], segments)] == [
            'intro', 'sponsor']
    ads = AdValidator(900.0, SEGMENTS, splice_veto_enabled=False).validate(
        [dict(intro), _llm_marker(136.0, 200.0)], actions_map=ACTIONS).ads
    assert [ad['category'] for ad in ads] == ['intro', 'sponsor']


def test_a_category_outside_the_vocabulary_conflicts_with_nothing():
    ads = AdValidator(900.0, SEGMENTS, splice_veto_enabled=False).validate(
        [_llm_marker(0.0, 88.0, category='pre-roll'), _fingerprint_marker(92.0, 132.0)],
        actions_map=ACTIONS).ads

    assert [(ad['start'], ad['end']) for ad in ads] == [(0.0, 132.0)]
