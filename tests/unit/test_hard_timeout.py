"""The processing hard timeout is enforced cooperatively: every cancel check also checks the run's age."""
import re
import threading
import time
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('hard_timeout_')

import processing_timeouts
import run_context
from ad_detector import AdDetector, WindowResult
from cancel import (
    CANCEL_EXCEPTIONS, STOP_EXCEPTIONS, ProcessingCancelled, ProcessingHardTimeout,
    ProcessingOwnershipLost, _check_cancel,
)
from config import MAX_EPISODE_RETRIES
from main_app import processing
from main_app.pipeline import common, finalize, transcribe
from processing_queue import ProcessingQueue
from utils import llm_call
from utils.episode_paths import episode_relative_path

SLUG = 'hard-timeout-feed'
EPISODE_ID = 'aa11bb22cc33'
SRC = Path(__file__).resolve().parents[2] / 'src'


@pytest.fixture
def limit(monkeypatch):
    """A mutable hard timeout, seconds."""
    box = {'value': 100}
    monkeypatch.setattr(processing_timeouts, 'get_hard_timeout', lambda: box['value'])
    return box


@pytest.fixture
def armed_ctx():
    ctx = run_context.begin(SLUG, EPISODE_ID)
    ctx.arm_deadline()
    yield ctx
    run_context.end(ctx)


def _age(ctx, seconds):
    ctx.started_at = time.monotonic() - seconds


class TestDeadlineCheck:
    def test_raises_once_older_than_the_limit_and_not_before(self, limit, armed_ctx):
        _age(armed_ctx, 99)
        _check_cancel(None, SLUG, EPISODE_ID)
        _age(armed_ctx, 101)
        with pytest.raises(ProcessingHardTimeout) as raised:
            _check_cancel(None, SLUG, EPISODE_ID)
        assert str(raised.value) == 'Processing stopped at the hard timeout of 100s'

    def test_user_cancel_wins_over_a_passed_deadline(self, limit, armed_ctx):
        _age(armed_ctx, 500)
        event = threading.Event()
        event.set()
        with pytest.raises(ProcessingCancelled):
            _check_cancel(event, SLUG, EPISODE_ID)

    def test_durable_cancel_request_wins_over_a_passed_deadline(self, limit, armed_ctx, monkeypatch):
        armed_ctx.run_id = 'run-x'
        _age(armed_ctx, 500)
        monkeypatch.setattr(ProcessingQueue, 'poll', lambda self, run_id: 'cancel_requested')
        with pytest.raises(ProcessingCancelled):
            _check_cancel(None, SLUG, EPISODE_ID)

    def test_lost_ownership_wins_over_a_passed_deadline(self, limit, armed_ctx, monkeypatch):
        armed_ctx.run_id = 'run-x'
        _age(armed_ctx, 500)
        monkeypatch.setattr(ProcessingQueue, 'poll', lambda self, run_id: None)
        with pytest.raises(ProcessingOwnershipLost):
            _check_cancel(None, SLUG, EPISODE_ID)

    def test_outside_a_run_is_a_no_op(self, limit):
        assert run_context.current() is None
        _check_cancel(None, SLUG, EPISODE_ID)
        run_context.raise_if_cancelled()

    def test_a_run_that_never_armed_the_deadline_is_unaffected(self, limit):
        ctx = run_context.begin(SLUG, EPISODE_ID)
        try:
            _age(ctx, 10_000)
            _check_cancel(None, SLUG, EPISODE_ID)
        finally:
            run_context.end(ctx)

    def test_a_disarmed_run_stops_raising_so_cleanup_can_finish(self, limit, armed_ctx):
        _age(armed_ctx, 500)
        armed_ctx.disarm_deadline()
        _check_cancel(None, SLUG, EPISODE_ID)

    def test_a_changed_setting_applies_to_a_running_run(self, limit, armed_ctx):
        limit['value'] = 1000
        _age(armed_ctx, 500)
        _check_cancel(None, SLUG, EPISODE_ID)
        limit['value'] = 400
        with pytest.raises(ProcessingHardTimeout, match='of 400s'):
            _check_cancel(None, SLUG, EPISODE_ID)

    def test_pool_workers_share_the_run_deadline(self, limit, armed_ctx):
        _age(armed_ctx, 500)
        seen = []
        worker = run_context.run_in_worker_thread(lambda: _try_check(seen))
        thread = threading.Thread(target=worker)
        thread.start()
        thread.join(timeout=5)
        assert seen and isinstance(seen[0], ProcessingHardTimeout)

    def test_the_stop_tuple_adds_only_the_timeout(self):
        assert STOP_EXCEPTIONS == CANCEL_EXCEPTIONS + (ProcessingHardTimeout,)
        assert not issubclass(ProcessingHardTimeout, CANCEL_EXCEPTIONS)


def _try_check(seen):
    try:
        _check_cancel(None, SLUG, EPISODE_ID)
    except Exception as exc:
        seen.append(exc)


@pytest.mark.parametrize('seconds', [400, 1800, 7200, 86400])
def test_the_message_is_transient_under_the_real_classifier(seconds):
    error = ProcessingHardTimeout(seconds)
    assert common.is_transient_error(error) is True
    assert str(error) == f'Processing stopped at the hard timeout of {seconds}s'


class TestStopRespected:
    def test_llm_retry_loop_reraises_instead_of_retrying(self, limit):
        ctx = run_context.begin(SLUG, EPISODE_ID, run_id='run-llm')
        ctx.llm_cancel_exceptions = STOP_EXCEPTIONS
        client = MagicMock()
        client.create_message.side_effect = ProcessingHardTimeout(100)
        try:
            with patch.object(llm_call, '_sleep_before_retry', return_value=True), \
                    patch.object(llm_call, '_ledger_call_once',
                                 side_effect=lambda c, kw, m, **k: c.create_message(**kw)):
                with pytest.raises(ProcessingHardTimeout):
                    llm_call.call_llm(
                        llm_client=client, model='m', system_prompt='s', prompt='p',
                        llm_timeout=1.0, max_retries=3, max_tokens=10, slug=SLUG,
                        episode_id=EPISODE_ID, call_label='t', phase_key='detection',
                        provider='anthropic', credential_slot='primary')
        finally:
            run_context.end(ctx)
        assert client.create_message.call_count == 1

    def test_transcriber_chunk_loop_reraises_instead_of_failing_the_chunk(self, monkeypatch):
        import transcriber as transcriber_mod
        from transcriber import Transcriber

        ctx = run_context.begin(SLUG, EPISODE_ID, run_id='run-tr')
        ctx.llm_cancel_exceptions = STOP_EXCEPTIONS
        unloads = []
        monkeypatch.setattr(transcriber_mod.local, '_unload_local_models', lambda: unloads.append(1))
        monkeypatch.setattr(transcriber_mod, 'resolve_whisper_device', lambda: 'cpu')
        monkeypatch.setattr(transcriber_mod.local.WhisperModelSingleton, 'get_configured_model',
                            classmethod(lambda cls: 'fake-model'))
        monkeypatch.setattr(transcriber_mod.chunking, 'calculate_optimal_chunk_duration',
                            lambda m, d: (60.0, 'test'))
        monkeypatch.setattr(transcriber_mod.local.WhisperModelSingleton, 'get_batched_pipeline',
                            classmethod(lambda cls: None))

        class FakePrefetcher:
            def __init__(self, path):
                pass

            def prime(self, *a):
                pass

            def take(self, *a):
                return '/nonexistent/chunk.wav'

            def close(self):
                pass

        monkeypatch.setattr(transcriber_mod, '_ChunkPrefetcher', FakePrefetcher)
        calls = []

        def boom(self, *a, **k):
            calls.append(1)
            error = ProcessingHardTimeout(100)
            error.args = ('episode in feed room-cuda stopped (oom)',)  # would trigger the OOM retry if swallowed
            raise error

        monkeypatch.setattr(Transcriber, 'transcribe', boom)
        try:
            with pytest.raises(ProcessingHardTimeout):
                Transcriber()._transcribe_chunked_local_body(
                    '/nonexistent/audio.wav', 600.0, transcriber_mod.settings.active_whisper_settings())
        finally:
            run_context.end(ctx)
        assert calls == [1]
        assert unloads == []

    @pytest.mark.parametrize('workers', [1, 2])
    def test_detection_windows_reraise_the_timeout(self, workers):
        ctx = run_context.begin(SLUG, EPISODE_ID, run_id='run-win')
        ctx.llm_cancel_exceptions = STOP_EXCEPTIONS
        windows = [{'start': i * 60.0, 'end': i * 60.0 + 60.0, 'segments': []} for i in range(6)]

        def worker(window_idx, **_):
            if window_idx == 1:
                raise ProcessingHardTimeout(100)
            return WindowResult(window_idx=window_idx, window_start=0.0, window_end=1.0, ads=[],
                                raw_response='', failed=False, last_error=None)

        try:
            with pytest.raises(ProcessingHardTimeout):
                AdDetector(api_key='k')._run_windows(
                    windows, max_workers=workers, progress_callback=None,
                    progress_base=0, progress_range=10, worker=worker)
        finally:
            run_context.end(ctx)

    def test_progress_callback_timeout_is_not_swallowed(self):
        def progress(stage, percent):
            raise ProcessingHardTimeout(100)

        with pytest.raises(ProcessingHardTimeout):
            AdDetector(api_key='k')._run_windows(
                [{'start': 0.0, 'end': 60.0, 'segments': []}], max_workers=1,
                progress_callback=progress, progress_base=0, progress_range=10,
                worker=lambda window_idx, **_: WindowResult(
                    window_idx=window_idx, window_start=0.0, window_end=1.0, ads=[],
                    raw_response='', failed=False, last_error=None))

    def test_no_site_pairs_the_two_cancel_exceptions_without_the_timeout(self):
        """A bare (ProcessingCancelled, ProcessingOwnershipLost) re-raise would swallow the timeout."""
        allowed = {'cancel.py'}
        offenders = []
        for path in SRC.rglob('*.py'):
            if path.name in allowed:
                continue
            text = path.read_text()
            if re.search(r'ProcessingCancelled,\s*ProcessingOwnershipLost', text):
                offenders.append(str(path.relative_to(SRC)))
            if re.search(r'except\s+(?:\(.*)?\bCANCEL_EXCEPTIONS\b', text):
                offenders.append(str(path.relative_to(SRC)))
        assert offenders == []


@pytest.fixture
def db():
    handle = processing.db
    if handle.get_podcast_by_slug(SLUG):
        handle.delete_podcast(SLUG)
    handle.create_podcast(SLUG, 'https://example.com/feed.xml', 'Hard timeout')
    yield handle
    ProcessingQueue().clear_all()
    handle.delete_podcast(SLUG)


def _run_wrapper(run_id, body):
    """Run the real background wrapper with process_episode replaced by body()."""
    cancel_event = threading.Event()
    with (
        patch.object(processing, 'process_episode', side_effect=body),
        patch.object(processing, 'pattern_catalog_scope', return_value=nullcontext()),
        patch.object(finalize, '_start_run_log', return_value=None),
        patch.object(finalize, '_end_run_log'),
    ):
        processing._process_episode_background(
            SLUG, EPISODE_ID, 'https://example.com/episode.mp3',
            'Episode', 'Hard timeout', None, None, cancel_event=cancel_event, run_id=run_id)


def _row_state(run_id):
    return ProcessingQueue()._database().get_connection().execute(
        "SELECT state FROM processing_runs WHERE run_id = ?", (run_id,)).fetchone()['state']


def _acquire():
    run_id = ProcessingQueue().acquire(SLUG, EPISODE_ID)
    assert run_id
    return run_id


def test_wrapper_arms_the_deadline_and_the_stop_tuple(db, limit):
    run_id = _acquire()
    seen = {}

    def body(*args, **kwargs):
        ctx = run_context.current()
        seen['armed'] = ctx.deadline_armed
        seen['exceptions'] = ctx.llm_cancel_exceptions

    _run_wrapper(run_id, body)
    assert seen == {'armed': True, 'exceptions': STOP_EXCEPTIONS}


@pytest.mark.parametrize('retry_count,status,expected_retries', [
    (0, 'failed', 1),
    (MAX_EPISODE_RETRIES - 1, 'permanently_failed', MAX_EPISODE_RETRIES),
])
def test_deadline_between_stages_fails_the_episode_as_transient(db, limit, retry_count, status,
                                                                expected_retries):
    db.upsert_episode(SLUG, EPISODE_ID, status='processing', retry_count=retry_count)
    replacement_version = transcribe._next_processed_version(db.get_episode(SLUG, EPISODE_ID))
    partial = processing.storage.get_episode_path(SLUG, EPISODE_ID, version=replacement_version)
    partial.parent.mkdir(parents=True, exist_ok=True)
    partial.write_bytes(b'partial replacement')
    run_id = _acquire()

    def body(*args, **kwargs):
        ctx = run_context.current()
        _check_cancel(None, SLUG, EPISODE_ID, run_id)
        _age(ctx, 1000)
        _check_cancel(None, SLUG, EPISODE_ID, run_id)

    _run_wrapper(run_id, body)

    episode = db.get_episode(SLUG, EPISODE_ID)
    assert episode['status'] == status
    assert episode['retry_count'] == expected_retries
    assert episode['error_message'] == 'Processing stopped at the hard timeout of 100s'
    assert not partial.exists()
    assert _row_state(run_id) == 'finished'
    assert ProcessingQueue().slot_count() == 0


def test_timeout_after_publication_keeps_the_published_audio(db, limit):
    db.upsert_episode(SLUG, EPISODE_ID, status='processing')
    published = processing.storage.get_episode_path(SLUG, EPISODE_ID, version=0)
    published.parent.mkdir(parents=True, exist_ok=True)
    published.write_bytes(b'published output')
    run_id = _acquire()

    def body(*args, **kwargs):
        db.upsert_episode(SLUG, EPISODE_ID, status='processed',
                          processed_file=episode_relative_path(EPISODE_ID, 0), processed_version=0)
        raise ProcessingHardTimeout(100)

    _run_wrapper(run_id, body)

    assert published.read_bytes() == b'published output'
    assert db.get_episode(SLUG, EPISODE_ID)['status'] == 'processed'
    assert _row_state(run_id) == 'finished'


def test_real_process_episode_hands_the_timeout_to_the_wrapper(db, limit):
    """The orchestrator re-raises the timeout like a cancel instead of failing the episode itself."""
    db.upsert_episode(SLUG, EPISODE_ID, status='processing', retry_count=0)
    run_id = _acquire()
    calls = []
    real = processing.failure._handle_processing_failure

    def spy(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    cancel_event = threading.Event()
    with (
        patch.object(processing, 'get_available_memory_gb', side_effect=ProcessingHardTimeout(100)),
        patch.object(processing, 'pattern_catalog_scope', return_value=nullcontext()),
        patch.object(processing.failure, '_handle_processing_failure', side_effect=spy),
        patch.object(finalize, '_start_run_log', return_value=None),
        patch.object(finalize, '_end_run_log'),
    ):
        processing._process_episode_background(
            SLUG, EPISODE_ID, 'https://example.com/episode.mp3',
            'Episode', 'Hard timeout', None, None, cancel_event=cancel_event, run_id=run_id)

    assert len(calls) == 1
    episode = db.get_episode(SLUG, EPISODE_ID)
    assert (episode['status'], episode['retry_count']) == ('failed', 1)


def test_the_failure_record_survives_a_run_whose_deadline_already_passed(db, limit):
    """Failure bookkeeping runs the ownership check, which must not raise the timeout again."""
    db.upsert_episode(SLUG, EPISODE_ID, status='processing', retry_count=0)
    run_id = _acquire()

    def body(*args, **kwargs):
        ctx = run_context.current()
        ctx.run_id = run_id
        _age(ctx, 1000)
        raise RuntimeError('network connection reset')

    _run_wrapper(run_id, body)
    # a plain transient error also reaches the handler with an expired deadline
    episode = db.get_episode(SLUG, EPISODE_ID)
    assert (episode['status'], episode['retry_count']) == ('failed', 1)
    assert episode['error_message'] == 'network connection reset'
