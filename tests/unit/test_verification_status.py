"""An incomplete verification pass (no_segments, transcription_failed,
detection_failed) must not report a clean scan."""
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('verify_status_test_')

import ad_detector
from cancel import ProcessingCancelled, ProcessingOwnershipLost
from llm_client import ProviderRateLimitedError
from main_app import processing
from main_app.pipeline import verify
from utils.errors import ModelLoadError
from verification_pass import VerificationPass


def _ctx():
    return SimpleNamespace(
        slug='verify-status-feed', episode_id='ep1', podcast_id=1,
        podcast_name='Test Podcast', episode_title='Episode 1',
        episode_description=None, podcast_description=None, detection_notes=None,
    )


def _run(verification_result, run_stats=None):
    with ExitStack() as stack:
        p = lambda *a, **k: stack.enter_context(patch.object(*a, **k))
        db = p(processing, 'db')
        storage = p(processing, 'storage')
        db.get_setting_float.return_value = 0.6

        verifier_cls = stack.enter_context(
            patch('verification_pass.VerificationPass'))
        if isinstance(verification_result, Exception):
            verifier_cls.return_value.verify.side_effect = verification_result
        else:
            verifier_cls.return_value.verify.return_value = verification_result

        result = verify._run_verification_pass(
            _ctx(), '/tmp/verify-status-cut.mp3', [], False, 0.8,
            MagicMock(), None, run_stats=run_stats,
            false_positive_corrections=[]
        )
    return result, storage


class TestAbortedVerificationStatus:
    def test_transcription_failed_status_is_not_reported_clean(self, caplog):
        result, storage = _run({
            'ads': [], 'ads_processed': [], 'segments': [],
            'status': 'transcription_failed',
        })

        verification_ok = result[6]
        assert verification_ok is False
        assert 'Verification: clean' not in caplog.text
        storage.save_ads_json.assert_called_once()

    def test_no_segments_status_is_not_reported_clean(self, caplog):
        result, storage = _run({
            'ads': [], 'ads_processed': [], 'segments': [],
            'status': 'no_segments',
        })

        verification_ok = result[6]
        assert verification_ok is False
        assert 'Verification: clean' not in caplog.text
        storage.save_ads_json.assert_called_once()

    def test_genuine_clean_pass_without_status_key_still_reports_clean(self, caplog):
        caplog.set_level('INFO')
        result, storage = _run({
            'ads': [], 'ads_processed': [], 'segments': [],
        })

        verification_ok = result[6]
        assert verification_ok is True
        assert 'Verification: clean' in caplog.text
        storage.save_ads_json.assert_called_once()


def _verify_with_detection(detection_result):
    """Run VerificationPass.verify against a stubbed detector response."""
    detector = MagicMock()
    detector.run_verification_detection.return_value = detection_result
    analyzer = MagicMock()
    analysis = MagicMock()
    analysis.signals = []
    analysis.get_signals_by_type.return_value = []
    analyzer.analyze.return_value = analysis
    verifier = VerificationPass(ad_detector=detector, transcriber=MagicMock(),
                                audio_analyzer=analyzer)
    return verifier.verify(
        processed_audio_path='/nonexistent.mp3', podcast_name='Test Podcast',
        episode_title='Episode 1', slug='verify-status-feed', episode_id='ep1',
        original_segments=[{'start': 0.0, 'end': 10.0, 'text': 'hello'}],
    )


class TestFailedDetectionVerification:
    def test_partial_window_failure_envelope_is_not_clean(self):
        envelope = ad_detector._windows_failed_response(
            'verification', 2, 6, RuntimeError('boom'), 'model-x')
        result = _verify_with_detection(envelope)

        assert result['status'] == 'detection_failed'
        assert result['ads'] == []
        assert result['ads_processed'] == []
        assert '2/6 verification windows failed' in result['error']

    def test_all_windows_failed_envelope_is_not_clean(self):
        envelope = ad_detector._windows_failed_response(
            'verification', 6, 6, RuntimeError('boom'), 'model-x')
        result = _verify_with_detection(envelope)

        assert result['status'] == 'detection_failed'
        assert 'All 6 verification windows failed' in result['error']

    def test_detection_failed_status_is_not_reported_clean(self, caplog):
        envelope = ad_detector._windows_failed_response(
            'verification', 2, 6, RuntimeError('boom'), 'model-x')
        result, storage = _run(_verify_with_detection(envelope))

        count, v_ads_for_ui, v_cuts, v_held = result[:4]
        assert result[6] is False
        assert 'Verification: clean' not in caplog.text
        # Pass-1 output untouched: nothing cut, held, or handed to the UI.
        assert (count, v_ads_for_ui, v_cuts, v_held) == (0, [], [], [])
        assert result[4] == '/tmp/verify-status-cut.mp3'
        storage.save_ads_json.assert_called_once()

    def test_all_windows_failed_flows_through_as_incomplete(self, caplog):
        envelope = ad_detector._windows_failed_response(
            'verification', 6, 6, RuntimeError('boom'), 'model-x')
        result, storage = _run(_verify_with_detection(envelope))

        assert result[6] is False
        assert 'Verification: clean' not in caplog.text
        assert 'Verification incomplete (detection_failed' in caplog.text
        storage.save_ads_json.assert_called_once()


def _verification_detection(*, failed_windows, num_windows):
    """run_verification_detection over a stubbed window pass."""
    detector = ad_detector.AdDetector(api_key='test-key')
    run_pass = MagicMock(return_value=([], [], failed_windows, None, 0, 0, 0,
                                       {}, ad_detector.AddressingStats()))
    with ExitStack() as stack:
        p = lambda *a, **k: stack.enter_context(patch.object(*a, **k))
        p(detector, 'initialize_client')
        p(detector, '_effective_addressing_mode',
          return_value=('timestamps', 'timestamps'))
        p(detector, 'get_verification_prompt', return_value='verification')
        p(detector, 'get_verification_model', return_value='model-x')
        p(detector, '_build_known_pattern_hint', return_value='')
        p(detector, '_resolve_segment_action_map', return_value=None)
        p(detector, '_run_detection_pass', run_pass)
        stack.enter_context(patch('ad_detector.create_windows',
                                  return_value=[{}] * num_windows))
        return detector.run_verification_detection(
            [{'start': 0.0, 'end': 10.0, 'text': 'hello'}],
            slug='verify-status-feed', episode_id='ep1')


class TestVerificationWindowCounts:
    def test_successful_pass_reports_its_window_counts(self):
        result = _verification_detection(failed_windows=1, num_windows=12)

        assert result['status'] == 'success'
        assert result['windows_total'] == 12
        assert result['windows_failed'] == 1

    def test_counts_survive_a_clean_verification_pass(self):
        result = _verify_with_detection({
            'ads': [], 'status': 'success',
            'windows_total': 12, 'windows_failed': 1,
        })

        assert result['status'] == 'clean'
        assert result['windows_total'] == 12
        assert result['windows_failed'] == 1

    def test_run_stats_records_lost_verification_windows(self):
        run_stats = {}
        _run({'ads': [], 'ads_processed': [], 'segments': [],
              'windows_total': 12, 'windows_failed': 1}, run_stats=run_stats)

        assert run_stats['verification_windows'] == {'total': 12, 'failed': 1}

    def test_run_stats_untouched_when_the_pass_never_reached_detection(self):
        run_stats = {}
        _run({'ads': [], 'ads_processed': [], 'segments': [],
              'status': 'transcription_failed'}, run_stats=run_stats)

        assert 'verification_windows' not in run_stats


def test_model_load_failure_raises_for_the_run_level_retry():
    with pytest.raises(ModelLoadError):
        _run(ModelLoadError('Whisper model could not be loaded'))


@pytest.mark.parametrize('error', [ProcessingCancelled('stopped during review'),
                                   ProcessingOwnershipLost('reclaimed during review')],
                         ids=['cancelled', 'ownership-lost'])
def test_a_cancel_inside_the_pass_stops_the_run(error):
    """Learning a miss can wait on review at birth's model call; a cancel there is not a failed pass."""
    with pytest.raises(type(error)):
        _run(error)


def test_other_verification_errors_still_finish_unverified():
    result, _storage = _run(RuntimeError('boom'))
    assert result[6] is False


class TestRateLimitedVerification:
    def test_rate_limited_hold_raises_for_the_run_level_handler(self):
        with pytest.raises(ProviderRateLimitedError) as excinfo:
            _run({
                'ads': [], 'ads_processed': [], 'segments': [],
                'status': 'detection_failed',
                'rate_limited_hold': True,
                'retry_after_seconds': 4499,
                'error': ('All 19 verification windows failed (last error: '
                          'ProviderRateLimitedError: provider rate limit reached)'),
                'windows_total': 19,
                'windows_failed': 19,
            })

        assert excinfo.value.phase == 'verification'
        assert excinfo.value.retry_after_seconds == 4499
