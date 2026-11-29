"""An opening cut inside a longer inserted slot: two ads then untranscribed audio, then the show."""
from tests.app_bootstrap import bootstrap

bootstrap('opening_cut_dai_slot_test_')

import pytest

from ad_detector.boundaries import merge_same_sponsor_ads
from config import HOLD_REASON_REVIEWER_BOUNDARY_CONFLICT
from main_app import processing
from main_app.pipeline import cuts
from main_app.pipeline import review as review_stage
from main_app.pipeline import verify
from main_app.verification_reconciliation import _gate_verification_ads_by_confidence
from tests.unit.pass2_test_utils import _ad, _ctx
from tests.unit.pipeline_test_utils import _run_pipeline
from tests.unit.reviewer_test_utils import REVIEW_PROMPTS, _LLMResp, _build_reviewer, _worded
from ad_reviewer import TranscriptIndex
from audio_analysis.base import AudioAnalysisResult, AudioSegmentSignal
from utils.markers import DAI_PROBE_SPANS

SLOT_END = 120.3
AD_END = 89.8
WELCOME = 101.0

# Ad 1 to 60.0 s, ad 2 to 89.8 s, no transcript to 101.0 s, then ordinary show speech.
SEGMENTS = [
    _worded(0.5, 59.9, 'Acme online therapy, visit acme dot com slash example today'),
    _worded(60.1, 89.8, 'Beta is at beta dot com, by Beta for the ones who get it done'),
    _worded(WELCOME, 130.0, 'Welcome to the show everyone, it is great to be here today'),
]


def _members():
    return [
        {'start': 0.0, 'end': SLOT_END, 'stage': 'dai_differential', 'confidence': 0.95},
        {'start': 0.0, 'end': 60.0, 'stage': 'claude', 'confidence': 0.98,
         'precise_start': True, 'precise_end': True},
        {'start': 60.1, 'end': AD_END, 'stage': 'claude', 'confidence': 0.98,
         'precise_start': True, 'precise_end': True},
    ]


def _slot_marker(**extra):
    marker = {
        'start': 0.0, 'end': SLOT_END, 'confidence': 0.98, 'detection_stage': 'dai_differential',
        'category': 'sponsor', 'sponsor': 'Acme', 'reason': 'Dynamically inserted',
        'merged_distinct_ads': True, 'merged_member_spans': _members(),
        'merged_protected_start': 0.0, 'merged_protected_end': SLOT_END,
        'dai_core_spans': [{'start': 0.0, 'end': SLOT_END}],
        DAI_PROBE_SPANS: [{'start': 0.5, 'end': 4.5}],
    }
    marker.update(extra)
    return marker


def test_pass2_release_keeps_the_protected_member_the_hold_carries(monkeypatch):
    hold = _slot_marker(held_for_review=True, was_cut=False,
                        hold_reason=HOLD_REASON_REVIEWER_BOUNDARY_CONFLICT)
    proc = _ad(0.0, AD_END, 0.98, detection_stage='claude')
    orig = _ad(0.0, AD_END, 0.98, detection_stage='claude')
    *_rest, candidates = _gate_verification_ads_by_confidence(
        [proc], [orig], min_cut_confidence=0.8, pass1_held_markers=[hold],
        segments=SEGMENTS)
    assert [(s['start'], s['end']) for s, _h in candidates] == [(0.0, AD_END)]

    reviewer = _build_reviewer({**REVIEW_PROMPTS, 'review_max_boundary_shift': '120'})
    reviewer._llm_client.messages_create.return_value = _LLMResp(
        '[{"start": 0.0, "end": 59.9, "confidence": 0.9, "reason": "second read is show content"}]')
    monkeypatch.setattr(review_stage, '_ad_review_enabled', lambda db: True)
    monkeypatch.setattr(review_stage, '_build_reviewer', lambda db, det: reviewer)
    monkeypatch.setattr(processing.ad_detector, 'get_verification_model', lambda: 'test-model')
    monkeypatch.setattr(processing.ad_detector, 'get_verification_provider', lambda: None)
    protection = verify.build_protection(
        kept=[], category_kept=[], user_trims=[], fp_corrections=[],
        holds=[hold], pass1_cuts=[])

    released, _pairs = review_stage._review_hold_release_candidates(
        _ctx(), candidates, SEGMENTS, protection, pass1_cuts=[], covered=[])

    assert released == 1
    span = hold['pass2_reviewed_release']
    assert (span['start'], span['end']) == (0.0, AD_END)


SLUG, EPISODE = 'example-podcast', 'a1b2c3d4e5f6'


def _merged_slot(member_end=AD_END, slot_end=SLOT_END, start=0.0, segments=SEGMENTS, **extra):
    slot = {'start': start, 'end': slot_end, 'confidence': 0.95, 'detection_stage': 'dai_differential',
            'reason': 'Dynamically inserted: audio differs across fetches',
            'dai_core_spans': [{'start': start, 'end': slot_end}]}
    llm = {'start': start, 'end': member_end, 'confidence': 0.98, 'detection_stage': 'claude',
           'reason': 'Acme and Beta reads', 'word_timed_start': start, 'word_timed_end': member_end,
           'end_text': 'by Beta for the ones who get it done'}
    [merged] = merge_same_sponsor_ads([slot, llm], segments)
    merged.update(extra)
    return merged


def _capped_end(ad, segments=SEGMENTS, audio_analysis=None):
    cuts._cap_slot_ends_at_resumed_speech(SLUG, EPISODE, [ad], [ad], segments, 0.8, audio_analysis)
    return ad['end']


def _shifted(offset, segments=SEGMENTS):
    return [{**seg, 'start': seg['start'] + offset, 'end': seg['end'] + offset,
             'words': [{**w, 'start': w['start'] + offset, 'end': w['end'] + offset}
                       for w in seg['words']]} for seg in segments]


def _with_tail(text):
    return [*SEGMENTS[:2], _worded(WELCOME, 130.0, text)]


def test_no_reviewer_cut_ends_where_the_show_resumes():
    slot = {'start': 0.0, 'end': SLOT_END, 'confidence': 0.95, 'detection_stage': 'dai_differential',
            'reason': 'Dynamically inserted: audio differs across fetches',
            'dai_core_spans': [{'start': 0.0, 'end': SLOT_END}]}
    llm = {'start': 0.0, 'end': AD_END, 'confidence': 0.98, 'detection_stage': 'claude',
           'reason': 'Acme and Beta reads', 'word_timed_start': 0.0, 'word_timed_end': AD_END,
           'end_text': 'by Beta for the ones who get it done'}

    run = _run_pipeline([slot, llm], {'sponsor': 'remove'}, segments=SEGMENTS,
                        real_refine_reviewer=True, duration=200.0,
                        reviewer_side_effect=lambda ads, all_ads: (ads, all_ads))

    [cut] = run['local_ap'].process_episode.call_args.args[1]
    assert (cut['start'], cut['end']) == (0.0, WELCOME)
    assert cut['dai_core_spans'] == [{'start': 0.0, 'end': WELCOME}]


def test_cap_ends_the_cut_at_the_speech_start_and_clips_the_core():
    ad = _merged_slot()
    assert ad['end'] == SLOT_END
    assert _capped_end(ad) == WELCOME
    assert ad['dai_core_spans'] == [{'start': 0.0, 'end': WELCOME}]
    assert ad['merged_protected_end'] <= WELCOME


def test_cap_is_skipped_when_the_tail_speech_is_ad_language():
    tail = _with_tail('This episode is brought to you by Acme, a sponsor of the show today')
    assert _capped_end(_merged_slot(), tail) == SLOT_END


@pytest.mark.parametrize('text', [
    'Use code SAVE at beta dot com slash example for twenty percent off today',
    'Beta is at beta dot com, and we thank them for supporting the show today',
    'You can find the details at example.com for everyone who is listening',
    'Enter the promo code SAVE at checkout everyone, it is great today',
    'It only costs five dollars a month for everyone who is listening today',
    'Get 20% of the first order for everyone who is listening today',
    'Click the link in the notes for everyone who is listening today',
    'We thank them for supporting the show, it is great to be here today',
])
def test_cap_is_skipped_when_the_tail_still_sells(text):
    assert _capped_end(_merged_slot(), _with_tail(text)) == SLOT_END


@pytest.mark.parametrize('sponsor, text', [
    ('Acme', 'Welcome back everyone, Acme makes it easy to be here today'),
    ('Beta.com', 'Welcome back everyone, we love Beta for being here today'),
])
def test_cap_is_skipped_when_the_tail_names_the_ads_sponsor(sponsor, text):
    assert _capped_end(_merged_slot(sponsor=sponsor), _with_tail(text)) == SLOT_END


def test_cap_is_skipped_when_the_tail_names_a_members_sponsor():
    ad = _merged_slot()
    ad['merged_member_spans'][-1]['sponsor'] = 'Acme'
    assert _capped_end(ad, _with_tail('Welcome back everyone, Acme is here today')) == SLOT_END


def test_cap_applies_when_the_tail_names_the_show_but_no_sponsor():
    ad = _merged_slot(sponsor='Acme')
    tail = _with_tail('Welcome to Example Podcast everyone, it is great to be here today')
    assert _capped_end(ad, tail) == WELCOME


def test_cap_is_skipped_when_a_later_sentence_in_the_slot_has_a_link():
    segments = [*SEGMENTS[:2],
                _worded(WELCOME, 105.0, 'Welcome to the show everyone, it is great to be here'),
                _worded(110.0, 118.0, 'Details are at example dot com for everyone today')]
    assert _capped_end(_merged_slot(), segments) == SLOT_END


def test_cap_is_skipped_when_no_master_marker_matches_the_cut(caplog):
    ad = _merged_slot()
    other = {**ad, 'start': 500.0, 'end': 560.0}
    with caplog.at_level('WARNING', logger='podcast.audio'):
        cuts._cap_slot_ends_at_resumed_speech(SLUG, EPISODE, [ad], [other], SEGMENTS, 0.8)
    assert ad['end'] == SLOT_END and other['end'] == 560.0
    assert 'no master ad matched' in caplog.text


def test_cap_is_skipped_without_transcript_after_the_slot():
    assert _capped_end(_merged_slot(), SEGMENTS[:2]) == SLOT_END


def test_cap_is_skipped_when_the_member_reaches_the_core_end():
    ad = _merged_slot(member_end=SLOT_END)
    assert _capped_end(ad) == SLOT_END


@pytest.mark.parametrize('resume', [91.0, 97.0])
def test_cap_is_skipped_when_the_untranscribed_gap_is_short(resume):
    segments = [*SEGMENTS[:2], _worded(resume, 130.0, 'Welcome to the show everyone, it is great to be here')]
    # Gaps of 1.2 s and 7.2 s sit below UNREVIEWABLE_GAP_SECONDS (8.0 s).
    assert _capped_end(_merged_slot(), segments) == SLOT_END


def test_cap_leaves_a_user_confirmed_span_alone():
    ad = _merged_slot(validation={'user_confirmed': True})
    assert _capped_end(ad) == SLOT_END


def test_cap_leaves_a_held_marker_alone():
    ad = _merged_slot(held_for_review=True, was_cut=False)
    assert _capped_end(ad) == SLOT_END


@pytest.mark.parametrize('verdict', ['confirmed', 'adjust'])
def test_cap_leaves_a_reviewer_verdict_span_alone(verdict):
    assert _capped_end(_merged_slot(reviewer_verdict=verdict)) == SLOT_END


def test_cap_applies_when_the_reviewer_failed_on_the_span():
    assert _capped_end(_merged_slot(reviewer_verdict='failure')) == WELCOME


def test_cap_applies_when_the_reviewer_enabled_left_no_verdict():
    run = _run_pipeline(
        [_merged_slot()], {'sponsor': 'remove'}, segments=SEGMENTS, real_refine_reviewer=True,
        duration=200.0, reviewer_side_effect=lambda ads, all_ads: (ads, all_ads))
    [cut] = run['local_ap'].process_episode.call_args.args[1]
    assert cut['end'] == WELCOME


def _cut_with_sweeps(segments, **kwargs):
    run = _run_pipeline([_merged_slot(segments=segments)], {'sponsor': 'remove'}, segments=segments,
                        real_sweeps=True, duration=200.0, **kwargs)
    [cut] = run['local_ap'].process_episode.call_args.args[1]
    return cut['start'], cut['end']


def test_cap_holds_with_the_reviewer_disabled_and_the_real_sweeps():
    assert _cut_with_sweeps(SEGMENTS) == (0.0, WELCOME)


def test_cap_is_skipped_for_a_sponsor_domain_with_the_reviewer_disabled():
    tail = _with_tail('Beta is at beta dot com, and we thank them for supporting the show today')
    assert _cut_with_sweeps(tail) == (0.0, SLOT_END)


def test_tail_completion_does_not_re_extend_a_capped_end_with_the_reviewer_enabled():
    cut = _cut_with_sweeps(SEGMENTS, real_refine_reviewer=True,
                           reviewer_side_effect=lambda ads, all_ads: (ads, all_ads))
    assert cut == (0.0, WELCOME)


def test_cut_stays_uncapped_when_no_master_matches_in_the_pipeline(monkeypatch):
    find_master = cuts._find_master
    monkeypatch.setattr(cuts, '_find_master', lambda all_ads, ad: (
        None if ad.get('dai_core_spans') and ad['end'] == SLOT_END else find_master(all_ads, ad)))
    assert _cut_with_sweeps(SEGMENTS) == (0.0, SLOT_END)


def test_cap_applies_to_a_slot_that_runs_to_the_last_speech():
    ad = _merged_slot()
    ad['end'] = ad['merged_protected_end'] = ad['dai_core_spans'][0]['end'] = 130.0
    assert _capped_end(ad) == WELCOME


def test_cap_handles_a_mid_episode_slot():
    offset = 600.0
    segments = [_worded(100.0, 500.0, 'Ordinary show talk before the break, not an ad at all'),
                *_shifted(offset)]
    ad = _merged_slot(member_end=AD_END + offset, slot_end=SLOT_END + offset, start=offset,
                      segments=segments)
    assert _capped_end(ad, segments) == WELCOME + offset
    assert ad['start'] == offset


def _spoken(start, end, step=0.3):
    """Ordinary show words every step seconds."""
    count = int((end - start) / step)
    words = [{'word': f'word{i}', 'start': round(start + i * step, 2),
              'end': round(start + (i + 1) * step - 0.02, 2)} for i in range(count)]
    return {'start': start, 'end': words[-1]['end'], 'words': words,
            'text': ' '.join(w['word'] for w in words)}


WORDED = [*SEGMENTS[:2], _spoken(WELCOME, 130.0)]


def _reviewed_end(ad, proposed_end, segments=WORDED, audio_analysis=None):
    reviewer = _build_reviewer({**REVIEW_PROMPTS, 'review_max_boundary_shift': '120'})
    return reviewer._clamp_proposed_bounds(
        ad, 0.0, proposed_end, 0.0, SLOT_END, 120.0, SLUG, EPISODE, segments=segments,
        transcript_units=TranscriptIndex(segments), min_conf=0.8,
        audio_analysis=audio_analysis)[1]


@pytest.mark.parametrize('proposed', [59.9, 89.8, 95.0, 101.0])
def test_reviewer_proposal_ends_the_slot_where_the_show_resumes(proposed):
    assert _reviewed_end(_merged_slot(), proposed) == WELCOME


def test_reviewer_proposal_past_the_resumed_speech_is_left_to_the_word_cap():
    end = _reviewed_end(_merged_slot(), 105.0)
    assert WELCOME < end < SLOT_END


def test_reviewer_confirming_the_slot_end_is_not_capped():
    assert _reviewed_end(_merged_slot(), SLOT_END) == SLOT_END


def test_reviewer_proposal_is_not_capped_when_the_tail_sells():
    tail = [*SEGMENTS[:2], _spoken(WELCOME, 130.0)]
    tail[2]['words'][3]['word'] = 'beta.com'
    tail[2]['text'] = ' '.join(w['word'] for w in tail[2]['words'])
    assert _reviewed_end(_merged_slot(segments=tail), 95.0, tail) == pytest.approx(120.2)


@pytest.mark.parametrize('lock', ['reviewer_locked_end', 'user_confirmed'])
def test_reviewer_proposal_is_not_capped_over_a_locked_or_confirmed_end(lock):
    extra = {'validation': {'user_confirmed': True}} if lock == 'user_confirmed' else {lock: SLOT_END}
    assert _reviewed_end(_merged_slot(**extra), 95.0) > WELCOME


def test_reviewer_proposal_never_ends_before_a_protected_member():
    ad = _merged_slot()
    ad['merged_member_spans'].append({'start': 90.0, 'end': 94.0, 'stage': 'fingerprint',
                                      'confidence': 0.98})
    assert _reviewed_end(ad, 59.9) >= 94.0


def test_reviewer_proposal_dropping_a_member_is_still_held():
    reviewer = _build_reviewer({**REVIEW_PROMPTS, 'review_max_boundary_shift': '120'})
    reviewer._llm_client.messages_create.return_value = _LLMResp(
        '[{"start": 0.0, "end": 60.3, "confidence": 0.9, "reason": "second read is show content"}]')
    ad = _slot_marker()
    result = reviewer.review(
        accepted_ads=[ad], resurrection_eligible=[], segments=WORDED,
        episode_meta={'podcast_name': 'Example Podcast', 'episode_title': 'Episode',
                      'podcast_description': '', 'episode_description': '',
                      'slug': SLUG, 'episode_id': EPISODE, 'podcast_id': 1},
        pass_num=1, pass_model='test-model')
    assert result.accepted_after_review == []
    [held] = result.held_by_boundary_conflict
    assert (held['start'], held['end']) == (0.0, SLOT_END)
    assert (held['reviewer_proposed_start'], held['reviewer_proposed_end']) == (0.0, 60.3)


def _cue(start, end, cue_type='show_intro', role='non_ad', source='template', confidence=0.9):
    return AudioSegmentSignal(start, end, 'audio_cue', confidence,
                              {'cue_type': cue_type, 'role': role, 'source': source})


# (cues, expected end) over the same word-timed fixture, member end 89.8 s, speech from 101.0 s
MUSIC_CASES = {
    'no_cue': ([], WELCOME),
    'show_music_in_gap': ([_cue(92.0, 100.0)], 92.0),
    'show_outro_in_gap': ([_cue(92.0, 100.0, 'show_outro')], 92.0),
    'show_music_from_member_end': ([_cue(AD_END, 100.0)], AD_END),
    'show_music_over_member_end': ([_cue(85.0, 95.0)], AD_END),
    'two_show_cues_use_the_first': ([_cue(97.0, 100.0), _cue(92.0, 95.0)], 92.0),
    'ad_break_cue': ([_cue(92.0, 100.0, 'ad_break_boundary', 'boundary')], WELCOME),
    'spectral_cue': ([_cue(92.0, 100.0, source='spectral')], WELCOME),
    'low_confidence_show_cue': ([_cue(92.0, 100.0, confidence=0.1)], WELCOME),
    'show_music_after_the_speech': ([_cue(102.0, 110.0)], WELCOME),
    'show_music_before_the_member_end': ([_cue(10.0, 20.0)], WELCOME),
}


@pytest.mark.parametrize('case', MUSIC_CASES)
def test_cut_ends_at_show_music_in_the_gap_with_no_reviewer(case):
    cues, expected = MUSIC_CASES[case]
    ad = _merged_slot()
    assert _capped_end(ad, WORDED, AudioAnalysisResult(signals=cues)) == expected
    assert ad['dai_core_spans'] == [{'start': 0.0, 'end': expected}]


@pytest.mark.parametrize('proposed', [59.9, 89.8, 95.0, 101.0])
@pytest.mark.parametrize('case', MUSIC_CASES)
def test_both_paths_end_a_slot_at_the_same_place(case, proposed):
    cues, expected = MUSIC_CASES[case]
    analysis = AudioAnalysisResult(signals=cues)
    capped = _capped_end(_merged_slot(), WORDED, analysis)
    reviewed = _reviewed_end(_merged_slot(), proposed, audio_analysis=analysis)
    assert capped == reviewed == expected
    assert AD_END <= reviewed < SLOT_END


def test_both_paths_leave_a_slot_alone_when_a_sponsor_domain_follows_the_gap():
    tail = [*SEGMENTS[:2], _spoken(WELCOME, 130.0)]
    tail[2]['words'][3]['word'] = 'beta.com'
    tail[2]['text'] = ' '.join(w['word'] for w in tail[2]['words'])
    analysis = AudioAnalysisResult(signals=[_cue(92.0, 100.0)])
    assert _capped_end(_merged_slot(segments=tail), tail, analysis) == SLOT_END
    assert _reviewed_end(_merged_slot(segments=tail), 95.0, tail, analysis) == pytest.approx(120.2)


def test_reviewer_uses_the_feed_cue_confidence_from_the_episode_meta():
    analysis = AudioAnalysisResult(signals=[_cue(92.0, 100.0, confidence=0.7)])
    ad = _merged_slot()
    reviewer = _build_reviewer({**REVIEW_PROMPTS, 'review_max_boundary_shift': '120'})
    ends = [reviewer._clamp_proposed_bounds(
        ad, 0.0, 95.0, 0.0, SLOT_END, 120.0, SLUG, EPISODE, segments=WORDED,
        transcript_units=TranscriptIndex(WORDED), min_conf=0.8, audio_analysis=analysis,
        cue_min_confidence=floor)[1] for floor in (0.6, 0.8)]
    assert ends == [92.0, WELCOME]


def test_pipeline_cut_stops_at_show_music_in_the_gap():
    run = _run_pipeline(
        [_merged_slot(segments=WORDED)], {'sponsor': 'remove'}, segments=WORDED,
        real_refine_reviewer=True, duration=200.0,
        audio_analysis_result=AudioAnalysisResult(signals=[_cue(92.0, 100.0)]),
        reviewer_side_effect=lambda ads, all_ads: (ads, all_ads))
    [cut] = run['local_ap'].process_episode.call_args.args[1]
    assert cut['end'] == 92.0
