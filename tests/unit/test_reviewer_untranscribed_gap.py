"""Reviewer trims stay out of untranscribed audio (a 728.77s-752.55s transcript hole once let the
start move to 752.55s)."""
from tests.app_bootstrap import bootstrap

bootstrap('reviewer_untranscribed_gap_test_')

import pytest

import ad_reviewer
from ad_reviewer import TranscriptIndex
from main_app.pipeline import review
from utils.markers import DAI_PROBE_SPANS
from vad_gap_detector import detect_vad_gaps
from tests.unit.pipeline_test_utils import _run_pipeline
from tests.unit.reviewer_test_utils import _LLMResp, _mock_episode_meta, _resp, _reviewer, _worded



HOLE_SEGMENTS = [
    _worded(700.0, 728.77, 'and that wraps up the listener mail. Great!'),
    _worded(752.55, 800.0, 'And the nicest thing? It works with Acme.'),
    _worded(800.2, 937.8, 'Try Acme free at acme.example today.'),
    _worded(940.5, 1000.0, 'Okay so back to the show.'),
]


def test_index_records_the_hole_and_not_short_pauses():
    assert TranscriptIndex(HOLE_SEGMENTS).gaps == [(728.77, 752.55)]


def _marker():
    return {'start': 728.8, 'end': 939.9, 'confidence': 0.95,
            'detection_stage': 'claude', 'category': 'sponsor', 'sponsor': 'Acme',
            'reason': 'Acme sponsor read'}


def test_reviewer_trim_across_the_hole_is_floored(monkeypatch):
    reviewer = _reviewer()
    monkeypatch.setattr(review, '_build_reviewer', lambda db, detector: reviewer)
    body = '[{"start": 752.5, "end": 937.8, "is_ad": true, "confidence": 0.94}]'
    monkeypatch.setattr('ad_reviewer.call_llm_for_window',
                        lambda **kwargs: (_LLMResp(body), None))
    run = _run_pipeline([_marker()], {'sponsor': 'remove'}, segments=HOLE_SEGMENTS,
                        real_refine_reviewer=True, duration=1200.0)
    assert run['result'] is True
    cuts = run['local_ap'].process_episode.call_args.args[1]
    assert len(cuts) == 1
    assert cuts[0]['start'] == 728.8
    assert cuts[0]['end'] <= 939.9


def test_non_dai_marker_edge_stops_at_the_hole():
    got = _reviewer()._clamp_proposed_bounds(
        _marker(), 752.55, 937.8, 728.8, 939.9, 60, 'show', 'ep1', segments=HOLE_SEGMENTS)
    assert got == (728.8, 937.8)


def test_short_pause_does_not_stop_a_trim():
    segments = [HOLE_SEGMENTS[0], _worded(729.0, 752.0, 'more show talk here today'),
                *HOLE_SEGMENTS[1:]]
    got = _reviewer()._clamp_proposed_bounds(
        _marker(), 752.55, 937.8, 728.8, 939.9, 60, 'show', 'ep1', segments=segments)
    assert got == (752.55, 937.8)


def _dai_marker(**extra):
    marker = {'start': 728.8, 'end': 939.9, 'confidence': 0.95,
              'detection_stage': 'dai_differential', 'category': 'sponsor',
              'dai_core_spans': [{'start': 728.8, 'end': 939.9}],
              DAI_PROBE_SPANS: [{'start': 900.0, 'end': 904.0}]}
    marker.update(extra)
    return marker


def _clamp(marker, start, end, barriers=None, original=(728.8, 939.9), segments=HOLE_SEGMENTS):
    return _reviewer()._clamp_proposed_bounds(
        marker, start, end, *original, 60, 'show', 'ep1',
        segments=segments, hard_barriers=barriers)


def test_gap_rule_floors_a_trim_past_the_dai_core_start():
    assert _clamp(_dai_marker(), 752.55, 939.9) == (728.8, 939.9)


def test_gap_and_dai_clamp_log_one_consistent_line(caplog):
    marker = _dai_marker()
    with caplog.at_level('INFO', logger='ad_reviewer'):
        assert _clamp(marker, 752.55, 939.9) == (728.8, 939.9)
    lines = [r.getMessage() for r in caplog.records if 'Reviewer trim' in r.getMessage()]
    assert len(lines) == 1
    assert 'stopped at untranscribed audio: 752.5-939.9 -> 728.8-939.9' in lines[0]


BARRIER_SEGMENTS = [
    _worded(650.0, 700.0, 'show talk before the break'),
    _worded(720.0, 900.0, 'Try Acme free at acme.example today.'),
    _worded(900.2, 937.8, 'Acme makes great things for you.'),
    _worded(980.0, 1100.0, 'Okay so back to the show.'),
]


@pytest.mark.parametrize('edge', ['start', 'end'])
def test_gap_rule_stops_at_a_keep_between_proposal_and_gap(edge):
    marker = dict(_marker(), start=700.0, end=1000.0)
    if edge == 'start':
        proposal, keep, expected = (752.0, 1000.0), {'start': 725.0, 'end': 730.0}, (730.0, 1000.0)
    else:
        proposal, keep, expected = (700.0, 937.8), {'start': 950.0, 'end': 955.0}, (700.0, 950.0)
    got = _reviewer()._clamp_proposed_bounds(
        marker, *proposal, 700.0, 1000.0, 60, 'show', 'ep1',
        segments=BARRIER_SEGMENTS, hard_barriers=[keep])
    assert got == expected


def test_contradiction_hold_recovered_trim_cannot_cross_the_hole():
    reviewer = _reviewer({'review_max_boundary_shift': '60'})
    reason = ('The ad content ends at 800.0s; the rest is show content, '
              'is not an ad, and must be trimmed off the end')
    reviewer._llm_client.messages_create.side_effect = [
        _resp(f'[{{"start": 728.8, "end": 939.9, "confidence": 0.9, "reason": "{reason}"}}]'),
        _resp('{"ad_start": 752.55, "ad_end": 800.0}'),
    ]
    ad = dict(_marker(), confidence=0.9)
    result = reviewer.review(
        accepted_ads=[ad], resurrection_eligible=[], segments=HOLE_SEGMENTS,
        episode_meta=_mock_episode_meta(), pass_num=1, pass_model='claude-test')
    held = result.held_by_contradiction[0]
    assert held['reviewer_proposed_start'] == 728.8
    assert held['reviewer_proposed_end'] == 800.0


AFFIRMED_TRIM_REASON = (
    'The candidate is a genuine ad break containing one sponsor read for Acme. '
    'The original start of 728.8s '
    'is early: the read begins at 752.55s, so the start is trimmed forward to 752.55s '
    'where the sponsor read starts.'
)


def test_affirmed_trim_recovery_cannot_cross_the_hole():
    reviewer = _reviewer({'review_max_boundary_shift': '60'})
    ad = dict(_marker(), confidence=0.95, vad_gap_extended=True)
    reviewer._llm_client.messages_create.side_effect = [
        _resp(f'[{{"start": 728.8, "end": 939.9, "confidence": 0.95, '
              f'"reason": "{AFFIRMED_TRIM_REASON}"}}]'),
        _resp('{"ad_start": 752.55, "ad_end": 939.9}'),
    ]
    result = reviewer.review(
        accepted_ads=[ad], resurrection_eligible=[], segments=HOLE_SEGMENTS,
        episode_meta=_mock_episode_meta(), pass_num=1, pass_model='claude-test')
    assert reviewer._llm_client.messages_create.call_count == 2
    accepted = result.accepted_after_review[0]
    assert accepted['start'] == 728.8
    assert result.verdicts[0].verdict != 'adjust'


def test_end_cannot_be_trimmed_into_an_untranscribed_tail():
    segments = [_worded(900.0, 990.0, 'Try Acme free at acme.example today.')]
    got = _reviewer()._clamp_proposed_bounds(
        dict(_marker(), start=900.0, end=1000.0), 900.0, 990.0, 900.0, 1000.0, 60,
        'show', 'ep1', segments=segments)
    assert got == (900.0, 1000.0)


@pytest.mark.parametrize('words, original, proposal', [
    # A 4.74 s wordless tail, under the 8 s rule, still holds the end at the file end.
    ((3733.5, 3789.52), (3733.5, 3794.26), (3733.5, 3789.52)),
    # A 4 s wordless head holds the start at 0.
    ((4.0, 30.0), (0.0, 30.0), (4.0, 30.0)),
])
def test_short_wordless_head_or_tail_still_stops_the_trim(words, original, proposal):
    segments = [_worded(*words, 'Try Acme free at acme.example today.')]
    marker = dict(_marker(), start=original[0], end=original[1])
    assert _clamp(marker, *proposal, original=original, segments=segments) == original


PREROLL_SEGMENTS = [
    _worded(0.0, 57.68, 'Try Acme free at acme.example today and save big.'),
    _worded(62.40, 120.0, 'Welcome back to the show everybody.'),
]


def _preroll_clamp(marker):
    return _clamp(marker, 0.0, 57.7, original=(0.0, 60.38), segments=PREROLL_SEGMENTS)


def test_short_gap_at_a_measured_core_edge_stops_the_end_trim():
    marker = _dai_marker(start=0.0, end=60.38, dai_core_spans=[{'start': 0.0, 'end': 60.38}])
    marker[DAI_PROBE_SPANS] = [{'start': 0.5, 'end': 4.5}]
    assert _preroll_clamp(marker) == (0.0, 60.38)


def test_short_gap_at_an_unmeasured_edge_still_trims():
    got = _preroll_clamp(dict(_marker(), start=0.0, end=60.38))
    assert got == (0.0, 57.7)


def test_word_gap_inside_one_segment_is_shown_in_the_prompt():
    words = [{'word': 'Acme', 'start': 100.0, 'end': 100.5},
             {'word': 'deal', 'start': 110.5, 'end': 111.0}]
    segments = [{'start': 100.0, 'end': 111.0, 'text': 'Acme deal', 'words': words}]
    prompt = _reviewer()._build_user_prompt(
        ad={'start': 100.0, 'end': 111.0}, segments=segments,
        episode_meta=_mock_episode_meta(), pool='accepted')
    assert '[100.5-110.5] (gap of 10.0s - no transcript, likely silence, jingle, or unintelligible speech)' in prompt


@pytest.mark.parametrize('proposal, barriers, expected', [
    # Barrier ends at 100.02, before the span's own start: it does not stop the floor.
    (105.0, [{'start': 90.0, 'end': 100.02}], 100.0),
    # A proposal inside (original start, span start] never triggers the silence floor.
    (100.02, [], 100.02),
])
def test_silence_floor_triggers_on_the_span_edge(proposal, barriers, expected):
    marker = {'start': 100.0, 'end': 200.0, 'confidence': 0.95, 'detection_stage': 'claude',
              'silent_absorbed_spans': [{'start': 100.03, 'end': 110.0}]}
    got = _reviewer()._clamp_proposed_bounds(
        marker, proposal, 200.0, 100.0, 200.0, 60, 'show', 'ep1', segments=[],
        hard_barriers=barriers)
    assert got == (expected, 200.0)


def test_gap_notes_tolerate_a_line_without_an_end():
    lines = [{'start': 50.0, 'text': 'no end'},
             {'start': 100.0, 'end': 105.0, 'text': 'one'},
             {'start': 120.0, 'end': 125.0, 'text': 'two'}]
    text = ad_reviewer._timestamped_with_gaps(lines, [(105.0, 120.0)], 100.0, 130.0)
    assert text.split('\n') == [
        '[100.0-105.0] one',
        '[105.0-120.0] (gap of 15.0s - no transcript, likely silence, jingle, or unintelligible speech)',
        '[120.0-125.0] two',
    ]


# ---------- Non-ad evidence releases the wordless-gap hold ----------

from types import SimpleNamespace

from audio_analysis.base import AudioAnalysisResult, AudioSegmentSignal

INTRO_SEGMENTS = [
    _worded(0.0, 37.7, 'welcome to the show everybody it is great to be here.'),
    _worded(55.3, 115.2, 'This episode is brought to you by Acme, try Acme free today.'),
    _worded(118.0, 200.0, 'Okay so back to the show.'),
]
OUTRO_SEGMENTS = [
    _worded(850.0, 899.0, 'show talk before the break comes right here.'),
    _worded(900.0, 982.0, 'This episode is brought to you by Acme, try Acme free today.'),
]


def _cue(start, end, cue_type='show_intro', role='non_ad', confidence=0.95):
    return AudioSegmentSignal(start=start, end=end, signal_type='audio_cue',
                              confidence=confidence,
                              details={'source': 'template', 'role': role, 'cue_type': cue_type})


def _analysis(cues=(), regions=None):
    return SimpleNamespace(
        get_signals_by_type=lambda t: list(cues) if t == 'audio_cue' else [],
        dai_differential={'regions': regions} if regions else None)


def _identical(start, end, corr=0.9):
    return {'kind': 'identical', 'start_s': start, 'end_s': end, 'corr': corr}


def _head_clamp(analysis, segments=INTRO_SEGMENTS):
    marker = dict(_marker(), start=37.7, end=115.2)
    return _reviewer()._clamp_proposed_bounds(
        marker, 55.3, 115.2, 37.7, 115.2, 60, 'show', 'ep1',
        segments=segments, audio_analysis=analysis)


def _tail_clamp(analysis):
    marker = dict(_marker(), start=900.0, end=1000.0)
    return _reviewer()._clamp_proposed_bounds(
        marker, 900.0, 982.0, 900.0, 1000.0, 60, 'show', 'ep1',
        segments=OUTRO_SEGMENTS, audio_analysis=analysis)


def test_show_intro_cue_over_the_head_gap_releases_the_start(caplog):
    with caplog.at_level('INFO', logger='ad_reviewer'):
        assert _head_clamp(_analysis([_cue(37.3, 55.9)])) == (55.3, 115.2)
    assert not [r for r in caplog.records if 'stopped at untranscribed' in r.getMessage()]


def test_head_gap_without_evidence_still_holds_the_start(caplog):
    with caplog.at_level('INFO', logger='ad_reviewer'):
        assert _head_clamp(None) == (37.7, 115.2)
        assert _head_clamp(_analysis()) == (37.7, 115.2)
    assert any('stopped at untranscribed audio' in r.getMessage() for r in caplog.records)


def test_cue_covering_part_of_the_gap_moves_the_start_only_that_far():
    assert _head_clamp(_analysis([_cue(37.3, 45.0)])) == (45.0, 115.2)


@pytest.mark.parametrize('cue', [
    _cue(37.3, 55.9, cue_type='ad_break_boundary', role='boundary'),
    _cue(37.3, 55.9, cue_type='content_transition'),
    _cue(37.3, 55.9, confidence=0.5),
])
def test_cue_that_is_not_a_confident_show_cue_keeps_the_hold(cue):
    assert _head_clamp(_analysis([cue])) == (37.7, 115.2)


def test_identical_differential_region_alone_does_not_release_the_hold():
    # A baked-in ad with a wordless music bed is identical across fetches.
    assert _head_clamp(_analysis(regions=[_identical(0.0, 55.4)])) == (37.7, 115.2)


def test_show_outro_cue_over_the_tail_gap_releases_the_end():
    assert _tail_clamp(_analysis([_cue(981.5, 1000.3, cue_type='show_outro')])) == (900.0, 982.0)


def test_tail_gap_without_evidence_still_holds_the_end():
    assert _tail_clamp(None) == (900.0, 1000.0)


def test_cue_covering_part_of_the_tail_gap_moves_the_end_only_that_far():
    assert _tail_clamp(_analysis([_cue(990.0, 1000.3, cue_type='show_outro')])) == (900.0, 990.0)


def test_show_intro_before_a_differential_ad_stays_out_of_the_cut_end_to_end(caplog):
    segments = [_worded(34.8, 37.68, 'okay lets get into todays story.'),
                _worded(55.28, 68.3, 'This episode is brought to you by Acme, try Acme free today.'),
                _worded(68.3, 120.0, 'Back to the show everybody, thanks for listening today.')]
    ad = {'start': 54.8, 'end': 68.3, 'detection_stage': 'dai_differential', 'confidence': 0.95,
          'category': 'sponsor', 'dai_core_spans': [{'start': 54.8, 'end': 68.3}]}
    cue = _cue(37.3, 55.9)
    detect_vad_gaps(segments, [ad], 120.0, confident_cues=[(cue.start, cue.end)])
    assert ad['start'] == 54.8 and 'vad_gap_extended' not in ad
    with caplog.at_level('INFO', logger='ad_reviewer'):
        got = _reviewer()._clamp_proposed_bounds(
            ad, 55.3, 68.3, 54.8, 68.3, 60, 'show', 'ep1',
            segments=segments, audio_analysis=_analysis([cue]))
    assert got[0] >= 54.8
    assert not [r for r in caplog.records if 'stopped at' in r.getMessage() or 'mismatch' in r.getMessage()]


# ---------- A show cue inside a wordless gap stays out of the cut ----------

# Sign-off ends 181.69 s, the show outro jingle plays 182.81-188.31 s, an ad-break cue
# 189.94-191.90 s, then the sponsor read. The 10.4 s gap once pulled a reviewer start of 189.9
# back to 181.69, cutting the jingle.
OUTRO_GAP_SEGMENTS = [
    _worded(150.0, 181.69, 'thats all for this morning, see you tomorrow.'),
    _worded(192.11, 212.40, 'This episode is brought to you by Acme, try Acme free today.'),
    _worded(213.0, 231.0, 'And now the weather for the rest of the morning.'),
]


def _outro_gap_clamp(cues, proposal=(189.9, 212.4)):
    marker = dict(_marker(), start=177.7, end=212.4)
    return _reviewer()._clamp_proposed_bounds(
        marker, *proposal, 177.7, 212.4, 60, 'show', 'ep1',
        segments=OUTRO_GAP_SEGMENTS, audio_analysis=_analysis(cues))


AD_BREAK_CUE = _cue(189.94, 191.90, cue_type='ad_break_boundary', role='boundary')


def test_reviewer_start_is_not_pulled_back_across_a_show_outro_in_the_gap():
    cues = [_cue(182.81, 188.31, cue_type='show_outro', confidence=0.986), AD_BREAK_CUE]
    assert _outro_gap_clamp(cues) == (188.31, 212.4)


def test_gap_without_a_show_cue_still_holds_the_start():
    assert _outro_gap_clamp([AD_BREAK_CUE]) == (181.69, 212.4)


def test_show_cue_below_the_confidence_floor_still_holds_the_start():
    cues = [_cue(182.81, 188.31, cue_type='show_outro', confidence=0.5), AD_BREAK_CUE]
    assert _outro_gap_clamp(cues) == (181.69, 212.4)


def test_reviewer_end_is_not_pushed_out_across_a_show_intro_in_the_gap():
    segments = [_worded(100.0, 150.0, 'This episode is brought to you by Acme, try Acme free today.'),
                _worded(170.0, 230.0, 'Welcome back to the show everybody.')]
    marker = dict(_marker(), start=100.0, end=200.0)
    got = _reviewer()._clamp_proposed_bounds(
        marker, 100.0, 150.0, 100.0, 200.0, 60, 'show', 'ep1',
        segments=segments, audio_analysis=_analysis([_cue(160.0, 165.0)]))
    assert got == (100.0, 160.0)


def test_show_outro_in_the_gap_stays_out_of_the_final_cut(monkeypatch):
    reviewer = _reviewer()
    monkeypatch.setattr(review, '_build_reviewer', lambda db, detector: reviewer)
    body = '[{"start": 189.9, "end": 212.4, "is_ad": true, "confidence": 0.94}]'
    monkeypatch.setattr('ad_reviewer.call_llm_for_window',
                        lambda **kwargs: (_LLMResp(body), None))
    cues = [_cue(182.81, 188.31, cue_type='show_outro', confidence=0.986), AD_BREAK_CUE]
    run = _run_pipeline([dict(_marker(), start=177.7, end=212.4)], {'sponsor': 'remove'},
                        segments=OUTRO_GAP_SEGMENTS, real_refine_reviewer=True,
                        audio_analysis_result=AudioAnalysisResult(signals=cues), duration=232.0)
    assert run['result'] is True
    cuts = run['local_ap'].process_episode.call_args.args[1]
    assert [(c['start'], c['end']) for c in cuts] == [(188.31, 212.4)]


OUTRO = _cue(182.81, 188.31, cue_type='show_outro', confidence=0.986)


@pytest.mark.parametrize('proposal_start, expected_start', [
    # The hold before the cue crosses no show audio, so it still stops the start.
    (182.0, 181.69),
    # Inside the cue: nothing to hold.
    (185.0, 185.0),
    # Past the cue, or across the whole stretch: the start stops at the cue's end.
    (189.9, 188.31),
    (195.0, 188.31),
])
def test_held_start_stops_at_the_show_cue_it_would_cross(proposal_start, expected_start):
    assert _outro_gap_clamp([OUTRO, AD_BREAK_CUE], (proposal_start, 212.4)) == (expected_start, 212.4)


def test_hold_from_an_earlier_gap_stops_at_a_show_cue_in_a_later_gap():
    segments = [_worded(120.0, 160.0, 'show talk before the break comes right here.'),
                _worded(170.0, 181.69, 'thats all for this morning, see you tomorrow.'),
                *OUTRO_GAP_SEGMENTS[1:]]
    marker = dict(_marker(), start=155.0, end=212.4)
    got = _reviewer()._clamp_proposed_bounds(
        marker, 189.9, 212.4, 155.0, 212.4, 60, 'show', 'ep1',
        segments=segments, audio_analysis=_analysis([OUTRO]))
    assert got == (188.31, 212.4)


def test_show_cue_reaching_past_the_gap_end_releases_the_start():
    assert _outro_gap_clamp([_cue(182.0, 192.08, cue_type='show_outro')]) == (189.9, 212.4)


@pytest.mark.parametrize('proposal_end, expected_end', [
    # Past a cue that only grazes the gap's near edge: the far hold still applies.
    (990.0, 1000.0),
    # An end inside the cue stays there: holding it out would cut the cue.
    (982.0, 982.0),
])
def test_show_cue_grazing_the_near_edge(proposal_end, expected_end):
    marker = dict(_marker(), start=900.0, end=1000.0)
    got = _reviewer()._clamp_proposed_bounds(
        marker, 900.0, proposal_end, 900.0, 1000.0, 60, 'show', 'ep1',
        segments=OUTRO_SEGMENTS, audio_analysis=_analysis([_cue(981.0, 982.06, cue_type='show_outro')]))
    assert got == (900.0, expected_end)


TWO_CUE_SEGMENTS = [_worded(0.0, 100.0, 'show talk before the break comes right here.'),
                    _worded(140.0, 300.0, 'This episode is brought to you by Acme, try Acme free today.')]


@pytest.mark.parametrize('proposal_start, expected_start', [
    # Between the two cues the hold stops at the first cue's end.
    (120.0, 110.0),
    # Past both cues it stops at the last cue's end.
    (139.0, 130.0),
])
def test_gap_with_two_show_cues(proposal_start, expected_start):
    marker = dict(_marker(), start=90.0, end=300.0)
    got = _reviewer()._clamp_proposed_bounds(
        marker, proposal_start, 300.0, 90.0, 300.0, 60, 'show', 'ep1',
        segments=TWO_CUE_SEGMENTS,
        audio_analysis=_analysis([_cue(105.0, 110.0, cue_type='show_outro'),
                                  _cue(125.0, 130.0, cue_type='show_intro')]))
    assert got == (expected_start, 300.0)


def test_recovered_hold_bounds_stop_at_the_show_cue():
    index = TranscriptIndex(OUTRO_GAP_SEGMENTS)
    marker = dict(_marker(), start=177.7, end=212.4)
    assert ad_reviewer._hold_inward_limits(
        marker, 189.9, 212.4, 177.7, 212.4, index, [], _analysis([OUTRO])) == (188.31, 212.4)


def test_show_cue_inside_a_dai_core_is_left_to_the_core_floor():
    # The core floor decides this edge; a cue barrier would flip its transcript support and widen the cut.
    marker = _dai_marker(start=170.0, end=212.4, dai_core_spans=[{'start': 170.0, 'end': 212.4}],
                         transcript_span={'start': 181.69, 'end': 212.4, 'offset_confirmed': True})
    got = _reviewer()._clamp_proposed_bounds(
        marker, 189.9, 212.4, 170.0, 212.4, 60, 'show', 'ep1',
        segments=OUTRO_GAP_SEGMENTS, audio_analysis=_analysis([OUTRO]))
    assert got == (181.69, 212.4)


def test_absorbed_silence_hold_stops_at_the_show_cue():
    # The absorbed silence stays in the audio: holding it in the cut would cut the show cue too.
    marker = dict(_marker(), start=177.7, end=212.4,
                  silent_absorbed_spans=[{'start': 177.7, 'end': 181.0}])
    got = _reviewer()._clamp_proposed_bounds(
        marker, 189.9, 212.4, 177.7, 212.4, 60, 'show', 'ep1',
        segments=OUTRO_GAP_SEGMENTS, audio_analysis=_analysis([OUTRO]))
    assert got == (188.31, 212.4)


def test_recovered_hold_with_absorbed_silence_stops_at_the_show_cue():
    marker = dict(_marker(), start=177.7, end=212.4,
                  silent_absorbed_spans=[{'start': 177.7, 'end': 181.0}])
    assert ad_reviewer._hold_inward_limits(
        marker, 189.9, 212.4, 177.7, 212.4, TranscriptIndex(OUTRO_GAP_SEGMENTS), [],
        _analysis([OUTRO])) == (188.31, 212.4)


BREAK_SEGMENTS = [_worded(90.0, 300.0, 'This episode is brought to you by Acme, try Acme free today.')]


@pytest.mark.parametrize('proposal, cues, expected', [
    # A removable break-start cue holds the start, but not back across a show cue after it.
    ((150.0, 300.0), [_cue(110.0, 112.0, cue_type='ad_break_start', role='start'), _cue(120.0, 125.0)],
     (125.0, 300.0)),
    # A show cue in front of the break cue is no barrier: the start still goes to the break cue.
    ((150.0, 300.0), [_cue(110.0, 112.0, cue_type='ad_break_start', role='start'), _cue(105.0, 108.0)],
     (109.95, 300.0)),
    # End side: a break-end cue behind a show cue does not pull the end across it.
    ((100.0, 250.0), [_cue(288.0, 290.0, cue_type='ad_break_end', role='end'),
                      _cue(270.0, 275.0, cue_type='show_outro')],
     (100.0, 270.0)),
])
def test_boundary_cue_hold_stops_at_a_show_cue(proposal, cues, expected):
    marker = dict(_marker(), start=100.0, end=300.0)
    got = _reviewer()._clamp_proposed_bounds(
        marker, *proposal, 100.0, 300.0, 60, 'show', 'ep1',
        segments=BREAK_SEGMENTS, audio_analysis=_analysis(cues))
    assert got == expected


def test_show_cue_on_a_dai_marker_is_left_to_the_core_floor():
    # The core lies before the cue; a barrier would still flip the core floor and widen the cut.
    words = [{'word': f'w{i}', 'start': 100.0 + 2 * i, 'end': 102.0 + 2 * i} for i in range(25)]
    segments = [_worded(60.0, 98.0, 'show talk before the break comes right here.'),
                {'start': 100.0, 'end': 150.0, 'text': ' '.join(w['word'] for w in words), 'words': words},
                _worded(170.0, 200.0, 'This episode is brought to you by Acme, try Acme free today.')]
    marker = _dai_marker(start=99.0, end=176.0, dai_core_spans=[{'start': 101.0, 'end': 150.0}],
                         **{DAI_PROBE_SPANS: [{'start': 105.0, 'end': 109.0}]})
    got = _reviewer()._clamp_proposed_bounds(
        marker, 170.0, 176.0, 99.0, 176.0, 120, 'show', 'ep1',
        segments=segments, audio_analysis=_analysis([_cue(162.0, 170.0, cue_type='show_outro')]))
    assert got == (102.0, 176.0)
