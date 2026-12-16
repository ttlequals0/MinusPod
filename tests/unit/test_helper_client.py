import gc
import json
import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

import pytest

from tests.app_bootstrap import bootstrap
bootstrap('helper_client_')

import cancel
from cancel import ProcessingHardTimeout
import processing_timeouts
import run_context
import transcriber
from transcriber import helper
from main_app.pipeline.common import is_transient_error
from transcriber.helper import HelperClient, HelperPipeline
from transcribe_helper import protocol
from utils import subprocess_registry
from utils.errors import (
    HelperCrashedError, HelperRestartedError, LocalTranscriptionUnavailableError, ModelLoadError,
    mentions_memory_failure)
from utils.log_format import QueryStringRedactingFilter, SingleLineFormatter

pytestmark = pytest.mark.helper_spawn

REAL_HARD_TIMEOUT = processing_timeouts.get_hard_timeout

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / 'src'
FAKE_MAIN = ROOT / 'tests' / 'helper_fake_main.py'
WAIT_S = 30.0
FAKE_PREFIX = 'fake:'
# Bounded so a child orphaned by a killed test run still exits on its own.
IGNORING_CHILD = ("import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                  "for _ in range(300): time.sleep(0.2)\n")


ORIGINAL_POLL_S = helper.CONSUMER_POLL_SECONDS


class UserCancelled(Exception):
    pass


def until(condition, timeout=WAIT_S):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError('condition never became true')


@pytest.fixture(autouse=True)
def fast_timings(monkeypatch):
    monkeypatch.setattr(helper, 'CONSUMER_POLL_SECONDS', 0.2)
    monkeypatch.setattr(helper, 'CANCEL_GRACE_S', 3.0)
    monkeypatch.setattr(helper, 'EXIT_WAIT_S', 3.0)
    monkeypatch.setattr(helper, 'TERM_WAIT_S', 1.0)
    monkeypatch.setattr(processing_timeouts, 'get_hard_timeout', lambda: 7200)


def _make_client(command=None):
    client = HelperClient(command=command or [sys.executable, '-u', str(FAKE_MAIN)], src_dir=str(SRC))
    client.spawned = []
    real = client._spawn

    def spawn():
        proc = real()
        client.spawned.append(proc)
        return proc

    client._spawn = spawn
    return client


def _reap(client):
    try:
        client.terminate()
    finally:
        for proc in client.spawned:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)


@pytest.fixture
def client():
    c = _make_client()
    yield c
    _reap(c)


@pytest.fixture
def ignoring_client():
    """A client whose helper ignores SIGTERM; the finalizer kills and reaps it on every path."""
    c = _make_client([sys.executable, '-u', '-c', IGNORING_CHILD])
    yield c
    _reap(c)


@pytest.fixture
def cancel_context():
    state = {'armed': False}
    ctx = run_context.begin('feed', 'ep1')

    def check():
        if state['armed']:
            raise UserCancelled()

    ctx.llm_cancel_check = check
    ctx.llm_cancel_exceptions = (UserCancelled,)
    yield state
    run_context.end(ctx)


def requested(model='ok', **extra):
    return {'model': model, 'device': 'cpu', 'compute_type': 'int8', 'cpu_threads': 2, **extra}


def load(client, model='ok', **extra):
    return client.ensure_loaded('local', requested(model, **extra), {'fallback_cpu_threads': 1})


def decode(client, info, **fake):
    return client.decode_whisper('whisper_batched', '/x', None, {'fake': fake}, info.generation)


def run_in_thread(fn):
    out = {}

    def target():
        try:
            out['value'] = fn()
        except BaseException as exc:
            out['exc'] = exc
        out['at'] = time.monotonic()

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    return thread, out


def slow_decode(client, info, **fake):
    started = threading.Event()

    def run():
        segs, _ = decode(client, info, **fake)
        texts = []
        for seg in segs:
            texts.append(seg.text)
            started.set()
        return texts

    thread, out = run_in_thread(run)
    return thread, out, started


def wait_started(started, out):
    until(lambda: started.is_set() or 'exc' in out)
    assert 'exc' not in out, out.get('exc')


def in_flight(client):
    return bool(client._current() and client._current().pending)


class LiveSampler:
    """Counts helper processes alive at once, sampled while a scenario runs."""

    def __init__(self, client):
        self.client = client
        self.max_alive = 0
        self.max_registered = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self._stop.is_set():
            spawned = list(self.client.spawned)
            self.max_alive = max(self.max_alive, sum(p.poll() is None for p in spawned))
            with subprocess_registry._lock:
                registered = sum(p in subprocess_registry._processes for p in spawned)
            self.max_registered = max(self.max_registered, registered)
            time.sleep(0.005)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *exc):
        self._stop.set()
        self._thread.join(5)


def segment_values(i):
    start = i * 0.1 + 0.2
    return start, start + 0.1


def test_ensure_loaded_spawns_once_and_reuses(client):
    first = load(client)
    second = load(client)
    assert (first.fresh, second.fresh) == (True, False)
    assert len(client.spawned) == 1
    assert first.generation == second.generation
    assert client.holds('local', requested()) and client.is_loaded('local')
    assert client.loaded_backend() == 'local' and client.current_model() == 'ok'
    assert not client.is_busy()


def test_config_change_restarts_and_never_overlaps(client):
    inner = client._spawn
    alive_at_spawn = []

    def spawn():
        alive_at_spawn.append([p.poll() is None for p in client.spawned])
        return inner()

    client._spawn = spawn
    first = load(client)
    second = load(client, device='cpu', beam=5)
    assert second.fresh and second.generation != first.generation
    assert alive_at_spawn == [[], [False]]
    assert len(client.spawned) == 2


def test_force_restarts(client):
    first = load(client)
    second = client.ensure_loaded('local', requested(), {'fallback_cpu_threads': 1}, force=True)
    assert second.fresh and second.generation != first.generation
    assert client.spawned[0].poll() is not None


def test_effective_config_after_fallback_does_not_loop(client):
    req = requested('fallback-load', device='cuda')
    extra = {'device_auto': True, 'fallback_cpu_threads': 3}
    first = client.ensure_loaded('local', req, extra)
    assert first.fallback and first.device == 'cpu'
    held = client._current().held
    assert held['device'] == 'cpu' and held['cpu_threads'] == 3
    second = client.ensure_loaded('local', {**req, 'device': 'cpu', 'cpu_threads': 3}, extra)
    assert second.fresh is False and len(client.spawned) == 1


def test_explicit_cuda_without_a_device_is_reused_on_the_same_request(client):
    req = requested('fallback-load', device='cuda')
    extra = {'device_auto': False, 'fallback_cpu_threads': 3}
    first = client.ensure_loaded('local', req, extra)
    assert first.fallback and client.holds('local', req)
    assert client.ensure_loaded('local', req, extra).fresh is False and len(client.spawned) == 1


def test_auto_fallback_then_an_explicit_cuda_request_restarts(client):
    cuda = requested('fallback-load', device='cuda')
    first = client.ensure_loaded('local', cuda, {'device_auto': True, 'fallback_cpu_threads': 3})
    assert first.fallback and client.holds('local', {**cuda, 'device': 'cpu', 'cpu_threads': 3})
    assert not client.holds('local', cuda)
    second = client.ensure_loaded('local', cuda, {'device_auto': False, 'fallback_cpu_threads': 3})
    assert second.fresh and second.generation != first.generation and len(client.spawned) == 2


def test_auto_fallback_then_the_same_auto_request_resolved_to_cpu_is_reused(client):
    cuda = requested('fallback-load', device='cuda')
    extra = {'device_auto': True, 'fallback_cpu_threads': 3}
    first = client.ensure_loaded('local', cuda, extra)
    second = client.ensure_loaded('local', {**cuda, 'device': 'cpu', 'cpu_threads': 3}, extra)
    assert second.fresh is False and second.generation == first.generation and len(client.spawned) == 1


def test_failed_cpu_retry_flag_reaches_the_raised_load_error(client):
    with pytest.raises(RuntimeError, match='fake cpu retry failure') as err:
        load(client, 'cpu-retry-failed-load', device='cuda', device_auto=True)
    assert err.value.auto_cuda_failed is True
    with pytest.raises(ModelLoadError) as plain:
        load(client, 'fail-load')
    assert plain.value.auto_cuda_failed is False


def test_prepare_runs_only_when_spawning(client):
    calls = []

    def prepare():
        calls.append(1)
        return {'model_dir': '/x'}

    client.ensure_loaded('local', requested(), prepare=prepare)
    client.ensure_loaded('local', requested(), prepare=prepare)
    assert len(calls) == 1
    client.ensure_loaded('local', requested(beam=2), prepare=prepare)
    assert len(calls) == 2


def test_prepare_failure_leaves_no_helper(client):
    load(client)

    def prepare():
        raise RuntimeError('no model files')

    with pytest.raises(RuntimeError, match='no model files'):
        client.ensure_loaded('local', requested(beam=2), prepare=prepare)
    assert client.loaded_backend() is None and not client.is_busy()
    until(lambda: client.spawned[0].poll() is not None)
    assert len(client.spawned) == 1


def test_decode_whisper_streams_segments_with_info_first(client):
    info = load(client)
    segs, hinfo = decode(client, info, segments=3)
    assert (hinfo.language, hinfo.language_probability) == ('en', 0.99)
    out = list(segs)
    assert [s.text for s in out] == ['hello'] * 3
    assert out[1].words[0].word == 'hello' and out[1].words[0].start == out[1].start
    assert not client.is_busy()


def test_segment_fidelity_through_the_client(client):
    info = load(client)
    text = 'h\u00e9llo \u2013 \u2713 \u2028 line\r\nbreak'
    segs, _ = decode(client, info, segments=3, text=text)
    out = list(segs)
    for i, seg in enumerate(out):
        start, end = segment_values(i)
        assert (seg.start, seg.end, seg.text) == (start, end, text)
        assert (seg.words[0].start, seg.words[0].end) == (start, end)
    assert out[1].start == 0.1 + 0.2


def test_decode_parakeet_returns_segments_and_reports_progress(client):
    client.ensure_loaded('parakeet', {'device': 'cpu', 'model_dir': '/m', 'quantization': 'int8'})
    seen = []
    result = client.decode_parakeet('/x', 'en', 2, 'cpu', on_progress=lambda done, total: seen.append((done, total)))
    assert [s['text'] for s in result] == ['hello']
    assert seen == [(30.0, 30.0)]


def test_two_threads_decode_concurrently_and_get_their_own_segments(client):
    info = load(client)
    results = {}

    def run(name):
        segs, _ = decode(client, info, segments=20, delay_s=0.01, text=name)
        results[name] = [s.text for s in segs]

    threads = [threading.Thread(target=run, args=(n,)) for n in ('A', 'B')]
    for t in threads:
        t.start()
    for t in threads:
        t.join(WAIT_S)
        assert not t.is_alive()
    assert results == {'A': ['A'] * 20, 'B': ['B'] * 20}


@pytest.mark.parametrize('kind', ['oom', 'other'])
def test_decode_oom_and_other_keep_the_original_text(client, kind):
    info = load(client)
    with pytest.raises(RuntimeError) as err:
        decode(client, info, error=kind)
    assert not isinstance(err.value, (ModelLoadError, HelperCrashedError))
    assert str(err.value) == f'fake {kind}' and err.value.exc_type == 'FakeError'


def test_decode_unavailable_and_load_kind(client):
    info = load(client)
    with pytest.raises(LocalTranscriptionUnavailableError):
        decode(client, info, error='unavailable')
    with pytest.raises(RuntimeError) as err:
        decode(client, info, error='load')
    assert not isinstance(err.value, ModelLoadError)


def test_cancelled_frame_without_a_cancel_is_a_crash_not_a_user_cancel(client):
    info = load(client)
    with pytest.raises(HelperCrashedError):
        decode(client, info, error='cancelled')


@pytest.mark.parametrize('model,message,file_error', [
    ('fail-load', 'fake load failure', False),
    ('file-error-load', 'fake model file error', True),
    ('oom-load', protocol.LOAD_OOM_MESSAGE, False),
])
def test_load_errors_map_to_model_load_error(client, model, message, file_error):
    with pytest.raises(ModelLoadError) as err:
        load(client, model)
    assert str(err.value) == message and err.value.model_file_error is file_error
    assert not client.is_busy() and client.loaded_backend() is None


def test_load_unavailable_and_other(client):
    with pytest.raises(LocalTranscriptionUnavailableError):
        load(client, 'unavailable-load')
    with pytest.raises(RuntimeError) as err:
        load(client, 'other-load')
    assert not isinstance(err.value, ModelLoadError)
    assert str(err.value) == 'CUDA error: fake other load failure' and err.value.exc_type == 'RuntimeError'
    assert client.spawned[-1].poll() is not None


@pytest.mark.parametrize('fake', [{'stray_frame': True}, {'protocol_garbage': True}])
def test_bad_stdout_frames_kill_the_helper_as_a_crash(client, fake):
    info = load(client)
    with pytest.raises(HelperCrashedError) as err:
        segs, _ = decode(client, info, **fake)
        list(segs)
    assert not isinstance(err.value, HelperRestartedError)
    until(lambda: client.spawned[0].poll() is not None)
    assert load(client).fresh


def test_crash_mid_decode_raises_helper_crashed_and_next_call_recovers(client):
    info = load(client)
    segs, _ = decode(client, info, segments=5, exit_code=9, after=1)
    with pytest.raises(HelperCrashedError) as err:
        list(segs)
    assert 'exited with code 9' in str(err.value) and err.value.returncode == 9
    again = load(client)
    assert again.fresh and client.spawned[1].pid != client.spawned[0].pid
    assert [s.text for s in decode(client, again, segments=2)[0]] == ['hello'] * 2


def test_helper_killed_between_operations_is_replaced(client):
    info = load(client)
    os.kill(client.spawned[0].pid, signal.SIGKILL)
    until(lambda: not client.holds('local', requested()))
    with pytest.raises(HelperCrashedError) as err:
        decode(client, info)
    assert 'SIGKILL' in str(err.value)
    again = load(client)
    assert again.fresh and len(client.spawned) == 2


def test_exit_during_load_is_a_model_load_error(client):
    with pytest.raises(ModelLoadError) as err:
        load(client, 'crash-on-load')
    assert 'code 3' in str(err.value)
    assert not client.is_busy()


def test_spawn_failure_is_a_model_load_error():
    client = _make_client(['/nonexistent/helper-binary'])
    try:
        with pytest.raises(ModelLoadError):
            load(client)
        assert not client.is_busy() and client.loaded_backend() is None
    finally:
        _reap(client)


def test_reader_thread_failure_wakes_the_consumer(client, monkeypatch):
    def broken(stream):
        raise RuntimeError('reader bug')

    monkeypatch.setattr(helper.protocol, 'read_frame', broken)
    with pytest.raises(ModelLoadError):
        load(client)
    assert not client.is_busy()


def test_crash_message_never_triggers_the_oom_classifiers(client, caplog):
    info = load(client)
    caplog.set_level(logging.WARNING, logger='transcriber.helper')
    segs, _ = decode(client, info, segments=3, exit_code=7, after=1, stderr_text='CUDA error: out of memory oom')
    with pytest.raises(HelperCrashedError) as err:
        list(segs)
    assert is_transient_error(err.value)
    assert any('out of memory oom' in line for line in err.value.stderr_tail)
    assert any(r.levelno == logging.WARNING and 'out of memory oom' in r.getMessage() for r in caplog.records)


def test_crash_stderr_tail_on_the_exception_is_redacted(client):
    info = load(client)
    segs, _ = decode(client, info, segments=3, exit_code=7, after=1,
                     stderr_text='fetch https://example.com/a.mp3?token=SECRETVALUE failed')
    with pytest.raises(HelperCrashedError) as err:
        list(segs)
    assert any('example.com/a.mp3' in line for line in err.value.stderr_tail)
    assert not any('SECRETVALUE' in line for line in err.value.stderr_tail)


def test_user_cancel_reaches_the_helper_and_reraises_the_run_exception(client, cancel_context):
    info = load(client)
    pid = client.spawned[0].pid
    segs, _ = decode(client, info, segments=50, delay_s=0.5)
    cancel_context['armed'] = True
    with pytest.raises(UserCancelled):
        list(segs)
    cancel_context['armed'] = False
    assert client.spawned[0].pid == pid and client.spawned[0].poll() is None
    assert load(client).fresh is False
    assert not client.is_busy()
    assert len(list(decode(client, info, segments=2)[0])) == 2


def test_run_deadline_surfaces_as_the_timeout_not_a_helper_crash(client, monkeypatch):
    monkeypatch.setattr(processing_timeouts, 'get_hard_timeout', lambda: 100)
    ctx = run_context.begin('feed', 'ep1')
    ctx.llm_cancel_check = lambda: cancel._check_cancel(None, 'feed', 'ep1')
    ctx.llm_cancel_exceptions = cancel.STOP_EXCEPTIONS
    ctx.arm_deadline()
    try:
        info = load(client)
        pid = client.spawned[0].pid
        segs, _ = decode(client, info, segments=50, delay_s=0.5)
        ctx.started_at = time.monotonic() - 500
        with pytest.raises(cancel.ProcessingHardTimeout, match='hard timeout of 100s'):
            list(segs)
    finally:
        run_context.end(ctx)
    assert client.spawned[0].pid == pid and client.spawned[0].poll() is None
    assert not client.is_busy()


def test_helper_that_ignores_cancel_is_killed_after_the_grace_and_next_decode_restarts(client, cancel_context, monkeypatch):
    monkeypatch.setattr(helper, 'CANCEL_GRACE_S', 0.5)
    info = load(client)
    segs, _ = decode(client, info, segments=100, delay_s=0.3, ignore_cancel=True)
    cancel_context['armed'] = True
    with pytest.raises(UserCancelled):
        list(segs)
    cancel_context['armed'] = False
    assert client.spawned[0].poll() is not None
    again = load(client)
    assert again.fresh and len(list(decode(client, again, segments=2)[0])) == 2


def test_cancel_during_load_kills_the_helper_at_once(client, cancel_context):
    cancel_context['armed'] = True
    started = time.monotonic()
    with pytest.raises(UserCancelled):
        load(client, 'hang-load')
    assert time.monotonic() - started < 10
    assert client.spawned[0].poll() is not None and not client.is_busy()


def test_consumer_kills_a_silent_helper_at_the_hard_timeout(client, monkeypatch):
    monkeypatch.setattr(processing_timeouts, 'get_hard_timeout', lambda: 2)
    info = load(client)
    started = time.monotonic()
    with pytest.raises(HelperCrashedError) as err:
        decode(client, info, hang=True)
    assert 'of 2s' in str(err.value) and not isinstance(err.value, HelperRestartedError)
    assert time.monotonic() - started < 6
    assert client.spawned[0].poll() is not None
    again = load(client)
    assert again.fresh and len(list(decode(client, again, segments=1)[0])) == 1


def test_startup_deadline_applies_to_a_helper_that_never_answers_ping(monkeypatch, ignoring_client):
    monkeypatch.setattr(helper, 'START_DEADLINE_S', 1.0)
    with pytest.raises(ModelLoadError, match='did not start'):
        load(ignoring_client)
    assert ignoring_client.spawned[0].poll() is not None


def test_closing_the_generator_early_cancels_the_request(client):
    info = load(client)
    pid = client.spawned[0].pid
    segs, _ = decode(client, info, segments=200, delay_s=0.05)
    assert next(segs).text == 'hello'
    segs.close()
    assert client.spawned[0].poll() is None and client.spawned[0].pid == pid
    never_started, _ = decode(client, info, segments=200, delay_s=0.05)
    never_started.close()
    assert not client._helper.pending
    assert len(list(decode(client, info, segments=2)[0])) == 2


def test_abandoning_the_generator_cancels_the_request(client):
    info = load(client)
    segs, _ = decode(client, info, segments=200, delay_s=0.05)
    next(segs)
    del segs
    gc.collect()
    until(lambda: not client._helper.pending)
    assert client.spawned[0].poll() is None
    assert len(list(decode(client, info, segments=2)[0])) == 2


def test_consumer_poll_matches_the_transcriber_interval():
    assert ORIGINAL_POLL_S == transcriber.CANCEL_CHECK_INTERVAL_SECONDS


def test_helper_cancelling_on_its_own_is_a_crash(client):
    info = load(client)
    segs, _ = decode(client, info, segments=100, delay_s=0.1)
    next(segs)
    os.kill(client.spawned[0].pid, signal.SIGTERM)
    with pytest.raises(HelperCrashedError):
        list(segs)


def test_unload_lets_the_other_request_finish_and_a_stale_handle_never_reaches_a_new_helper(client):
    info = load(client)
    first = client.spawned[0]
    thread, out, started = slow_decode(client, info, segments=20, delay_s=0.02)
    wait_started(started, out)
    assert client.terminate('oom') is True
    thread.join(WAIT_S)
    assert out['value'] == ['hello'] * 20
    until(lambda: first.poll() is not None)
    fresh = load(client)
    assert fresh.fresh and fresh.generation != info.generation
    sent = []
    real_send = client._send
    client._send = lambda h, frame, data=None: sent.append(frame) or real_send(h, frame, data)
    with pytest.raises(HelperRestartedError) as err:
        decode(client, info)
    assert is_transient_error(err.value)
    assert sent == []
    until(lambda: sum(p.poll() is None for p in client.spawned) == 1)
    assert [s.text for s in decode(client, fresh, segments=1)[0]] == ['hello']


def test_unload_during_a_load_is_a_no_op_and_the_load_completes(client):
    thread, out = run_in_thread(lambda: load(client, 'slow-load', load_s=1.5))
    until(lambda: client.is_busy() and not client.is_loaded('local'))
    assert client.terminate('unload') is False
    thread.join(WAIT_S)
    assert out['value'].fresh and client.is_loaded('local')
    assert client.spawned[0].poll() is None and len(client.spawned) == 1


def test_shutdown_during_a_load_stops_the_loader(client):
    thread, out = run_in_thread(lambda: load(client, 'slow-load', load_s=20))
    until(lambda: client.is_busy() and not client.is_loaded('local'))
    started = time.monotonic()
    assert client.terminate('shutdown') is True
    thread.join(WAIT_S)
    assert not thread.is_alive()
    assert isinstance(out['exc'], (ModelLoadError, HelperRestartedError))
    assert time.monotonic() - started < 15
    until(lambda: all(p.poll() is not None for p in client.spawned) and not client.is_busy())


def test_terminate_without_a_helper_returns_false(client):
    assert client.terminate() is False


def test_terminate_ladder_escalates(monkeypatch, ignoring_client):
    monkeypatch.setattr(helper, 'EXIT_WAIT_S', 0.3)
    monkeypatch.setattr(helper, 'TERM_WAIT_S', 0.3)
    proc = ignoring_client._start_helper().proc
    assert proc in subprocess_registry._processes
    assert ignoring_client.terminate('unload') is True
    until(lambda: ignoring_client._current() is None)
    assert proc.returncode == -signal.SIGKILL
    assert proc.stdin.closed and proc.stdout.closed and proc.stderr.closed
    assert proc not in subprocess_registry._processes


def test_terminate_all_reaches_the_helper(client):
    load(client)
    proc = client.spawned[0]
    subprocess_registry.terminate_all(timeout=5)
    assert proc.poll() is not None


def test_stdin_close_ends_the_child(client):
    load(client)
    proc = client.spawned[0]
    proc.stdin.close()
    assert proc.wait(timeout=10) is not None


@pytest.mark.skipif(not os.path.isdir('/proc/self/fd'), reason='needs /proc')
def test_child_inherits_no_extra_file_descriptors(client, tmp_path):
    leaked = tmp_path / 'leader.lock'
    fd = os.open(leaked, os.O_CREAT | os.O_RDWR)
    os.set_inheritable(fd, True)
    try:
        info = load(client)
        segs, _ = decode(client, info, report=True)
        report = json.loads(list(segs)[0].text)
    finally:
        os.close(fd)
    assert set(report['fds']) <= {'0', '1', '2', '3'}
    assert str(leaked) not in report['fds'].values()


def test_environment_reaches_the_child(client, monkeypatch):
    for key in ('LD_LIBRARY_PATH', 'HF_HOME', 'HUGGINGFACE_HUB_CACHE', 'XDG_CACHE_HOME', 'ORT_LOG_LEVEL'):
        monkeypatch.setenv(key, os.environ.get(key) or f'/set/{key}')
    monkeypatch.setenv('PYTHONPATH', '/nonexistent')
    info = load(client)
    segs, _ = decode(client, info, report=True)
    report = json.loads(list(segs)[0].text)
    for key in ('LD_LIBRARY_PATH', 'HF_HOME', 'HUGGINGFACE_HUB_CACHE', 'XDG_CACHE_HOME', 'ORT_LOG_LEVEL'):
        assert report[key] == os.environ[key]
    assert report['PYTHONPATH'] == str(SRC)


def test_forwarded_log_lines_reach_the_parent_logger_with_redaction(client, caplog):
    records = []

    class Collect(logging.Handler):
        def emit(self, record):
            records.append(record.getMessage())

    handler = Collect()
    handler.addFilter(QueryStringRedactingFilter())
    fake_logger = logging.getLogger('helper.fake')
    fake_logger.addHandler(handler)
    caplog.set_level(logging.WARNING, logger='transcriber.helper')
    try:
        info = load(client)
        segs, _ = decode(client, info, segments=1, noise=True, log='fetch https://x.test/f?key=secret done',
                         log_exception='it broke')
        list(segs)
        client.terminate()
        until(lambda: client._current() is None)
    finally:
        fake_logger.removeHandler(handler)
    assert any('x.test' in m and 'secret' not in m for m in records)
    broke = [m for m in records if m.startswith('it broke')]
    assert len(broke) == 1 and 'Traceback' in broke[0] and 'ValueError: boom' in broke[0]
    assert any(r.name == 'transcriber.helper' and r.levelno == logging.WARNING
               and 'noise from print' in r.getMessage() for r in caplog.records)


def test_every_helper_log_path_is_scrubbed_like_a_direct_log_line(client, caplog):
    lines = []

    class Collect(logging.Handler):
        def emit(self, record):
            lines.append(self.format(record))

    handler = Collect()
    handler.setFormatter(SingleLineFormatter('%(name)s %(message)s'))
    handler.addFilter(QueryStringRedactingFilter())
    root = logging.getLogger()
    root.addHandler(handler)
    caplog.set_level(logging.INFO)
    try:
        info = load(client)
        segs, _ = decode(client, info, segments=3, exit_code=7, after=1, log='fetch https://x.test/f?key=SECRET1 done',
                         stderr_text='plain https://y.test/g?token=SECRET2 done')
        with pytest.raises(HelperCrashedError):
            list(segs)
        logging.getLogger('direct.check').warning('fetch https://x.test/f?key=SECRET3 done')
    finally:
        root.removeHandler(handler)
    text = '\n'.join(lines)
    assert 'SECRET' not in text
    for needle in ('x.test', 'y.test', 'stderr tail'):
        assert needle in text


def parakeet_language(**fake):
    return FAKE_PREFIX + json.dumps(fake)


def test_cancel_reaches_a_helper_that_streams_faster_than_the_poll(client, cancel_context):
    info = load(client)
    segs, _ = decode(client, info, segments=400, delay_s=0.01)
    count = 0
    with pytest.raises(UserCancelled):
        for _ in segs:
            count += 1
            if count == 5:
                cancel_context['armed'] = True
    cancel_context['armed'] = False
    assert count < 100


def test_cancel_reaches_a_parakeet_helper_that_sends_many_progress_frames(client, cancel_context):
    client.ensure_loaded('parakeet', {'device': 'cpu', 'model_dir': '/m', 'quantization': 'int8'})
    seen = []

    def progress(done, total):
        seen.append(done)
        if len(seen) == 5:
            cancel_context['armed'] = True

    with pytest.raises(UserCancelled):
        client.decode_parakeet('/x', parakeet_language(windows=400, delay_s=0.01), 2, 'cpu', on_progress=progress)
    cancel_context['armed'] = False
    assert len(seen) < 100


def test_chatty_helper_is_killed_at_the_hard_timeout_of_the_whole_request(client, monkeypatch):
    monkeypatch.setattr(processing_timeouts, 'get_hard_timeout', lambda: 2)
    info = load(client)
    started = time.monotonic()
    segs, _ = decode(client, info, segments=1000, delay_s=0.01)
    with pytest.raises(HelperCrashedError) as err:
        list(segs)
    text = str(err.value)
    assert 'hard timeout' in text and 'of 2s' in text and 'no progress' not in text
    assert not isinstance(err.value, HelperRestartedError)
    assert is_transient_error(err.value)
    assert time.monotonic() - started < 6
    assert client.spawned[0].poll() is not None


def test_client_uses_the_real_hard_timeout_setting(client, monkeypatch, tmp_path):
    from database import Database
    monkeypatch.setattr(processing_timeouts, 'get_hard_timeout', REAL_HARD_TIMEOUT)
    monkeypatch.setenv('DATA_DIR', str(tmp_path))
    monkeypatch.setattr(Database, '_instance', None)
    Database().set_setting('processing_hard_timeout_seconds', '2')
    processing_timeouts.invalidate_cache()
    try:
        info = load(client)
        started = time.monotonic()
        with pytest.raises(HelperCrashedError) as err:
            decode(client, info, hang=True)
        assert 'of 2s' in str(err.value) and time.monotonic() - started < 6
    finally:
        processing_timeouts.invalidate_cache()


@pytest.mark.parametrize('method', ['whisper', 'parakeet'])
def test_unencodable_request_leaves_nothing_pending(client, method):
    if method == 'whisper':
        info = load(client)
        with pytest.raises(TypeError):
            client.decode_whisper('whisper_batched', '/x', None, {'bad': object()}, info.generation)
    else:
        client.ensure_loaded('parakeet', {'device': 'cpu', 'model_dir': '/m', 'quantization': 'int8'})
        with pytest.raises(TypeError):
            client.decode_parakeet('/x', None, object(), 'cpu')
    assert not client.is_busy() and not client._helper.pending


def _drop_while_holding_write_lock(helper_obj, holder):
    done = threading.Event()

    def drop():
        with helper_obj.write_lock:
            holder.clear()
            gc.collect()
        done.set()

    thread = threading.Thread(target=drop, daemon=True)
    thread.start()
    return done, thread


def test_dropping_a_stream_on_a_thread_holding_the_write_lock_does_not_deadlock(client):
    info = load(client)
    pid = client.spawned[0].pid
    holder = [decode(client, info, segments=200, delay_s=0.05)[0]]
    done, thread = _drop_while_holding_write_lock(client._current(), holder)
    assert done.wait(5), 'dropping the stream blocked'
    thread.join(5)
    until(lambda: not client._helper.pending)
    assert client.spawned[0].pid == pid and client.spawned[0].poll() is None
    assert len(list(decode(client, info, segments=2)[0])) == 2


def test_dropping_a_stream_never_waits_for_the_cancel_grace(client, monkeypatch):
    # A long grace keeps a slow gc pass on a loaded runner from reading as a wait.
    monkeypatch.setattr(helper, 'CANCEL_GRACE_S', 30.0)
    info = load(client)
    holder = [decode(client, info, segments=100, delay_s=0.3, ignore_cancel=True)[0]]
    started = time.monotonic()
    holder.clear()
    gc.collect()
    assert time.monotonic() - started < 10


def test_abandoned_stream_whose_helper_ignores_cancel_gets_the_helper_killed(client, monkeypatch):
    monkeypatch.setattr(helper, 'CANCEL_GRACE_S', 0.5)
    info = load(client)
    holder = [decode(client, info, segments=100, delay_s=0.3, ignore_cancel=True)[0]]
    holder.clear()
    gc.collect()
    until(lambda: client.spawned[0].poll() is not None, timeout=10)
    assert load(client).fresh


def test_close_from_the_reader_thread_does_not_block(client, monkeypatch):
    monkeypatch.setattr(helper, 'CANCEL_GRACE_S', 5.0)
    info = load(client)
    segs, _ = decode(client, info, segments=100, delay_s=0.3, ignore_cancel=True)
    helper_obj = client._current()
    outcome = {}
    real_route = client._route

    def route(h, frame):
        if frame.get('ev') == 'segment' and not outcome:
            started = time.monotonic()
            segs.close()
            outcome['took'] = time.monotonic() - started
        return real_route(h, frame)

    monkeypatch.setattr(client, '_route', route)
    until(lambda: 'took' in outcome, timeout=10)
    assert outcome['took'] < 1.0
    assert helper_obj is client._current()


def test_stderr_reader_survives_a_line_that_breaks_the_log_parser(client):
    info = load(client)
    helper_obj = client._current()
    list(decode(client, info, segments=1, stderr_text='@log ' + '[' * 20000)[0])
    list(decode(client, info, segments=1, stderr_text='after the bad line')[0])
    until(lambda: 'after the bad line' in helper_obj.stderr_tail)
    assert helper_obj.threads[1].is_alive()


def test_ansi_escapes_are_stripped_from_stderr_log_and_tail(client, caplog):
    caplog.set_level(logging.WARNING)
    info = load(client)
    helper_obj = client._current()
    clean = '2026 [W:onnxruntime] Some nodes were not assigned to the preferred execution providers'
    list(decode(client, info, segments=1, stderr_text='\x1b[0;93m' + clean + '\x1b[m')[0])
    until(lambda: any(r.levelno == logging.WARNING
                      and r.getMessage() == f'transcription helper stderr: {clean}'
                      for r in caplog.records))
    assert clean in helper_obj.stderr_tail


def test_onnxruntime_gpu_discovery_line_is_logged_at_info_and_kept_in_tail(client, caplog):
    caplog.set_level(logging.INFO)
    info = load(client)
    helper_obj = client._current()
    clean = '2026 [W:onnxruntime:Default, device_discovery.cc:325 DiscoverDevicesForPlatform] GPU device discovery failed'
    list(decode(client, info, segments=1, stderr_text='\x1b[0;93m' + clean + '\x1b[m')[0])
    message = f'transcription helper stderr: {clean}'
    until(lambda: any(r.getMessage() == message for r in caplog.records))
    assert [r.levelno for r in caplog.records if r.getMessage() == message] == [logging.INFO]
    assert clean in helper_obj.stderr_tail


def test_over_long_stderr_line_is_one_truncated_plain_line_never_a_log_fragment(client, caplog):
    caplog.set_level(logging.WARNING)
    info = load(client)
    helper_obj = client._current()
    fragment = '@log {"level": 30, "logger": "bogus.frag", "msg": "hi"}'
    list(decode(client, info, segments=1, stderr_text='x' * helper.STDERR_READ_MAX + fragment)[0])
    list(decode(client, info, segments=1, stderr_text='marker line')[0])
    until(lambda: 'marker line' in helper_obj.stderr_tail)
    long_lines = [line for line in helper_obj.stderr_tail if line.startswith('xxxx')]
    assert len(long_lines) == 1 and len(long_lines[0]) <= helper.STDERR_LINE_MAX
    assert not any(line.startswith('@log') for line in helper_obj.stderr_tail)
    assert not any(r.name == 'bogus.frag' for r in caplog.records)


def test_over_long_log_looking_line_is_plain_text_never_a_record(client, caplog):
    caplog.set_level(logging.WARNING)
    info = load(client)
    helper_obj = client._current()
    head, tail = '@log {"level": 30, "logger": "bogus.frag", "msg": "', '"}'
    # the first read chunk is a complete valid record; the line only ends past the cap
    record = head + 'a' * (helper.STDERR_READ_MAX - len(head) - len(tail)) + tail
    assert len(record) == helper.STDERR_READ_MAX
    list(decode(client, info, segments=1, stderr_text=record + 'more text after the record')[0])
    list(decode(client, info, segments=1, stderr_text='marker line')[0])
    until(lambda: 'marker line' in helper_obj.stderr_tail)
    assert any(line.startswith(head) and len(line) <= helper.STDERR_LINE_MAX for line in helper_obj.stderr_tail)
    assert not any(r.name == 'bogus.frag' for r in caplog.records)


def test_a_crash_is_reported_as_a_crash_even_if_another_thread_retires_the_helper_first(client, monkeypatch):
    info = load(client)
    real = HelperClient._fail_pending

    def slow_fail_pending(helper_obj):
        if threading.current_thread().name == 'transcription-helper-io':
            time.sleep(0.5)
        real(helper_obj)

    monkeypatch.setattr(HelperClient, '_fail_pending', staticmethod(slow_fail_pending))
    segs, _ = decode(client, info, segments=5, delay_s=0.2, exit_code=9, after=1)
    outcome = {}

    def consume():
        try:
            list(segs)
        except Exception as exc:
            outcome['exc'] = exc

    thread = threading.Thread(target=consume)
    thread.start()
    until(lambda: client.spawned[0].poll() is not None)
    load(client, beam=5)
    thread.join(WAIT_S)
    assert isinstance(outcome['exc'], HelperCrashedError)
    assert not isinstance(outcome['exc'], HelperRestartedError)


def _load_with_slow_prepare(client):
    gate, entered, outcome = threading.Event(), threading.Event(), {}

    def prepare():
        entered.set()
        gate.wait(WAIT_S)
        return {}

    def loader():
        try:
            outcome['info'] = client.ensure_loaded('local', requested(), prepare=prepare)
        except Exception as exc:
            outcome['exc'] = exc

    thread = threading.Thread(target=loader)
    thread.start()
    assert entered.wait(WAIT_S)
    return thread, gate, outcome


def test_unload_while_prepare_is_slow_is_a_no_op_and_the_loader_still_spawns(client):
    thread, gate, outcome = _load_with_slow_prepare(client)
    try:
        started = time.monotonic()
        assert client.terminate('unload') is False
        assert time.monotonic() - started < 1.0
    finally:
        gate.set()
    thread.join(WAIT_S)
    assert not thread.is_alive() and 'exc' not in outcome
    assert outcome['info'].fresh and len(client.spawned) == 1 and client.is_loaded('local')


def test_shutdown_while_prepare_is_slow_stops_the_loader_before_it_spawns(client):
    thread, gate, outcome = _load_with_slow_prepare(client)
    try:
        started = time.monotonic()
        client.terminate('shutdown')
        assert time.monotonic() - started < 1.0
    finally:
        gate.set()
    thread.join(WAIT_S)
    assert not thread.is_alive()
    assert isinstance(outcome['exc'], HelperRestartedError)
    assert client.spawned == []
    with pytest.raises(HelperRestartedError):
        load(client)


def _terminate_at_the_load_tail(client, monkeypatch, reason):
    real = client._start_and_load
    seen = []

    def load_then_terminate(*args, **kwargs):
        info = real(*args, **kwargs)
        thread = threading.Thread(target=lambda: seen.append(client.terminate(reason)))
        thread.start()
        thread.join(5)
        return info

    monkeypatch.setattr(client, '_start_and_load', load_then_terminate)
    return seen


def test_unload_at_the_load_tail_is_a_no_op(client, monkeypatch):
    seen = _terminate_at_the_load_tail(client, monkeypatch, 'unload')
    assert load(client).fresh and seen == [False]
    assert client.is_loaded('local') and client.spawned[0].poll() is None


def test_shutdown_at_the_load_tail_discards_the_helper_it_just_loaded(client, monkeypatch):
    seen = _terminate_at_the_load_tail(client, monkeypatch, 'shutdown')
    with pytest.raises(HelperRestartedError):
        load(client)
    assert seen == [True]
    assert client.spawned[0].poll() is not None and client.loaded_backend() is None
    monkeypatch.delattr(client, '_start_and_load')
    with pytest.raises(HelperRestartedError):
        load(client)
    assert len(client.spawned) == 1


def test_failed_thread_start_after_popen_kills_waits_and_unregisters(client, monkeypatch):
    real_start = threading.Thread.start

    def start(self):
        if self.name == 'transcription-helper-io' and self._target == client._read_stdout:
            raise RuntimeError("can't start new thread")
        return real_start(self)

    monkeypatch.setattr(threading.Thread, 'start', start)
    with pytest.raises(ModelLoadError):
        load(client)
    proc = client.spawned[0]
    assert proc.returncode is not None
    assert proc not in subprocess_registry._processes
    assert proc.stdin.closed and proc.stdout.closed and proc.stderr.closed


def test_terminate_completes_while_the_writer_is_blocked_on_a_helper_that_stopped_reading(monkeypatch, ignoring_client):
    monkeypatch.setattr(helper, 'EXIT_WAIT_S', 0.3)
    monkeypatch.setattr(helper, 'TERM_WAIT_S', 0.3)
    helper_obj = ignoring_client._start_helper()
    writer = threading.Thread(
        target=lambda: ignoring_client._send(helper_obj, {'op': 'decode', 'id': 1, 'blob': 'x' * 400000}), daemon=True)
    writer.start()
    until(lambda: helper_obj.write_lock.locked())
    time.sleep(0.3)
    started = time.monotonic()
    done = threading.Event()
    threading.Thread(target=lambda: (ignoring_client.terminate('unload'), done.set()), daemon=True).start()
    assert done.wait(8), 'terminate blocked behind the stdin writer'
    assert time.monotonic() - started < 8
    writer.join(5)
    assert not writer.is_alive()
    assert helper_obj.proc.poll() is not None


def test_unload_during_a_slow_decode_lets_it_finish_then_stops_the_process(client):
    info = load(client)
    proc = client.spawned[0]
    thread, out, started = slow_decode(client, info, segments=20, delay_s=0.05)
    wait_started(started, out)
    began = time.monotonic()
    assert client.terminate('unload') is True
    assert time.monotonic() - began < 0.5
    thread.join(WAIT_S)
    assert out['value'] == ['hello'] * 20
    until(lambda: proc.poll() is not None)
    until(lambda: proc not in subprocess_registry._processes and not client.is_busy())


def test_values_during_a_drain(client):
    info = load(client)
    thread, out, started = slow_decode(client, info, segments=20, delay_s=0.05)
    wait_started(started, out)
    assert client.is_loaded('local') and client.holds('local', requested()) and client.is_busy()
    assert client.terminate('unload') is True
    assert not client.is_loaded('local') and not client.holds('local', requested())
    assert client.loaded_backend() is None and client.current_model() is None
    assert client.is_busy()
    thread.join(WAIT_S)
    assert out['value'] == ['hello'] * 20
    until(lambda: client._current() is None)
    assert not client.is_busy() and client.terminate('unload') is False


def test_config_change_during_a_slow_decode_waits_for_it_and_never_overlaps(client):
    info = load(client)
    first = client.spawned[0]
    thread, out, started = slow_decode(client, info, segments=20, delay_s=0.05)
    wait_started(started, out)
    with LiveSampler(client) as sampler:
        loader, loaded = run_in_thread(lambda: load(client, beam=5))
        thread.join(WAIT_S)
        loader.join(WAIT_S)
    assert out['value'] == ['hello'] * 20
    new = loaded['value']
    assert new.fresh and new.generation != info.generation
    assert loaded['at'] >= out['at'] and first.poll() is not None
    assert sampler.max_alive == 1 and sampler.max_registered == 1
    assert [s.text for s in decode(client, new, segments=2)[0]] == ['hello'] * 2


def test_backend_switch_during_a_decode_waits_for_it_and_never_overlaps(client):
    info = load(client)
    first = client.spawned[0]
    thread, out, started = slow_decode(client, info, segments=20, delay_s=0.05)
    wait_started(started, out)
    with LiveSampler(client) as sampler:
        loader, loaded = run_in_thread(lambda: client.ensure_loaded(
            'parakeet', {'device': 'cpu', 'model_dir': '/m', 'quantization': 'int8'}))
        thread.join(WAIT_S)
        loader.join(WAIT_S)
    assert out['value'] == ['hello'] * 20
    assert loaded['value'].fresh and loaded['at'] >= out['at'] and first.poll() is not None
    assert sampler.max_alive == 1 and sampler.max_registered == 1
    assert [s['text'] for s in client.decode_parakeet('/x', 'en', 1, 'cpu')] == ['hello']


def test_a_decode_that_fails_and_unloads_does_not_disturb_the_other_decode(client):
    info = load(client)
    thread, out, started = slow_decode(client, info, segments=20, delay_s=0.05)
    wait_started(started, out)

    def failing():
        try:
            decode(client, info, error='other')
        except RuntimeError:
            client.terminate('unload')
            return 'unloaded'

    other, failed = run_in_thread(failing)
    other.join(WAIT_S)
    thread.join(WAIT_S)
    assert failed['value'] == 'unloaded'
    assert out['value'] == ['hello'] * 20


def test_a_stale_whisper_proxy_reloads_and_resubmits_once_the_old_helper_drains(client):
    info = load(client)
    first = client.spawned[0]
    proxy = HelperPipeline(client, info.generation, reload=lambda: load(client).generation)
    thread, out, started = slow_decode(client, info, segments=20, delay_s=0.05)
    wait_started(started, out)
    assert client.terminate('unload') is True
    segs, hinfo = proxy.transcribe('/x', None, fake={'segments': 2})
    assert [s.text for s in segs] == ['hello'] * 2
    thread.join(WAIT_S)
    assert out['value'] == ['hello'] * 20
    assert len(client.spawned) == 2 and first.poll() is not None


def test_a_stale_whisper_proxy_gives_up_after_three_attempts(client):
    info = load(client)
    reloads = []

    def reload():
        reloads.append(1)
        fresh = load(client)
        client.terminate('unload')
        return fresh.generation

    proxy = HelperPipeline(client, info.generation, reload=reload)
    client.terminate('unload')
    with pytest.raises(HelperRestartedError):
        proxy.transcribe('/x', None, fake={'segments': 1})
    assert len(reloads) == 2


def test_a_stale_proxy_without_a_reload_raises_restarted(client):
    info = load(client)
    client.terminate('unload')
    with pytest.raises(HelperRestartedError):
        HelperPipeline(client, info.generation).transcribe('/x', None)


def test_a_retiring_helper_that_hangs_is_killed_at_the_hard_deadline_and_the_loader_proceeds(client, monkeypatch):
    monkeypatch.setattr(processing_timeouts, 'get_hard_timeout', lambda: 2)
    info = load(client)
    first = client.spawned[0]
    thread, out = run_in_thread(lambda: list(decode(client, info, hang=True)[0]))
    until(lambda: in_flight(client))
    assert client.terminate('unload') is True
    began = time.monotonic()
    new = load(client, beam=5)
    thread.join(WAIT_S)
    assert isinstance(out['exc'], HelperCrashedError) and not isinstance(out['exc'], HelperRestartedError)
    assert new.fresh and first.poll() is not None
    assert 1.0 < time.monotonic() - began < 10


def test_the_loader_enforces_the_hard_deadline_for_a_request_nobody_is_reading(client, monkeypatch):
    monkeypatch.setattr(processing_timeouts, 'get_hard_timeout', lambda: 2)
    load(client)
    first = client.spawned[0]
    fields = {'op': 'decode', 'mode': 'whisper_batched', 'audio_path': '/x', 'language': None,
              'options': {'fake': {'hang': True}}}
    client._submit(client._current(), 'decode', fields)
    assert client.terminate('unload') is True
    began = time.monotonic()
    new = load(client, beam=5)
    assert new.fresh and first.poll() is not None
    assert 1.0 < time.monotonic() - began < 10


def test_a_retiring_helper_that_crashes_fails_its_decode_and_the_loader_proceeds(client):
    info = load(client)
    first = client.spawned[0]
    thread, out = run_in_thread(
        lambda: list(decode(client, info, segments=5, delay_s=0.1, exit_code=9, after=2)[0]))
    until(lambda: in_flight(client))
    assert client.terminate('unload') is True
    new = load(client, beam=5)
    thread.join(WAIT_S)
    assert isinstance(out['exc'], HelperCrashedError) and not isinstance(out['exc'], HelperRestartedError)
    assert out['exc'].returncode == 9
    assert new.fresh and first.poll() is not None


def test_cancel_while_waiting_for_a_drain_raises_the_cancel_and_the_decode_finishes(client, cancel_context):
    info = load(client)
    first = client.spawned[0]
    thread, out, started = slow_decode(client, info, segments=30, delay_s=0.05)
    wait_started(started, out)
    assert client.terminate('unload') is True
    timer = threading.Timer(0.4, lambda: cancel_context.update(armed=True))
    timer.start()
    try:
        with pytest.raises(UserCancelled):
            load(client, beam=5)
    finally:
        timer.cancel()
        cancel_context['armed'] = False
    thread.join(WAIT_S)
    assert out['value'] == ['hello'] * 30
    until(lambda: first.poll() is not None)


def test_shutdown_kills_a_decode_in_flight_at_once(client):
    info = load(client)
    thread, out, started = slow_decode(client, info, segments=200, delay_s=0.05)
    wait_started(started, out)
    began = time.monotonic()
    assert client.terminate('shutdown') is True
    thread.join(5)
    assert isinstance(out['exc'], HelperCrashedError) and not isinstance(out['exc'], HelperRestartedError)
    assert time.monotonic() - began < 3
    until(lambda: client.spawned[0].poll() is not None)


def test_terminate_all_during_a_drain_fails_the_decode_as_a_crash(client):
    info = load(client)
    proc = client.spawned[0]
    thread, out, started = slow_decode(client, info, segments=200, delay_s=0.05)
    wait_started(started, out)
    assert client.terminate('unload') is True
    subprocess_registry.terminate_all(timeout=5)
    thread.join(WAIT_S)
    assert isinstance(out['exc'], HelperCrashedError) and not isinstance(out['exc'], HelperRestartedError)
    until(lambda: proc.poll() is not None and proc not in subprocess_registry._processes)


def test_two_threads_terminating_a_draining_helper_stop_it_once(client, monkeypatch):
    unregistered = []
    real = subprocess_registry.unregister
    monkeypatch.setattr(subprocess_registry, 'unregister', lambda proc: unregistered.append(proc) or real(proc))
    info = load(client)
    proc = client.spawned[0]
    thread, out, started = slow_decode(client, info, segments=20, delay_s=0.05)
    wait_started(started, out)
    results = []
    callers = [threading.Thread(target=lambda: results.append(client.terminate('unload'))) for _ in range(2)]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join(WAIT_S)
    thread.join(WAIT_S)
    assert results == [True, True] and out['value'] == ['hello'] * 20
    until(lambda: proc.poll() is not None and proc in unregistered)
    assert unregistered.count(proc) == 1


def test_a_decode_that_ends_with_an_error_while_the_helper_retires_still_drains_it(client):
    info = load(client)
    proc = client.spawned[0]
    thread, out = run_in_thread(lambda: decode(client, info, error='other'))
    until(lambda: in_flight(client) or 'exc' in out)
    client.terminate('unload')
    thread.join(WAIT_S)
    assert isinstance(out['exc'], RuntimeError) and not isinstance(out['exc'], HelperCrashedError)
    until(lambda: proc.poll() is not None)
    assert load(client).fresh


HOSTILE_TEXT = 'killed: out of memory in cuda, oom, status 400 '


@pytest.mark.parametrize('exc_type', [HelperCrashedError, HelperRestartedError])
def test_a_helper_failure_is_transient_and_never_a_memory_error_whatever_its_text(exc_type):
    exc = exc_type(HOSTILE_TEXT)
    assert is_transient_error(exc) is True
    assert mentions_memory_failure(exc, 'out of memory', 'oom', 'cuda', 'killed') is False
    assert mentions_memory_failure(RuntimeError(HOSTILE_TEXT), 'out of memory') is True


def test_the_hard_timeout_is_transient_by_type():
    assert is_transient_error(ProcessingHardTimeout(7200)) is True


def cancellable_thread(fn, flag):
    """Run fn on its own thread inside a run whose cancel check raises once flag is set."""
    def run():
        ctx = run_context.begin('feed', 'ep-thread')

        def check():
            if flag.is_set():
                raise UserCancelled()

        ctx.llm_cancel_check = check
        ctx.llm_cancel_exceptions = (UserCancelled,)
        try:
            return fn()
        finally:
            run_context.end(ctx)

    return run_in_thread(run)


def test_a_cancelled_loader_waiting_for_the_client_lock_raises_within_two_polls(client):
    holder, held = run_in_thread(lambda: load(client, 'slow-load', load_s=6))
    until(lambda: client.is_busy() and not client.is_loaded('local'))
    flag = threading.Event()
    waiter, out = cancellable_thread(lambda: load(client, 'ok2'), flag)
    began = time.monotonic()
    flag.set()
    waiter.join(WAIT_S)
    assert isinstance(out['exc'], UserCancelled)
    assert out['at'] - began < 2 * helper.CONSUMER_POLL_SECONDS + 1.2
    holder.join(WAIT_S)
    assert held['value'].fresh and client.is_loaded('local') and len(client.spawned) == 1


def test_cancel_with_another_live_decode_spares_it_and_the_helper(client, monkeypatch):
    monkeypatch.setattr(helper, 'CANCEL_GRACE_S', 0.5)
    info = load(client)
    flag = threading.Event()
    started = threading.Event()

    def cancelled_run():
        segs, _ = decode(client, info, segments=40, delay_s=0.1, ignore_cancel=True)
        for _seg in segs:
            started.set()

    a_thread, a_out = cancellable_thread(cancelled_run, flag)
    wait_started(started, a_out)
    b_thread, b_out, b_started = slow_decode(client, info, segments=60, delay_s=0.05)
    wait_started(b_started, b_out)
    flag.set()
    a_thread.join(WAIT_S)
    assert isinstance(a_out['exc'], UserCancelled)
    assert not b_out and client.spawned[0].poll() is None
    b_thread.join(WAIT_S)
    assert b_out['value'] == ['hello'] * 60
    assert len(client.spawned) == 1 and client.spawned[0].poll() is None
    until(lambda: not in_flight(client))
    assert len(list(decode(client, info, segments=2)[0])) == 2


@pytest.mark.parametrize('how', ['close', 'drop'])
def test_giving_up_a_stream_the_helper_ignores_spares_the_other_decode(client, monkeypatch, how):
    monkeypatch.setattr(helper, 'CANCEL_GRACE_S', 0.5)
    info = load(client)
    segs, _ = decode(client, info, segments=40, delay_s=0.1, ignore_cancel=True)
    next(segs)
    b_thread, b_out, b_started = slow_decode(client, info, segments=60, delay_s=0.05)
    wait_started(b_started, b_out)
    if how == 'close':
        segs.close()
    else:
        del segs
        gc.collect()
    b_thread.join(WAIT_S)
    assert b_out['value'] == ['hello'] * 60
    assert len(client.spawned) == 1 and client.spawned[0].poll() is None


def test_two_cancelled_requests_on_a_helper_that_ignores_cancel_kill_it_once(client, monkeypatch):
    monkeypatch.setattr(helper, 'CANCEL_GRACE_S', 0.5)
    kills = []
    real_signal = subprocess_registry.signal_process
    # a send that fails on the dead pipe calls _kill again; only a signal reaching a live process counts
    monkeypatch.setattr(subprocess_registry, 'signal_process',
                        lambda proc, sig: (kills.append(sig) if sig == signal.SIGKILL and proc.poll() is None else None,
                                           real_signal(proc, sig)))
    info = load(client)
    flag = threading.Event()
    started = [threading.Event(), threading.Event()]

    def run(index):
        segs, _ = decode(client, info, segments=100, delay_s=0.1, ignore_cancel=True)
        for _seg in segs:
            started[index].set()

    runs = [cancellable_thread(lambda i=i: run(i), flag) for i in range(2)]
    for index, (_thread, out) in enumerate(runs):
        wait_started(started[index], out)
    flag.set()
    for thread, out in runs:
        thread.join(WAIT_S)
        assert isinstance(out['exc'], UserCancelled)
    assert len(kills) == 1
    until(lambda: client.spawned[0].poll() is not None)


def test_a_second_kill_of_the_same_helper_sends_no_second_sigkill(client, monkeypatch):
    # the exit-frame write failing on the dying pipe calls _kill again before the process is reaped
    sent = []
    real_signal = subprocess_registry.signal_process
    monkeypatch.setattr(subprocess_registry, 'signal_process',
                        lambda proc, sig: (sent.append(sig), real_signal(proc, sig)))
    load(client)
    live = client._current()
    client._kill(live)
    client._kill(live)
    assert sent == [signal.SIGKILL]


def test_unload_of_an_idle_helper_returns_at_once_and_the_stop_runs_off_thread(monkeypatch, ignoring_client):
    monkeypatch.setattr(helper, 'EXIT_WAIT_S', 1.0)
    monkeypatch.setattr(helper, 'TERM_WAIT_S', 1.0)
    proc = ignoring_client._start_helper().proc
    began = time.monotonic()
    assert ignoring_client.terminate('unload') is True
    assert time.monotonic() - began < 0.5
    assert not ignoring_client.is_loaded('local') and ignoring_client._lock.acquire(blocking=False)
    ignoring_client._lock.release()
    until(lambda: proc.returncode == -signal.SIGKILL and ignoring_client._current() is None)


def test_a_drain_thread_that_cannot_start_stops_the_helper_inline_and_warns_each_time(client, monkeypatch, caplog):
    real_start = threading.Thread.start

    def start(self):
        if self.name == 'transcription-helper-drain':
            raise RuntimeError("can't start new thread")
        return real_start(self)

    monkeypatch.setattr(threading.Thread, 'start', start)
    with caplog.at_level(logging.WARNING, logger='transcriber.helper'):
        for _ in range(2):
            load(client)
            proc = client.spawned[-1]
            assert client.terminate('unload') is True
            assert proc.poll() is not None
    assert sum('drain thread' in r.getMessage() for r in caplog.records) >= 2


def test_shutdown_during_a_drain_wait_leaves_no_helper_and_the_waiter_raises(client):
    info = load(client)
    thread, out, started = slow_decode(client, info, segments=200, delay_s=0.05)
    wait_started(started, out)
    waiter, waiting = run_in_thread(lambda: load(client, 'ok2'))
    until(lambda: client._current() is not None and client._current().retiring == 'restart')
    assert client.terminate('shutdown') is True
    waiter.join(WAIT_S)
    assert isinstance(waiting['exc'], HelperRestartedError)
    thread.join(WAIT_S)
    assert len(client.spawned) == 1
    until(lambda: client.spawned[0].poll() is not None and client._current() is None)


def test_shutdown_with_no_helper_is_a_no_op_that_creates_nothing_and_stays_final(client):
    assert client.terminate('shutdown') is False
    assert client.spawned == [] and client._current() is None
    with pytest.raises(HelperRestartedError):
        load(client)
    assert client.spawned == []


def test_the_registry_after_the_client_shutdown_cannot_cause_a_respawn(client):
    info = load(client)
    thread, out, started = slow_decode(client, info, segments=200, delay_s=0.05)
    wait_started(started, out)
    waiter, waiting = run_in_thread(lambda: load(client, 'ok2'))
    until(lambda: client._current() is not None and client._current().retiring == 'restart')
    client.terminate('shutdown')
    subprocess_registry.terminate_all(timeout=5)
    waiter.join(WAIT_S)
    assert isinstance(waiting['exc'], HelperRestartedError)
    with pytest.raises(HelperRestartedError):
        load(client, 'ok3')
    assert len(client.spawned) == 1


def test_an_abandoned_stream_on_a_retiring_helper_ends_the_request_promptly(client):
    info = load(client)
    proc = client.spawned[0]
    segs, _ = decode(client, info, segments=200, delay_s=0.05)
    next(segs)
    assert client.terminate('unload') is True
    del segs
    gc.collect()
    until(lambda: proc.poll() is not None, timeout=5)
