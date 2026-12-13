"""Cross-pass render consolidation regressions."""
from unittest.mock import MagicMock

from tests.app_bootstrap import bootstrap

bootstrap('crosspass_consolidation_test_')

from main_app import processing
from main_app.pipeline import verify
from audio_processor import AudioProcessor
from tests.unit.pass2_test_utils import _spans, drive_verification_pass, gate_passthrough


def _cut(start, end, action='remove', **extra):
    return {'start': start, 'end': end, 'action_applied': action, **extra}


def test_crosspass_plan_joins_touching_and_filler_gap_cuts():
    pass1 = [_cut(100.0, 150.0, replacement_duration=1.0)]
    markers = [_cut(100.0, 150.0)]
    pass2 = [_cut(150.0, 180.0), _cut(185.0, 220.0)]
    plan = verify._crosspass_cut_plan(
        pass1, markers, pass2,
        [{'start': 0.0, 'end': 90.0, 'text': 'content'}], [], 12.0)

    assert [(cut['start'], cut['end']) for cut in plan] == [(100.0, 220.0)]
    assert plan[0]['action_applied'] == 'remove'


def test_crosspass_merge_keeps_the_candidate_edge_protection():
    from ad_detector.silence_boundary_snap import _word_snap_skip
    segs = [{'start': 0.0, 'end': 90.0, 'text': 'content'}]
    pass1 = [_cut(100.0, 150.0, replacement_duration=1.0, edge_splice_anchor=['start', 'end'])]
    candidate = _cut(150.0, 220.0, edge_splice_anchor=['end'], dai_core_spans=[{'start': 160.0, 'end': 220.0}],
                     validation={'user_confirmed': True},
                     transcript_span={'start': 150.0, 'end': 220.0, 'offset_confirmed': True})
    merged = verify._crosspass_cut_plan(pass1, [_cut(100.0, 150.0)], [candidate], segs, [], 12.0)[0]
    assert (merged['start'], merged['end']) == (100.0, 220.0)
    assert merged['validation']['user_confirmed'] is True
    assert merged['dai_core_spans'] == [{'start': 160.0, 'end': 220.0}]
    assert merged['edge_splice_anchor'] == ['end', 'start']
    assert _word_snap_skip(merged, 'end', 220.0, None) == 'user_confirmed'
    plain = verify._crosspass_cut_plan(
        pass1, [_cut(100.0, 150.0)], [_cut(150.0, 220.0)], segs, [], 12.0)[0]
    # The pass-1 end anchor belonged to an edge that is now inside the merged cut.
    assert plain['edge_splice_anchor'] == ['start']


def test_crosspass_merge_carries_candidate_alignment_and_dai_core():
    from ad_detector.silence_boundary_snap import _word_snap_skip
    segs = [{'start': 0.0, 'end': 90.0, 'text': 'content'}]
    candidate = _cut(150.0, 220.0, dai_core_spans=[{'start': 160.0, 'end': 220.0}])
    merged = verify._crosspass_cut_plan(
        [_cut(100.0, 150.0, replacement_duration=1.0)], [_cut(100.0, 150.0)], [candidate],
        segs, [], 12.0)[0]
    assert _word_snap_skip(merged, 'end', 220.0, None) == 'dai_core'
    aligned = _cut(150.0, 220.0, transcript_span={'start': 150.0, 'end': 220.0, 'offset_confirmed': True})
    merged = verify._crosspass_cut_plan(
        [_cut(100.0, 150.0, replacement_duration=1.0)], [_cut(100.0, 150.0)], [aligned],
        segs, [], 12.0)[0]
    assert _word_snap_skip(merged, 'end', 220.0, None) == 'transcript_aligned'


def test_crosspass_plan_joins_overlapping_cuts():
    plan = verify._crosspass_cut_plan(
        [_cut(100.0, 160.0, replacement_duration=1.0)],
        [_cut(100.0, 160.0)], [_cut(150.0, 190.0)],
        [{'start': 0.0, 'end': 90.0, 'text': 'content'}], [], 12.0)

    assert [(cut['start'], cut['end']) for cut in plan] == [(100.0, 190.0)]


def test_crosspass_plan_does_not_cross_protected_or_mixed_action_audio():
    pass1 = [_cut(100.0, 150.0, replacement_duration=1.0)]
    markers = [_cut(100.0, 150.0)]
    pass2 = [_cut(150.0, 180.0)]

    assert verify._crosspass_cut_plan(
        pass1, markers, pass2, [{'start': 0.0, 'end': 90.0, 'text': 'content'}],
        [{'start': 145.0, 'end': 155.0}], 12.0) is None
    assert verify._crosspass_cut_plan(
        pass1, markers, [_cut(150.0, 180.0, 'beep')],
        [{'start': 0.0, 'end': 90.0, 'text': 'content'}], [], 12.0) is None


def test_crosspass_plan_falls_back_for_mixed_overlap_even_with_other_join():
    assert verify._crosspass_cut_plan(
        [_cut(100.0, 150.0, replacement_duration=1.0),
         _cut(300.0, 350.0, replacement_duration=1.0)],
        [_cut(100.0, 150.0), _cut(300.0, 350.0)],
        [_cut(120.0, 180.0, 'beep'), _cut(350.0, 390.0)],
        [{'start': 0.0, 'end': 90.0, 'text': 'content'}], [], 12.0) is None


def test_crosspass_plan_respects_speech_threshold_and_duration_cap():
    pass1 = [_cut(100.0, 150.0, replacement_duration=1.0)]
    markers = [_cut(100.0, 150.0)]
    pass2 = [_cut(160.0, 220.0)]

    assert verify._crosspass_cut_plan(pass1, markers, pass2, [], [], 12.0) is None
    assert verify._crosspass_cut_plan(
        pass1, markers, pass2, [{'start': 150.0, 'end': 160.0, 'text': 'speech'}],
        [], 0.0) is None
    assert verify._crosspass_cut_plan(
        pass1, markers, pass2, [{'start': 150.0, 'end': 160.0, 'text': 'speech'}],
        [], 10.0) is None
    assert verify._crosspass_cut_plan(
        [_cut(0.0, 200.0, replacement_duration=1.0)], [_cut(0.0, 200.0)],
        [_cut(201.0, 320.0)], [{'start': 200.0, 'end': 201.0, 'text': ''}], [], 12.0) is None


def test_touching_cuts_merge_without_transcript_or_enabled_gap_setting():
    pass1 = [_cut(100.0, 150.0, replacement_duration=1.0)]
    markers = [_cut(100.0, 150.0)]
    pass2 = [_cut(150.0, 180.0)]

    assert verify._crosspass_cut_plan(pass1, markers, pass2, [], [], 0.0)
    assert verify._crosspass_cut_plan(pass1, markers, pass2, [], [], 12.0)


def test_crosspass_plan_keeps_reviewer_locked_pass1_edges():
    show = [{'start': 0.0, 'end': 2780.0, 'text': 'content'}]
    end_locked = [_cut(2802.09, 2959.57, reviewer_locked_end=2959.57)]
    assert verify._crosspass_cut_plan(
        [_cut(2802.09, 2959.57, replacement_duration=1.0)], end_locked,
        [_cut(2966.47, 2990.0)], show, [], 12.0) is None

    start_locked = [_cut(2802.09, 2959.57, reviewer_locked_start=2802.09)]
    assert verify._crosspass_cut_plan(
        [_cut(2802.09, 2959.57, replacement_duration=1.0)], start_locked,
        [_cut(2780.0, 2795.0)], show, [], 12.0) is None

    unlocked = verify._crosspass_cut_plan(
        [_cut(2802.09, 2959.57, replacement_duration=1.0)], [_cut(2802.09, 2959.57)],
        [_cut(2790.0, 2800.0), _cut(2966.47, 2990.0)], show, [], 12.0)
    assert [(cut['start'], cut['end']) for cut in unlocked] == [(2790.0, 2990.0)]


def test_crosspass_union_keeps_trusted_pass1_short_cut(monkeypatch):
    plan = verify._crosspass_cut_plan(
        [_cut(105.0, 108.0, replacement_duration=1.0, beep=False)], [],
        [_cut(100.0, 105.0, confidence=0.1)], [], [], 0.0)
    processor = AudioProcessor()
    monkeypatch.setattr(processor, 'get_beep_duration', lambda: 1.0)

    applied = processor.compute_applied_cuts(
        [dict(cut, beep=(cut['action_applied'] == 'beep')) for cut in plan], 300.0)

    assert [(cut['start'], cut['end']) for cut in applied] == [(100.0, 108.0)]


def test_mapped_protection_blocks_processed_merge_and_tail_extension(monkeypatch):
    processor = AudioProcessor()
    monkeypatch.setattr(processor, 'get_beep_duration', lambda: 1.0)
    barrier = verify._protected_ranges_in_processed_audio(
        [{'start': 110.1, 'end': 110.4}], [])
    merged = processor.compute_applied_cuts(
        [_cut(100.0, 110.0), _cut(110.5, 121.0)], 300.0, barrier)
    tail_barrier = verify._protected_ranges_in_processed_audio(
        [{'start': 285.0, 'end': 290.0}], [])
    tail = processor.compute_applied_cuts([_cut(250.0, 280.0)], 300.0, tail_barrier)

    assert [(cut['start'], cut['end']) for cut in merged] == [(100.0, 110.0), (110.5, 121.0)]
    assert [(cut['start'], cut['end']) for cut in tail] == [(250.0, 280.0)]


def test_verification_reviewer_cannot_restore_user_trimmed_audio():
    proposed = _cut(100.0, 290.0, confidence=0.98)

    def reexpand(_ctx, cuts, original, *_args, **_kwargs):
        cuts[0]['start'] = 100.0
        original[0]['start'] = 100.0

    run = drive_verification_pass(
        pairs=[(dict(proposed), dict(proposed))], duration=600.0, gate=gate_passthrough,
        pass2_reviewer=reexpand, trims=[{'start': 100.0, 'end': 101.7}],
        segments=[{'start': 100.0, 'end': 290.0, 'text': 'Sponsor offer'}],
        segment_actions={'sponsor': 'remove'})

    assert _spans(run.rendered['requested']) == [(101.7, 290.0)]
    assert _spans(run.output[1]) == [(101.7, 290.0)]


def test_crosspass_plan_joins_when_pass2_precedes_pass1():
    plan = verify._crosspass_cut_plan(
        [_cut(150.0, 200.0, replacement_duration=1.0)], [_cut(150.0, 200.0)],
        [_cut(100.0, 150.0)], [{'start': 0.0, 'end': 90.0, 'text': 'content'}], [], 12.0)

    assert [(cut['start'], cut['end']) for cut in plan] == [(100.0, 200.0)]


def test_failed_crosspass_rerender_preserves_pass1_output(monkeypatch):
    audio = MagicMock()
    audio.process_episode.return_value = None
    unlink = MagicMock()
    monkeypatch.setattr(processing.os.path, 'exists', lambda path: True)
    monkeypatch.setattr(processing.os, 'unlink', unlink)
    cuts = [_cut(100.0, 200.0)]

    output, applied, ok = verify._rerender_crosspass_from_original(
        'test-feed', 'test-episode', '/tmp/original.mp3', '/tmp/pass1.mp3',
        cuts, audio, [])

    assert (output, applied, ok) == ('/tmp/pass1.mp3', None, False)
    assert cuts == [_cut(100.0, 200.0)]
    unlink.assert_not_called()


def _crosspass_run(render_result):
    audio = MagicMock()
    # Processed length, then the original's twice: the reviewer bound and the rerender.
    audio.get_audio_duration.side_effect = [400.0, 500.0, 500.0]
    audio.process_episode.return_value = render_result
    segments = [{'start': 0.0, 'end': 90.0, 'text': 'show content'}]
    return drive_verification_pass(
        pairs=[(_cut(106.0, 151.0), _cut(205.0, 250.0))],
        cuts=[_cut(100.0, 200.0, replacement_duration=1.0)], audio=audio,
        gate=gate_passthrough, segments=segments, segment_actions={'sponsor': 'remove'},
        original_segments=segments, original_audio_path='/tmp/original-working.mp3',
        pass1_markers=[_cut(100.0, 200.0)])


def test_verification_rerenders_original_and_replaces_cut_authority():
    final_cuts = [_cut(100.0, 250.0, replacement_duration=1.0)]
    run = _crosspass_run(('/tmp/crosspass-final.mp3', final_cuts))

    assert run.audio.process_episode.call_args.args[0] == '/tmp/original-working.mp3'
    assert run.output[4] == '/tmp/crosspass-final.mp3'
    assert run.output[2] == []
    assert run.output[0] == 1
    assert run.cuts == final_cuts


def test_verification_marks_failed_crosspass_rerender_incomplete():
    run = _crosspass_run(None)

    assert run.output[4] == '/tmp/pass1-output.mp3'
    assert run.output[6] is False
    assert run.output[1] == []
    assert run.cuts == [_cut(100.0, 200.0, replacement_duration=1.0)]


def _run_pass2_against_keep(pass1_cuts, finding_proc, finding_orig, *, kept=(),
                            fp_corrections=(), segments=(), **pass_kwargs):
    """Drive _run_verification_pass with gate and reviewer passing through."""
    run = drive_verification_pass(
        pairs=[(finding_proc, finding_orig)], cuts=pass1_cuts, kept=kept, fp=fp_corrections,
        duration=1000.0, gate=gate_passthrough, segment_actions={'sponsor': 'remove'},
        segments=list(segments) or [{'start': 0.0, 'end': 90.0, 'text': 'show content'}],
        original_segments=list(segments), **pass_kwargs)
    return run.output, run.audio


def test_pass2_finding_clipping_a_keep_renders_only_its_outside_tail():
    pass1_cuts = [_cut(100.0, 200.0, replacement_duration=1.0)]
    keep = {'start': 500.0, 'end': 520.0, 'action_applied': 'keep'}
    proc = _cut(420.0, 510.0, confidence=0.95, category='sponsor')
    orig = _cut(519.0, 609.0, confidence=0.95, category='sponsor')

    output, audio = _run_pass2_against_keep(pass1_cuts, proc, orig, kept=[keep])

    requested = audio.process_episode.call_args.args[1]
    assert [(ad['start'], ad['end']) for ad in requested] == [(421.0, 510.0)]
    hard = audio.process_episode.call_args.kwargs['hard_barriers']
    applied = AudioProcessor().compute_applied_cuts(
        requested, 1000.0, hard_barriers=hard)
    # Keep 500-520 sits at processed 401-421.
    assert not [c for c in applied if c['start'] < 421.0 and c['end'] > 401.0]
    assert [(ad['start'], ad['end']) for ad in output[1]] == [(520.0, 609.0)]
    assert not any(m.get('held_for_review') for m in output[3])


def test_crosspass_plan_does_not_bridge_a_keep_between_passes():
    pass1_cuts = [_cut(100.0, 200.0, replacement_duration=1.0)]
    pass1_markers = [_cut(100.0, 200.0)]
    # Keep 200-205 sits at processed 101-106, between the pass-1 cut and the finding.
    keep = {'start': 200.0, 'end': 205.0, 'action_applied': 'keep'}
    proc = _cut(101.0, 150.0, confidence=0.95, category='sponsor')
    orig = _cut(200.0, 249.0, confidence=0.95, category='sponsor')

    output, audio = _run_pass2_against_keep(
        pass1_cuts, proc, orig, kept=[keep],
        original_audio_path='/tmp/original-working.mp3',
        pass1_markers=pass1_markers,
        segments=[{'start': 0.0, 'end': 90.0, 'text': 'show content'}])

    assert audio.process_episode.call_args.args[0] == '/tmp/pass1-output.mp3'
    requested = audio.process_episode.call_args.args[1]
    assert [(ad['start'], ad['end']) for ad in requested] == [(106.0, 150.0)]
    assert [(ad['start'], ad['end']) for ad in output[1]] == [(205.0, 249.0)]


def test_pass2_cut_partly_over_a_false_positive_stops_at_the_correction():
    """Under half inside a user rejection: not dropped, but trimmed at it."""
    proc = _cut(100.0, 190.0, confidence=0.95, category='sponsor')
    orig = _cut(100.0, 190.0, confidence=0.95, category='sponsor')

    output, audio = _run_pass2_against_keep(
        [], proc, orig, fp_corrections=[{'start': 90.0, 'end': 110.0}])

    requested = audio.process_episode.call_args.args[1]
    assert [(ad['start'], ad['end']) for ad in requested] == [(110.0, 190.0)]
    assert [(ad['start'], ad['end']) for ad in output[1]] == [(110.0, 190.0)]


def test_pass2_finding_mostly_over_a_false_positive_is_dropped():
    proc = _cut(100.0, 160.0, confidence=0.95, category='sponsor')
    orig = _cut(100.0, 160.0, confidence=0.95, category='sponsor')

    output, audio = _run_pass2_against_keep(
        [], proc, orig, fp_corrections=[{'start': 90.0, 'end': 140.0}])

    audio.process_episode.assert_not_called()
    assert output[1] == []


def test_applied_cuts_clip_at_hard_barriers_without_extending():
    processor = AudioProcessor()
    applied = processor.compute_applied_cuts(
        [_cut(100.0, 200.0), _cut(240.0, 280.0)], 300.0,
        hard_barriers=[{'start': 150.0, 'end': 160.0},
                       {'start': 230.0, 'end': 250.0},
                       {'start': 285.0, 'end': 290.0}])

    assert [(c['start'], c['end']) for c in applied] == [
        (100.0, 150.0), (160.0, 200.0), (250.0, 280.0)]


def test_applied_cut_inside_a_hard_barrier_is_dropped():
    applied = AudioProcessor().compute_applied_cuts(
        [_cut(100.0, 120.0)], 300.0,
        hard_barriers=[{'start': 90.0, 'end': 130.0}])

    assert applied == []


def test_crosspass_rerender_clips_a_pass1_cut_at_a_false_positive():
    pass1_cuts = [_cut(100.0, 200.0, replacement_duration=1.0),
                  _cut(400.0, 450.0, replacement_duration=1.0)]
    pass1_markers = [_cut(100.0, 200.0), _cut(400.0, 450.0)]
    # Joins the second pass-1 cut, so the whole plan renders from the original.
    proc = _cut(302.0, 332.0, confidence=0.95, category='sponsor')
    orig = _cut(450.0, 480.0, confidence=0.95, category='sponsor')

    _output, audio = _run_pass2_against_keep(
        pass1_cuts, proc, orig, fp_corrections=[{'start': 185.0, 'end': 215.0}],
        original_audio_path='/tmp/original-working.mp3',
        pass1_markers=pass1_markers,
        segments=[{'start': 0.0, 'end': 600.0, 'text': 'show content'}])

    assert audio.process_episode.call_args.args[0] == '/tmp/original-working.mp3'
    hard = audio.process_episode.call_args.kwargs['hard_barriers']
    applied = AudioProcessor().compute_applied_cuts(
        audio.process_episode.call_args.args[1], 1000.0, hard_barriers=hard)
    assert [(c['start'], c['end']) for c in applied] == [(100.0, 185.0), (400.0, 480.0)]


# A show-outro template cue (role non_ad) sits in the wordless gap between a
# pass-1 cut and a pass-2 cut; joining the cuts would remove the show music.
def _show_cue(start, end, conf=0.98, role='non_ad'):
    from audio_analysis.base import AudioSegmentSignal
    return AudioSegmentSignal(
        start=start, end=end, signal_type='audio_cue', confidence=conf,
        details={'source': 'template', 'label': 'outro', 'role': role,
                 'cue_type': 'show_outro', 'template_id': 3})


def _outro_plan(cues, **kwargs):
    return verify._crosspass_cut_plan(
        [_cut(228.0, 232.62, replacement_duration=1.0)], [_cut(228.0, 232.62)],
        [_cut(241.74, 264.04)],
        [{'start': 0.0, 'end': 200.0, 'text': 'content'}], [], 12.0,
        cues=cues, cue_min_confidence=0.8, **kwargs)


def test_crosspass_plan_keeps_show_outro_cue_between_cuts():
    assert _outro_plan([_show_cue(233.08, 238.58)]) is None


def test_crosspass_plan_still_joins_wordless_gap_without_cue():
    plan = _outro_plan([])
    assert [(cut['start'], cut['end']) for cut in plan] == [(228.0, 264.04)]


def test_crosspass_plan_ignores_low_confidence_partial_and_boundary_cues():
    for cue in (_show_cue(233.08, 238.58, conf=0.5),
                _show_cue(233.08, 238.58, role='boundary'),
                _show_cue(229.0, 232.0),
                _show_cue(242.0, 250.0)):
        plan = _outro_plan([cue])
        assert [(c['start'], c['end']) for c in plan] == [(228.0, 264.04)]


def test_crosspass_plan_keeps_show_cue_straddling_a_cut_edge():
    for cue in (_show_cue(230.0, 238.58), _show_cue(238.58, 244.0)):
        assert _outro_plan([cue]) is None


def test_crosspass_plan_keeps_show_cue_covering_gap_and_both_edges():
    assert _outro_plan([_show_cue(230.0, 244.0)]) is None


def test_crosspass_plan_show_cue_blocks_reviewer_locked_gap_too():
    pass1 = [_cut(228.0, 232.62, replacement_duration=1.0, reviewer_locked_end=232.62)]
    plan = verify._crosspass_cut_plan(
        pass1, [dict(pass1[0])], [_cut(241.74, 264.04)],
        [{'start': 0.0, 'end': 200.0, 'text': 'content'}], [], 12.0,
        cues=[_show_cue(233.08, 238.58)], cue_min_confidence=0.8)
    assert plan is None


def test_carry_edge_protection_keeps_start_cue_when_candidate_end_wins():
    current = {'start': 10.0, 'end': 20.0,
               'cue_snap': {'start': {'cue': 'current-start'}, 'end': {'cue': 'current-end'}}}
    candidate = {'start': 18.0, 'end': 40.0,
                 'cue_snap': {'start': {'cue': 'candidate-start'}, 'end': {'cue': 'candidate-end'}}}
    verify._carry_edge_protection(current, candidate)
    assert current['cue_snap'] == {'start': {'cue': 'current-start'}, 'end': {'cue': 'candidate-end'}}


def test_carry_edge_protection_drops_stale_end_cue_when_candidate_has_none():
    current = {'start': 10.0, 'end': 20.0,
               'cue_snap': {'start': {'cue': 'current-start'}, 'end': {'cue': 'current-end'}}}
    candidate = {'start': 18.0, 'end': 40.0, 'cue_snap': {'start': {'cue': 'candidate-start'}}}
    verify._carry_edge_protection(current, candidate)
    assert current['cue_snap'] == {'start': {'cue': 'current-start'}}
