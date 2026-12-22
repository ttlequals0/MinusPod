"""Per-feed skip-ad-detection mode (#538).

Transcription, chapters and the transcript still happen; the detection stages (cross-fetch differential,
audio analysis, first-pass detection, verification pass) are skipped and nothing is cut.
"""
import os
import sys
import tempfile
from contextlib import ExitStack

os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='skipdet_test_'))
os.environ.setdefault('SECRET_KEY', 'test-secret')

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from unittest.mock import patch

import main_app.processing as processing
from main_app.pipeline import verify
from main_app.pipeline import finalize as finalize_stage
from main_app.pipeline import verify as verify_stage
from main_app.pipeline import detect as detect_stage
from main_app.pipeline import common, transcribe, signals, review, cuts, publish
from main_app.pipeline import recut

SEGMENTS = [{'start': 0.0, 'end': 5.0, 'text': 'hello'},
            {'start': 5.0, 'end': 10.0, 'text': 'world'}]


def _run_pipeline(skip_ad_detection, use_publisher_assets=None, download_outcome=None,
                  memory=None, episode_row=None):
    podcast_row = {'id': 1, 'slug': 'skip-feed', 'description': None,
                   'dai_platform': None,
                   'passthrough_enabled': None,
                   'skip_ad_detection': skip_ad_detection,
                   'use_publisher_assets': use_publisher_assets}
    with ExitStack() as stack:
        p = lambda *a, **k: stack.enter_context(patch.object(*a, **k))
        db = p(processing, 'db')
        p(processing, 'status_service')
        storage = p(processing, 'storage')
        audio_processor = p(processing, 'audio_processor')
        p(processing.ad_detector, 'get_model', return_value='test-model')
        p(processing.ad_detector, 'get_verification_model', return_value='test-model')
        p(processing, 'start_episode_token_tracking')
        p(processing, 'get_available_memory_gb', return_value=memory)
        p(finalize_stage, 'get_available_memory_gb', return_value=memory)
        p(common, 'get_min_cut_confidence', return_value=0.8)
        def _download(*_args, outcome, **_kwargs):
            outcome.update(download_outcome or {})
            return '/tmp/skip.mp3', SEGMENTS

        download = p(transcribe, '_download_and_transcribe', side_effect=_download)
        differential = p(signals, '_run_differential_fetch', return_value=None)
        audio_analysis = p(signals, '_run_audio_analysis', return_value=None)
        prior = p(processing, 'load_positional_prior', return_value=None)
        detect = p(detect_stage, '_detect_ads_first_pass', return_value=([], 0, None))
        refine = p(detect_stage, '_refine_and_validate', return_value=([], []))
        p(review, '_run_ad_reviewer', return_value=([], []))
        p(cuts, '_snap_terminal_starts', return_value=[])
        p(cuts, '_complete_cut_tails', return_value=[])
        local_ap_cls = p(processing, 'AudioProcessor')
        p(recut, 'AudioProcessor', new=local_ap_cls)
        # Mirrors the real skip path: verification_ok is False when the
        # pass did not run, so the caller records no verification stat.
        verify = p(verify_stage, '_run_verification_pass',
                   return_value=(0, [], [], [], '/tmp/cut.mp3', 0,
                                 not skip_ad_detection, 0))
        generate_assets = p(publish, '_generate_assets')
        finalize = p(finalize_stage, '_finalize_episode')
        p(processing.shutil, 'move')
        p(processing.os, 'unlink')
        p(processing.os.path, 'exists', return_value=False)

        db.get_episode.return_value = episode_row or {}
        db.get_podcast_by_slug.return_value = podcast_row
        db.get_podcast_row.return_value = podcast_row
        db.get_setting.return_value = 'false'
        db.get_setting_bool.return_value = False
        db.get_all_settings.return_value = {}
        audio_processor.get_audio_duration.return_value = 100.0
        local_ap = local_ap_cls.return_value
        local_ap.process_episode.return_value = ('/tmp/cut.mp3', [])
        local_ap.get_audio_duration.return_value = 100.0
        storage.get_episode_path.return_value = '/tmp/final.mp3'
        result = processing.process_episode(
            'skip-feed', 'ep1', 'https://example.com/ep1.mp3')
    return {'result': result, 'db': db, 'differential': differential,
            'audio_analysis': audio_analysis, 'prior': prior, 'detect': detect,
            'refine': refine, 'verify': verify,
            'generate_assets': generate_assets, 'finalize': finalize,
            'download': download}


class TestPublisherAssetsOption:
    def test_skip_mode_with_the_option_asks_for_publisher_assets(self):
        m = _run_pipeline(skip_ad_detection=1, use_publisher_assets='on')

        assert m['download'].call_args.kwargs['publisher_transcript'] is True
        assert m['generate_assets'].call_args.kwargs['prefer_publisher_chapters'] is True

    def test_skip_mode_without_the_option_does_not(self):
        m = _run_pipeline(skip_ad_detection=1)

        assert m['download'].call_args.kwargs['publisher_transcript'] is False
        assert m['generate_assets'].call_args.kwargs['prefer_publisher_chapters'] is False

    def test_user_full_reprocess_does_not_use_the_publisher_transcript(self):
        m = _run_pipeline(skip_ad_detection=1, use_publisher_assets='on',
                          episode_row={'reprocess_mode': 'full', 'reprocess_source': None})

        assert m['download'].call_args.kwargs['publisher_transcript'] is False
        assert m['generate_assets'].call_args.kwargs['prefer_publisher_chapters'] is True

    def test_automatic_and_plain_reprocess_keep_the_publisher_transcript(self):
        for row in ({'reprocess_mode': 'full', 'reprocess_source': 'policy'},
                    {'reprocess_mode': 'reprocess', 'reprocess_source': None}):
            m = _run_pipeline(skip_ad_detection=1, use_publisher_assets='on', episode_row=row)
            assert m['download'].call_args.kwargs['publisher_transcript'] is True

    def test_standard_mode_ignores_the_option(self):
        m = _run_pipeline(skip_ad_detection=None, use_publisher_assets='on')

        assert m['download'].call_args.kwargs['publisher_transcript'] is False
        assert m['generate_assets'].call_args.kwargs['prefer_publisher_chapters'] is False

    def test_the_transcript_outcome_lands_in_run_stats(self):
        m = _run_pipeline(skip_ad_detection=1, use_publisher_assets='on', download_outcome={
            'transcript_source': 'upstream', 'upstream_transcript': 'timed'})

        stats = m['finalize'].call_args.kwargs['run_stats']
        assert stats['transcript_source'] == 'upstream'
        assert stats['upstream_transcript'] == 'timed'


class TestUnknownMemoryReading:
    def test_unreadable_memory_does_not_fail_the_episode(self):
        m = _run_pipeline(skip_ad_detection=1, memory=(None, 'unknown'))

        assert m['result'] is True


class TestSkipAdDetection:
    def test_detection_stages_skipped_but_assets_generated(self):
        m = _run_pipeline(skip_ad_detection=1)

        assert m['result'] is True
        m['differential'].assert_not_called()
        m['audio_analysis'].assert_not_called()
        m['prior'].assert_not_called()
        m['detect'].assert_not_called()
        # Stage 4 runs only for the description chapter rule: no heuristic rolls.
        m['refine'].assert_called_once()
        assert m['refine'].call_args.args[2] == []
        assert m['refine'].call_args.kwargs['apply_heuristic_rolls'] is False
        # The verification stage owns its skip: the flag is forwarded and the
        # stage early-returns (covered by test_verification_pass_early_return).
        assert m['verify'].call_args.kwargs['skip_verification'] is True
        m['generate_assets'].assert_called_once()
        # Stale markers from an earlier detection run describe cut audio and
        # must not survive next to the uncut file (mirrors pass-through).
        m['db'].clear_episode_ad_data.assert_called_once_with('skip-feed', 'ep1')
        kwargs = m['finalize'].call_args.kwargs
        run_stats = kwargs['run_stats']
        assert run_stats['detection_skipped'] is True
        assert run_stats['markers'] == {'cut': 0, 'held': 0, 'not_cut': 0}
        # Stats for stages that never ran are absent, not zero: zeros would
        # be indistinguishable from a detection run that found nothing.
        assert 'stage_hits' not in run_stats
        assert 'detected' not in run_stats
        assert 'verification_ads_cut' not in run_stats

    def test_flag_off_runs_detection_stages(self):
        m = _run_pipeline(skip_ad_detection=None)

        assert m['result'] is True
        m['differential'].assert_called_once()
        m['audio_analysis'].assert_called_once()
        m['detect'].assert_called_once()
        m['refine'].assert_called_once()
        m['verify'].assert_called_once()
        assert m['verify'].call_args.kwargs['skip_verification'] is False
        m['generate_assets'].assert_called_once()
        assert 'detection_skipped' not in m['finalize'].call_args.kwargs['run_stats']

    def test_verification_pass_early_return(self):
        # skip_verification short-circuits before any transcription or LLM
        # work; processed_path passes through and the pass reports not-ok so
        # callers do not record a clean scan.
        result = verify._run_verification_pass(
            None, '/tmp/skip-cut.mp3', [], False, 0.8, None, None,
            skip_verification=True,
            false_positive_corrections=[])
        assert result == (0, [], [], [], '/tmp/skip-cut.mp3', 0, False, 0)
