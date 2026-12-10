"""Model lifetime through Transcriber and the facades, over the real client and the fake helper process."""
import json
import signal
import sys
import threading
import time
import types
from pathlib import Path

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('helper_lifetime_')

import main_app
import processing_timeouts
import parakeet_transcriber as pt
import run_context
import transcriber as transcriber_mod
from cancel import ProcessingCancelled
from transcriber import Transcriber, helper, local, remote
from transcriber.helper import HelperClient
from utils import subprocess_registry
from utils.errors import HelperRestartedError, ModelLoadError
from utils.limiter import ResizableLimiter

pytestmark = pytest.mark.helper_spawn

ROOT = Path(__file__).resolve().parents[2]
FAKE_MAIN = ROOT / 'tests' / 'helper_fake_main.py'
WAIT_S = 30.0
Whisper = local.WhisperModelSingleton
Parakeet = pt.ParakeetModelSingleton


def until(condition, timeout=WAIT_S):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError('condition never became true')


def fake_language(**fake):
    return 'fake:' + json.dumps(fake)


@pytest.fixture
def live(monkeypatch, tmp_path):
    monkeypatch.setenv('HELPER_FAKE_STATE', str(tmp_path))
    monkeypatch.setenv('HF_HOME', str(tmp_path))
    monkeypatch.setenv('WHISPER_DEVICE', 'cpu')
    monkeypatch.setattr(helper, 'CONSUMER_POLL_SECONDS', 0.2)
    monkeypatch.setattr(helper, 'CANCEL_GRACE_S', 3.0)
    monkeypatch.setattr(helper, 'EXIT_WAIT_S', 3.0)
    monkeypatch.setattr(helper, 'TERM_WAIT_S', 1.0)
    monkeypatch.setattr(processing_timeouts, 'get_hard_timeout', lambda: 7200)
    client = HelperClient(command=[sys.executable, '-u', str(FAKE_MAIN)], src_dir=str(ROOT / 'src'))
    env = types.SimpleNamespace(client=client, spawned=[], alive_at_spawn=[], model='ok', compute='int8')
    real_spawn = client._spawn

    def spawn():
        env.alive_at_spawn.append(sum(p.poll() is None for p in env.spawned))
        env.spawned.append(real_spawn())
        return env.spawned[-1]

    client._spawn = spawn
    monkeypatch.setattr(helper, '_client', client)
    monkeypatch.setattr(local, 'local_transcription_available', lambda backend: True)
    monkeypatch.setattr(local, 'clear_gpu_memory', lambda: None)
    monkeypatch.setattr(transcriber_mod, 'clear_gpu_memory', lambda: None)
    monkeypatch.setattr(Whisper, 'get_configured_model', classmethod(lambda cls: env.model))
    monkeypatch.setattr(Whisper, '_needs_reload', False)
    monkeypatch.setattr(Parakeet, '_needs_reload', False)
    monkeypatch.setattr(transcriber_mod.settings, '_get_whisper_compute_type', lambda: env.compute)
    monkeypatch.setattr(transcriber_mod.settings, '_get_whisper_cpu_threads', lambda: 2)
    monkeypatch.setattr(transcriber_mod.settings, 'parakeet_cpu_workers', lambda: 1)
    monkeypatch.setattr(transcriber_mod.segments, 'filter_hallucinations', lambda segs: segs)
    monkeypatch.setattr(pt, '_restore_backup', lambda model_dir: None)
    monkeypatch.setattr(pt, '_fetch_model_files', lambda model_dir, quantization: (True, False))
    monkeypatch.setattr(pt, '_start_recheck', lambda model_dir, quantization: None)
    monkeypatch.setattr(Transcriber, 'get_audio_duration', lambda self, path: 60.0)
    monkeypatch.setattr(Transcriber, 'preprocess_audio', lambda self, path: None)
    yield env
    try:
        client.terminate('shutdown')
    finally:
        for proc in env.spawned:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)


def run(language='en', backend='local'):
    transcriber = Transcriber()
    settings = {'backend': backend, 'language': 'en', 'is_failover': False}
    return transcriber, transcriber._transcribe('/x.wav', language_override=language, whisper_settings=settings)


def make_idle(monkeypatch):
    monkeypatch.setattr(local, '_last_local_decode_at', time.monotonic() - 5000)
    monkeypatch.setattr(local, '_local_decode_count', 0)
    monkeypatch.setattr(local, '_local_probe_active', False)
    monkeypatch.setattr(local, '_GPU_ADMISSION_LIMITER', ResizableLimiter(1))
    monkeypatch.setattr(local, '_refresh_gpu_admission_limit', lambda: 1)
    monkeypatch.setattr(local.settings, 'local_model_idle_unload_seconds', lambda: 1800)


def test_oom_ladder_restarts_the_helper_with_a_fresh_process_and_halves_the_batch(live):
    transcriber, result = run(fake_language(fail_once='oom', error_text='cuda out of memory', echo_batch=True))
    assert [s['text'] for s in result] == ['4'] * 3
    assert len(live.spawned) == 2 and live.spawned[0].pid != live.spawned[1].pid
    assert live.alive_at_spawn == [0, 0]
    stats = transcriber.last_transcription_stats
    assert (stats['outcome'], stats['batch_size'], stats['retry_count'], stats['retry_succeeded']) == (
        'success', 4, 1, True)


def test_hard_timeout_ends_a_hung_decode_through_the_transcriber(live, monkeypatch):
    monkeypatch.setattr(processing_timeouts, 'get_hard_timeout', lambda: 1)
    unloads = []
    real_unload = local._unload_local_models
    monkeypatch.setattr(local, '_unload_local_models', lambda: unloads.append(1) or real_unload())
    transcriber, result = run(fake_language(hang=True))
    assert result is None
    assert transcriber.last_transcription_stats['outcome'] == 'failed'
    assert unloads == [1]
    until(lambda: live.spawned[0].poll() is not None)
    assert not live.client.is_loaded('local')


@pytest.fixture
def cancellable():
    ctx = run_context.begin('pod', 'ep1', run_id='run-1')
    state = {'armed': False}

    def check():
        if state['armed']:
            raise ProcessingCancelled()

    ctx.llm_cancel_check = check
    ctx.llm_cancel_exceptions = (ProcessingCancelled,)
    yield state
    run_context.end(ctx)


def test_user_cancel_during_a_whisper_decode_raises_cancelled_and_leaves_the_client_usable(live, cancellable):
    timer = threading.Timer(0.5, lambda: cancellable.update(armed=True))
    timer.start()
    try:
        with pytest.raises(ProcessingCancelled):
            run(fake_language(segments=100, delay_s=0.1))
    finally:
        timer.cancel()
        cancellable['armed'] = False
    assert len(live.spawned) == 1 and live.spawned[0].poll() is None
    until(lambda: not live.client.is_busy())
    _, result = run(fake_language(segments=2))
    assert len(result) == 2 and len(live.spawned) == 1


def test_a_failed_helper_load_inside_a_transcription_reaches_the_failover_trigger(live):
    live.model = 'crash-on-load'
    with pytest.raises(ModelLoadError) as err:
        run()
    assert remote.is_whisper_failover_trigger(err.value)


def test_idle_unload_ends_the_process_and_the_next_decode_starts_a_new_one(live, monkeypatch):
    Whisper.get_instance()
    first = live.spawned[0]
    make_idle(monkeypatch)
    assert local.unload_whisper_if_idle() is True
    assert not Whisper.is_loaded()
    until(lambda: first.poll() is not None)
    Whisper.get_instance()
    assert len(live.spawned) == 2 and live.spawned[1].pid != first.pid and live.alive_at_spawn == [0, 0]


def test_idle_unload_leaves_a_helper_whose_stream_is_still_being_read(live, monkeypatch):
    model, _ = Whisper.get_instance()
    segments, _ = model.transcribe('x.wav', language=fake_language(segments=40, delay_s=0.05))
    next(segments)
    make_idle(monkeypatch)
    assert local.unload_whisper_if_idle() is False
    assert live.spawned[0].poll() is None
    assert len(list(segments)) == 39
    until(lambda: not live.client.is_busy())
    assert local.unload_whisper_if_idle() is True


def test_idle_unload_leaves_a_first_run_model_load_to_finish(live, monkeypatch):
    live.model = 'slow-load'
    make_idle(monkeypatch)
    loader = threading.Thread(target=Whisper.get_instance, daemon=True)
    loader.start()
    until(lambda: live.client.is_busy())
    while loader.is_alive():
        assert local.unload_whisper_if_idle() is False
        assert Whisper.unload_model() is False
        time.sleep(0.05)
    assert Whisper.is_loaded() and len(live.spawned) == 1 and live.spawned[0].poll() is None


def test_unload_local_models_stops_whichever_backend_is_held(live):
    assert local._unload_local_models() is False
    Whisper.get_instance()
    assert local._unload_local_models() is True
    until(lambda: live.spawned[0].poll() is not None)
    Parakeet.get_instance()
    assert Parakeet.is_loaded() and not Whisper.is_loaded()
    assert local._unload_local_models() is True
    until(lambda: live.spawned[1].poll() is not None)
    assert local._unload_local_models() is False


def test_a_config_change_between_transcriptions_gives_a_new_pid_with_no_overlap(live):
    run()
    live.compute = 'float32'
    run()
    assert len(live.spawned) == 2 and live.spawned[0].pid != live.spawned[1].pid
    assert live.alive_at_spawn == [0, 0]
    assert live.spawned[0].poll() is not None and live.spawned[1].poll() is None


def test_a_marked_whisper_reload_gives_a_new_pid_with_no_overlap(live):
    Whisper.get_instance()
    Whisper.mark_for_reload()
    Whisper.get_instance()
    assert len(live.spawned) == 2 and live.alive_at_spawn == [0, 0]
    assert live.spawned[0].poll() is not None


def test_a_backend_switch_whisper_to_parakeet_and_back_never_overlaps(live):
    _, first = run(backend='local')
    _, second = run(backend='parakeet')
    _, third = run(backend='local')
    assert [len(first), len(second), len(third)] == [3, 1, 3]
    assert len({p.pid for p in live.spawned}) == 3 and live.alive_at_spawn == [0, 0, 0]
    assert [p.poll() is None for p in live.spawned] == [False, False, True]


def test_the_registry_alone_leaves_the_client_able_to_spawn_a_replacement(live):
    Whisper.get_instance()
    subprocess_registry.terminate_all(timeout=5)
    until(lambda: not Whisper.is_loaded())
    Whisper.get_instance()
    assert len(live.spawned) == 2 and Whisper.is_loaded()


def test_the_app_shutdown_stops_the_client_before_the_registry_and_nothing_respawns(live, monkeypatch):
    seen = []
    real_terminate_all = main_app.terminate_all

    def terminate_all(timeout):
        seen.append(live.client._closed)
        real_terminate_all(timeout=timeout)

    monkeypatch.setattr(main_app, 'terminate_all', terminate_all)
    monkeypatch.setattr(main_app.processing_queue, 'owned_active_run_ids', lambda: [])
    monkeypatch.setenv('MINUSPOD_SHUTDOWN_DRAIN_SECONDS', '1')
    monkeypatch.setattr(main_app, '_shutdown_started', False)
    monkeypatch.setattr(main_app, '_previous_signal_handlers', {})
    Whisper.get_instance()
    first = live.spawned[0]
    with pytest.raises(SystemExit):
        main_app.graceful_shutdown(signal.SIGTERM, None)
    main_app.shutdown_event.clear()
    assert seen == [True] and first.poll() is not None
    with pytest.raises(HelperRestartedError):
        Whisper.get_instance()
    with pytest.raises(HelperRestartedError):
        Parakeet.get_instance()
    assert len(live.spawned) == 1
