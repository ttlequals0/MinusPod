"""A user cancel stops the window loop and the LLM retry ladder, not only the transcriber."""
import threading
import time
from unittest.mock import MagicMock, patch

import pytest

import run_context
from ad_detector import AdDetector, WindowResult
from ad_reviewer import AdReviewer
from cancel import CANCEL_EXCEPTIONS, ProcessingCancelled, ProcessingOwnershipLost
from llm_client import LLMResponse
from utils.llm_call import call_llm


def _windows(n):
    return [{'start': i * 60.0, 'end': i * 60.0 + 60.0,
             'segments': [{'start': i * 60.0 + 1.0, 'end': i * 60.0 + 5.0, 'text': f'w{i}'}]}
            for i in range(n)]


def _ok(idx, **_):
    return WindowResult(window_idx=idx, window_start=0.0, window_end=1.0, ads=[],
                        raw_response='', failed=False, last_error=None)


@pytest.fixture
def run_ctx():
    ctx = run_context.begin('show', 'ep-1', run_id='run-1')
    ctx.llm_cancel_exceptions = CANCEL_EXCEPTIONS
    yield ctx
    run_context.end(ctx)


def _cancel_after(started, n):
    def check():
        if len(started) >= n:
            raise ProcessingCancelled()
    return check


def _run(detector, windows, worker, max_workers):
    return detector._run_windows(
        windows, max_workers=max_workers, progress_callback=None,
        progress_base=0, progress_range=10, worker=worker)


class TestRunWindowsCancel:
    def test_sequential_stops_after_cancel_window_and_raises(self, run_ctx):
        started = []

        def worker(window_idx, **_):
            started.append(window_idx)
            return _ok(window_idx)

        run_ctx.llm_cancel_check = _cancel_after(started, 2)
        with pytest.raises(ProcessingCancelled):
            _run(AdDetector(api_key='k'), _windows(8), worker, 1)
        assert started == [0, 1]

    def test_pool_raises_and_does_not_dispatch_queued_windows(self, run_ctx):
        started = []
        lock = threading.Lock()

        def worker(window_idx, **_):
            with lock:
                started.append(window_idx)
            return _ok(window_idx)

        def check():
            with lock:
                if started:
                    raise ProcessingOwnershipLost('lost')

        run_ctx.llm_cancel_check = check
        with pytest.raises(ProcessingOwnershipLost):
            _run(AdDetector(api_key='k'), _windows(8), worker, 2)
        assert len(started) <= 2

    def test_progress_callback_cancel_is_not_swallowed(self, run_ctx):
        def progress(stage, percent):
            raise ProcessingCancelled()

        with pytest.raises(ProcessingCancelled):
            AdDetector(api_key='k')._run_windows(
                _windows(3), max_workers=1, progress_callback=progress,
                progress_base=0, progress_range=10, worker=lambda window_idx, **_: _ok(window_idx))

    def test_without_run_context_runs_every_window(self):
        assert run_context.current() is None
        results = _run(AdDetector(api_key='k'), _windows(3), lambda window_idx, **_: _ok(window_idx), 1)
        assert [r.window_idx for r in results] == [0, 1, 2]


def _cancel_on_second_start(started, lock):
    """Worker body: the second to start raises a cancel, later ones linger."""
    def body(idx):
        with lock:
            started.append(idx)
            n = len(started)
        if n == 2:
            raise ProcessingCancelled()
        time.sleep(0.3)
        return _ok(idx)
    return body


class TestSweepCancel:
    def test_cancel_cancels_queued_sweep_windows_and_raises(self):
        started, lock = [], threading.Lock()
        body = _cancel_on_second_start(started, lock)
        lost = [_ok(i) for i in range(8)]
        detector = AdDetector(api_key='k')
        with patch.object(detector, '_client_for_pass', return_value=MagicMock(circuit_retry_after=None)), \
                patch('ad_detector._resolve_parallel_windows', return_value=2), \
                patch.object(detector, '_process_single_window',
                             side_effect=lambda window_idx, **_: body(window_idx)):
            with pytest.raises(ProcessingCancelled):
                detector._sweep_lost_windows(
                    windows=_windows(8), lost_results=lost,
                    worker_kwargs={'pass_name': 'p'}, slug='show', episode_id='ep-1')
        assert len(started) <= 3


class TestReviewBatchCancel:
    def test_cancel_cancels_queued_reviews_and_raises(self):
        started, lock = [], threading.Lock()
        body = _cancel_on_second_start(started, lock)
        reviewer = AdReviewer(db=MagicMock(), llm_client=MagicMock(), sponsor_service=MagicMock())
        ads = [{'start': i * 60.0, 'end': i * 60.0 + 20.0, 'sponsor': f's{i}'} for i in range(8)]
        with patch.object(reviewer, '_review_single',
                          side_effect=lambda ad, **_: body(int(ad['sponsor'][1:]))):
            with pytest.raises(ProcessingCancelled):
                reviewer._run_review_batch(
                    ads, pool='rejected', pass_num=1, segments=[], episode_meta={},
                    system_prompt='', model='m', max_shift=20.0, max_workers=2)
        assert len(started) <= 3


class _Client:
    def __init__(self, results):
        self._results = list(results)
        self.calls = 0

    def messages_create(self, **kwargs):
        self.calls += 1
        item = self._results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class _Boom(Exception):
    def __init__(self):
        super().__init__('Error code: 503 - upstream down')
        self.status_code = 503


def _call(client, **kw):
    return call_llm(
        llm_client=client, model='m', system_prompt='s', prompt='p', llm_timeout=30,
        max_retries=kw.pop('max_retries', 3), max_tokens=4096, slug='show', episode_id='ep-1',
        call_label='Window 1', phase_key='detection', pass_name='ad_detection_pass_1',
        provider='anthropic', **kw)


class TestCallLlmCancel:
    @pytest.fixture
    def ctx(self, run_ctx, temp_db):
        temp_db.create_podcast('show', 'https://example.com/a.xml', 'Show')
        return run_ctx

    def test_retry_stops_once_cancelled_and_exception_propagates(self, ctx, monkeypatch):
        client = _Client([_Boom(), _Boom(), _Boom(), _Boom()])

        def check():
            if client.calls >= 1:
                raise ProcessingCancelled()

        ctx.llm_cancel_check = check
        monkeypatch.setattr('utils.llm_call.time.sleep', lambda s: None)
        with pytest.raises(ProcessingCancelled):
            _call(client)
        assert client.calls == 1

    def test_cancel_raised_by_dispatch_is_not_stored_as_last_error(self, ctx):
        client = _Client([ProcessingCancelled()])
        with pytest.raises(ProcessingCancelled):
            _call(client)
        assert client.calls == 1

    def test_without_run_context_retries_as_before(self, temp_db, monkeypatch):
        assert run_context.current() is None
        client = _Client([_Boom(), LLMResponse(content='{"ads": []}', model='m')])
        monkeypatch.setattr('utils.llm_call.time.sleep', lambda s: None)
        monkeypatch.setattr('utils.llm_call.random.uniform', lambda a, b: 0.0)
        response, error = _call(client, max_retries=1)
        assert error is None
        assert client.calls == 2
