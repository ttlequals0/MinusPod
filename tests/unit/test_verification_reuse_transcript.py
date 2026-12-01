"""LLM-only pass 2 maps the saved transcript through cuts instead of
re-transcribing the processed audio (issue #349); the global
verification_reuse_transcript setting extends that path to normal runs."""
import os
import sys
import tempfile
from contextlib import ExitStack
from copy import deepcopy
from unittest.mock import MagicMock, patch

os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='reuse_test_'))
os.environ.setdefault('SECRET_KEY', 'test-secret')

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import main_app.processing as processing
from main_app.pipeline import verify as verify_stage
from main_app.pipeline import finalize as finalize_stage
from main_app.pipeline import common, transcribe, signals, detect, review, cuts, publish
from main_app.pipeline import recut
from verification_pass import VerificationPass, map_timed_segments_through_cuts


def _seg(start, end, text):
    return {'start': start, 'end': end, 'text': text}


def _verifier():
    ad_detector = MagicMock()
    ad_detector.run_verification_detection.return_value = {'ads': []}
    transcriber = MagicMock()
    transcriber.repair_gaps.return_value = ([], [])
    analyzer = MagicMock()
    analysis = MagicMock()
    analysis.signals = []
    analysis.get_signals_by_type.return_value = []
    analyzer.analyze.return_value = analysis
    return VerificationPass(ad_detector=ad_detector, transcriber=transcriber,
                            audio_analyzer=analyzer)


def _kwargs(**over):
    base = dict(
        processed_audio_path='/nonexistent.mp3',
        podcast_name='Show', episode_title='Ep',
        slug='show', episode_id='e1',
    )
    base.update(over)
    return base


def test_llm_only_maps_transcript_without_re_transcribing(monkeypatch):
    # The processed audio contains a beep where each cut was, so the mapped
    # transcript must land on the beeped timeline or pass-2 coordinates
    # drift against the audio it re-examines.
    monkeypatch.setattr('verification_pass.get_replacement_duration', lambda: 2.0)
    v = _verifier()
    original = [
        _seg(0.0, 30.0, 'intro'),
        _seg(100.0, 160.0, 'sponsor read'),    # inside the cut -> dropped
        _seg(200.0, 230.0, 'back to the show'),
    ]
    cuts = [{'start': 95.0, 'end': 165.0}]      # removes 70s over the sponsor seg
    result = v.verify(**_kwargs(
        pass1_cuts=cuts, original_segments=original, reuse_transcript=True))

    # No Whisper pass.
    v.transcriber.transcribe_chunked.assert_not_called()
    # Detector ran on the mapped, post-cut transcript: the cut segment is
    # gone and a later segment shifts left by the 70s cut minus the 2s beep.
    passed = v.ad_detector.run_verification_detection.call_args[0][0]
    texts = [s['text'] for s in passed]
    assert 'sponsor read' not in texts
    assert any(s['text'] == 'back to the show' and abs(s['start'] - 132.0) < 0.1
               for s in passed)
    assert result['status'] == 'clean'


def test_re_transcribes_when_not_llm_only():
    v = _verifier()
    v.transcriber.transcribe_chunked.return_value = [_seg(0.0, 10.0, 'x')]
    v.verify(**_kwargs(
        pass1_cuts=[{'start': 95.0, 'end': 165.0}],
        original_segments=[_seg(0.0, 30.0, 'intro')],
        reuse_transcript=False))
    v.transcriber.transcribe_chunked.assert_called_once()


def test_no_cuts_reuses_transcript_directly_regardless_of_flag():
    v = _verifier()
    original = [_seg(0.0, 30.0, 'intro')]
    v.verify(**_kwargs(
        pass1_cuts=[], original_segments=original, reuse_transcript=False))
    v.transcriber.transcribe_chunked.assert_not_called()
    passed = v.ad_detector.run_verification_detection.call_args[0][0]
    assert [s['text'] for s in passed] == ['intro']


def test_category_kept_detection_is_learned_as_a_miss():
    v = _verifier()
    v.pattern_service = MagicMock()
    v.ad_detector.run_verification_detection.return_value = {
        'ads': [
            {'start': 10.0, 'end': 30.0, 'category': 'self_promo',
             'sponsor': 'Own show'},
            {'start': 40.0, 'end': 70.0, 'category': 'sponsor',
             'sponsor': 'Acme'},
        ],
        'segment_actions': {
            'self_promo': 'keep',
            'sponsor': 'remove',
        },
    }
    original = [_seg(0.0, 90.0, 'intro own show acme sponsor')]

    v.verify(**_kwargs(pass1_cuts=[], original_segments=original))

    learned = v.pattern_service.record_verification_misses.call_args.args[2]
    assert [ad['category'] for ad in learned] == ['self_promo', 'sponsor']


def test_original_mapping_covers_nested_timestamp_metadata(monkeypatch):
    monkeypatch.setattr('verification_pass.get_replacement_duration', lambda: 2.0)
    v = _verifier()
    v.transcriber.transcribe_chunked.return_value = [_seg(0.0, 90.0, 'content')]
    processed = {
        'start': 5.0,
        'end': 42.0,
        'text_start': 25.0,
        'text_end': 42.0,
        'merged_protected_start': 5.0,
        'merged_protected_end': 25.0,
        'merged_member_spans': [
            {'start': 5.0, 'end': 25.0, 'stage': 'text_pattern'},
        ],
        'dai_core_spans': [{'start': 25.0, 'end': 42.0}],
        'tuple_span': (44.0, 52.0),
        'detection_metadata': '{"start": 44.0, "end": 52.0}',
    }
    before = deepcopy(processed)
    v.ad_detector.run_verification_detection.return_value = {'ads': [processed]}
    cuts = [
        {'start': 10.0, 'end': 20.0, 'replacement_duration': 2.0},
        {'start': 40.0, 'end': 60.0, 'replacement_duration': 5.0},
    ]

    result = v.verify(**_kwargs(pass1_cuts=cuts))

    mapped = result['ads'][0]
    assert mapped['start'] == 5.0
    assert mapped['end'] == 65.0
    assert (mapped['text_start'], mapped['text_end']) == (33.0, 65.0)
    assert (mapped['merged_protected_start'],
            mapped['merged_protected_end']) == (5.0, 33.0)
    assert mapped['merged_member_spans'] == [
        {'start': 5.0, 'end': 33.0, 'stage': 'text_pattern'},
    ]
    assert mapped['dai_core_spans'] == [{'start': 33.0, 'end': 65.0}]
    assert mapped['tuple_span'] == (44.0, 52.0)
    assert mapped['detection_metadata'] == '{"start": 44.0, "end": 52.0}'
    assert result['ads_processed'][0] == {**before, 'detection_stage': 'verification'}
    assert processed == {**before, 'detection_stage': 'verification'}
    assert mapped['merged_member_spans'] is not processed['merged_member_spans']


def test_no_cuts_deep_copies_nested_timestamp_metadata():
    v = _verifier()
    v.transcriber.transcribe_chunked.return_value = [_seg(0.0, 30.0, 'content')]
    processed = {
        'start': 5.0,
        'end': 15.0,
        'merged_member_spans': [
            {'start': 6.0, 'end': 14.0, 'stage': 'verification'},
        ],
    }
    v.ad_detector.run_verification_detection.return_value = {'ads': [processed]}

    result = v.verify(**_kwargs(pass1_cuts=[]))

    mapped = result['ads'][0]
    processed_copy = result['ads_processed'][0]
    assert mapped == processed_copy
    assert mapped is not processed_copy
    assert mapped['merged_member_spans'] is not processed_copy['merged_member_spans']
    mapped['merged_member_spans'][0]['start'] = 1.0
    assert processed_copy['merged_member_spans'][0]['start'] == 6.0


def test_pass2_transcription_repairs_skipped_holes(monkeypatch):
    import verification_pass
    monkeypatch.setattr(verification_pass, 'get_feed_language_override', lambda db, slug: None)
    v = _verifier()
    v.transcriber.transcribe_chunked.return_value = [_seg(0.0, 10.0, 'a'), _seg(40.0, 50.0, 'b')]
    hole = dict(_seg(12.0, 30.0, 'recovered'), novad_hole=True)
    v.transcriber.repair_gaps.return_value = ([hole], [])
    segments = v._transcribe_verification('/processed.mp3', slug='show')
    assert [s['text'] for s in segments] == ['a', 'recovered', 'b']
    args = v.transcriber.repair_gaps.call_args.args
    assert args[0] == '/processed.mp3' and args[2] == 8.0


# --- Global setting wiring: verification_reuse_transcript -> reuse_transcript ---

SEGMENTS = [{'start': 0.0, 'end': 5.0, 'text': 'hello'},
            {'start': 5.0, 'end': 10.0, 'text': 'world'}]


def _run_pipeline(verification_reuse_transcript):
    """Drive process_episode's pass-1 flow with the stages around the
    verification call mocked, the way test_skip_second_pass does."""
    podcast_row = {'id': 1, 'slug': 'reuse-feed', 'description': None,
                   'tags': None, 'dai_platform': None,
                   'passthrough_enabled': None, 'skip_ad_detection': None,
                   'skip_second_pass': None}
    with ExitStack() as stack:
        p = lambda *a, **k: stack.enter_context(patch.object(*a, **k))
        db = p(processing, 'db')
        p(processing, 'status_service')
        storage = p(processing, 'storage')
        audio_processor = p(processing, 'audio_processor')
        p(processing.ad_detector, 'get_model', return_value='test-model')
        p(processing.ad_detector, 'get_verification_model', return_value='test-model')
        p(processing, 'start_episode_token_tracking')
        p(processing, 'get_available_memory_gb', return_value=None)
        p(finalize_stage, 'get_available_memory_gb', return_value=None)
        p(common, 'get_min_cut_confidence', return_value=0.8)
        p(transcribe, '_download_and_transcribe',
          return_value=('/tmp/reuse.mp3', SEGMENTS))
        p(signals, '_run_differential_fetch', return_value=None)
        p(signals, '_run_audio_analysis', return_value=None)
        p(processing, 'load_positional_prior', return_value=None)
        p(detect, '_detect_ads_first_pass', return_value=([], 0, None))
        p(detect, '_refine_and_validate', return_value=([], []))
        p(review, '_run_ad_reviewer', return_value=([], []))
        p(cuts, '_snap_terminal_starts', return_value=[])
        p(cuts, '_complete_cut_tails', return_value=[])
        local_ap_cls = p(processing, 'AudioProcessor')
        p(recut, 'AudioProcessor', new=local_ap_cls)
        verify = p(verify_stage, '_run_verification_pass',
                   return_value=(0, [], [], [], '/tmp/cut.mp3', 0, True, 0))
        p(publish, '_generate_assets')
        p(finalize_stage, '_finalize_episode')
        p(processing.shutil, 'move')
        p(processing.os, 'unlink')
        p(processing.os.path, 'exists', return_value=False)

        db.get_episode.return_value = {}
        db.get_podcast_by_slug.return_value = podcast_row
        db.get_podcast_row.return_value = podcast_row
        db.get_setting.side_effect = lambda key: (
            'true' if key == 'verification_reuse_transcript'
            and verification_reuse_transcript else 'false')
        db.get_setting_bool.return_value = False
        db.get_all_settings.return_value = {}
        audio_processor.get_audio_duration.return_value = 100.0
        local_ap = local_ap_cls.return_value
        local_ap.process_episode.return_value = ('/tmp/cut.mp3', [])
        local_ap.get_audio_duration.return_value = 100.0
        storage.get_episode_path.return_value = '/tmp/final.mp3'
        result = processing.process_episode(
            'reuse-feed', 'ep1', 'https://example.com/ep1.mp3')
    return {'result': result, 'verify': verify}


class TestReuseSettingWiring:
    def test_setting_on_maps_transcript(self):
        m = _run_pipeline(verification_reuse_transcript=True)

        assert m['result'] is True
        assert m['verify'].call_args.kwargs['reuse_transcript'] is True
        assert m['verify'].call_args.kwargs['retranscribe_fallback'] is True

    def test_setting_off_re_transcribes(self):
        # A normal run with the setting off must keep re-transcribing:
        # the mapping is only for LLM-only reprocess unless enabled.
        m = _run_pipeline(verification_reuse_transcript=False)

        assert m['result'] is True
        assert m['verify'].call_args.kwargs['reuse_transcript'] is False


def _w(word, start, end):
    return {'word': word, 'start': start, 'end': end}


def _timed(words, **extra):
    return {'start': words[0]['start'], 'end': words[-1]['end'],
            'text': ' '.join(w['word'] for w in words), 'words': words, **extra}


class TestTimedMapping:
    def test_untouched_segments_shift_whole_and_keep_word_timing(self):
        seg = _timed([_w('back', 200.0, 200.5), _w('again', 200.6, 201.0)], avg_logprob=-0.1)
        out = map_timed_segments_through_cuts([seg], [{'start': 95.0, 'end': 165.0}], 2.0)
        assert out == [{**seg, 'start': 132.0, 'end': 133.0,
                        'words': [_w('back', 132.0, 132.5), _w('again', 132.6, 133.0)]}]
        assert seg['start'] == 200.0  # input not mutated

    def test_partial_cut_drops_only_words_inside_it(self):
        # A 30 s segment with a 20 s cut over its first part keeps only the tail words.
        seg = _timed([_w('buy', 1.0, 2.0), _w('acme', 10.0, 11.0), _w('now', 18.0, 19.0),
                      _w('anyway', 22.0, 23.0), _w('the', 24.0, 24.5), _w('game', 25.0, 26.0)])
        out = map_timed_segments_through_cuts([seg], [{'start': 0.0, 'end': 20.0}], 0.0)
        assert [s['text'] for s in out] == ['anyway the game']
        assert out[0]['start'] == 2.0 and out[0]['end'] == 6.0
        assert [w['word'] for w in out[0]['words']] == ['anyway', 'the', 'game']

    def test_mostly_cut_segment_keeps_surviving_phrase(self):
        # 27 of 30 s are cut; the audible 3 s phrase must survive (the asset mapper drops it).
        seg = _timed([_w('ad', 2.0, 3.0), _w('copy', 20.0, 21.0),
                      _w('still', 27.5, 28.0), _w('audible', 28.2, 29.0)])
        out = map_timed_segments_through_cuts([seg], [{'start': 0.0, 'end': 27.0}], 0.0)
        assert [s['text'] for s in out] == ['still audible']

    def test_cut_through_the_middle_splits_the_segment(self):
        seg = _timed([_w('before', 1.0, 2.0), _w('sponsor', 5.0, 6.0), _w('after', 9.0, 10.0)])
        out = map_timed_segments_through_cuts([seg], [{'start': 4.0, 'end': 8.0}], 1.0)
        assert [(s['text'], s['start'], s['end']) for s in out] == [
            ('before', 1.0, 2.0), ('after', 6.0, 7.0)]

    def test_whisper_words_with_leading_spaces_join_cleanly(self):
        seg = {'start': 0.0, 'end': 10.0, 'text': ' ad here and more',
               'words': [_w(' ad', 0.0, 1.0), _w(' here', 1.0, 2.0), _w(' and', 6.0, 7.0), _w(' more', 7.0, 8.0)]}
        out = map_timed_segments_through_cuts([seg], [{'start': 0.0, 'end': 3.0}], 0.0)
        assert out[0]['text'] == 'and more'

    def test_untimed_segment_at_a_cut_is_unusable(self):
        segs = [_seg(0.0, 30.0, 'intro'), _seg(25.0, 55.0, 'ad then show')]
        assert map_timed_segments_through_cuts(segs, [{'start': 30.0, 'end': 50.0}], 0.0) is None

    def test_untimed_segments_away_from_cuts_still_map(self):
        segs = [_seg(0.0, 20.0, 'intro'), _seg(100.0, 120.0, 'outro')]
        out = map_timed_segments_through_cuts(segs, [{'start': 40.0, 'end': 60.0}], 0.0)
        assert [(s['text'], s['start']) for s in out] == [('intro', 0.0), ('outro', 80.0)]

    def test_nothing_surviving_is_unusable(self):
        seg = _timed([_w('all', 1.0, 2.0), _w('ad', 3.0, 4.0)])
        assert map_timed_segments_through_cuts([seg], [{'start': 0.0, 'end': 10.0}], 0.0) is None


    def test_partial_word_list_is_unusable(self):
        seg = {'start': 0.0, 'end': 10.0, 'text': 'before after', 'words': [_w('before', 1.0, 2.0)]}
        assert map_timed_segments_through_cuts([seg], [{'start': 4.0, 'end': 6.0}], 0.0) is None

    def test_malformed_word_entries_are_unusable_not_an_error(self):
        seg = {'start': 0.0, 'end': 10.0, 'text': 'x', 'words': [None]}
        assert map_timed_segments_through_cuts([seg], [{'start': 4.0, 'end': 6.0}], 0.0) is None

    def test_word_outside_segment_bounds_in_a_cut_is_unusable(self):
        # The segment's own span misses the cut, but a stray word sits inside it.
        seg = {'start': 0.0, 'end': 3.0, 'text': 'show ad',
               'words': [_w('show', 1.0, 2.0), _w('ad', 5.0, 6.0)]}
        assert map_timed_segments_through_cuts([seg], [{'start': 4.0, 'end': 8.0}], 0.0) is None

    def test_corrected_text_is_kept_when_untouched_and_unusable_when_cut(self):
        # A learned sponsor correction edits text but not words.
        seg = {'start': 20.0, 'end': 22.0, 'text': 'Athletic Greens',
               'words': [_w('athletic', 20.0, 21.0), _w('greenz', 21.0, 22.0)]}
        out = map_timed_segments_through_cuts([seg], [{'start': 0.0, 'end': 10.0}], 0.0)
        assert out == [{'start': 10.0, 'end': 12.0, 'text': 'Athletic Greens'}]
        assert map_timed_segments_through_cuts([seg], [{'start': 20.5, 'end': 21.2}], 0.0) is None

    def test_cut_between_words_splits_and_beep_keeps_them_apart(self):
        seg = _timed([_w('left', 1.0, 2.0), _w('right', 9.0, 10.0)])
        out = map_timed_segments_through_cuts([seg], [{'start': 4.0, 'end': 8.0}], 2.0)
        assert [(s['text'], s['start'], s['end']) for s in out] == [('left', 1.0, 2.0), ('right', 7.0, 8.0)]

    def test_survivor_overlapping_a_cut_is_clipped_to_audible_speech(self):
        # 'right' spans 7-10 but 7-8 was cut; its audible part starts at processed 6 (4 + 2 s beep).
        seg = _timed([_w('left', 1.0, 2.0), _w('right', 7.0, 10.0)])
        out = map_timed_segments_through_cuts([seg], [{'start': 4.0, 'end': 8.0}], 2.0)
        assert [(s['text'], s['start'], s['end']) for s in out] == [('left', 1.0, 2.0), ('right', 6.0, 8.0)]

    def test_midpoint_at_cut_start_counts_as_cut(self):
        seg = _timed([_w('keep', 0.0, 1.0), _w('edge', 3.0, 5.0), _w('after', 9.0, 10.0)])
        out = map_timed_segments_through_cuts([seg], [{'start': 4.0, 'end': 8.0}], 0.0)
        assert [s['text'] for s in out] == ['keep', 'after']

    def test_whisper_continuation_tokens_keep_their_spacing(self):
        seg = {'start': 0.0, 'end': 10.0, 'text': ' ad AT&T deal',
               'words': [_w(' ad', 0.0, 1.0), _w(' AT', 6.0, 6.5), _w('&T', 6.5, 7.0), _w(' deal', 7.0, 8.0)]}
        out = map_timed_segments_through_cuts([seg], [{'start': 0.0, 'end': 3.0}], 0.0)
        assert out[0]['text'] == 'AT&T deal'


def test_normal_run_re_transcribes_when_mapping_is_unusable(monkeypatch):
    monkeypatch.setattr('verification_pass.get_replacement_duration', lambda: 0.0)
    v = _verifier()
    v.transcriber.transcribe_chunked.return_value = [_seg(0.0, 10.0, 'fresh')]
    v.verify(**_kwargs(
        pass1_cuts=[{'start': 5.0, 'end': 15.0}],
        original_segments=[_seg(0.0, 30.0, 'untimed ad and show')],
        reuse_transcript=True, retranscribe_fallback=True))
    v.transcriber.transcribe_chunked.assert_called_once()
    passed = v.ad_detector.run_verification_detection.call_args[0][0]
    assert [s['text'] for s in passed] == ['fresh']


def test_normal_run_uses_timed_mapping_without_transcribing(monkeypatch):
    monkeypatch.setattr('verification_pass.get_replacement_duration', lambda: 0.0)
    v = _verifier()
    seg = _timed([_w('ad', 6.0, 7.0), _w('show', 20.0, 21.0)])
    v.verify(**_kwargs(
        pass1_cuts=[{'start': 5.0, 'end': 15.0}], original_segments=[seg],
        reuse_transcript=True, retranscribe_fallback=True))
    v.transcriber.transcribe_chunked.assert_not_called()
    passed = v.ad_detector.run_verification_detection.call_args[0][0]
    assert [(s['text'], s['start']) for s in passed] == [('show', 10.0)]
