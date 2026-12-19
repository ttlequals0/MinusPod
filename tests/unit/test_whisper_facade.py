"""WhisperModelSingleton asks the helper client for the model and hands back proxies."""
import importlib.util
import logging
import sys
import threading
import time
from pathlib import Path

import pytest

from tests.app_bootstrap import bootstrap
bootstrap('whisper_facade_')

import config
import run_context
import transcriber
from transcriber import helper, local
from transcriber.helper import HelperClient, HelperInfo, HelperModel, HelperPipeline, LoadedInfo
from utils.errors import LocalTranscriptionUnavailableError
from utils.limiter import ResizableLimiter

Singleton = local.WhisperModelSingleton
ROOT = Path(__file__).resolve().parents[2]


def loaded_info(generation=1, fresh=True, fallback=None, model='small'):
    return LoadedInfo(backend='local', device='cpu', compute_type='int8', model=model,
                      fallback=fallback, providers=None, fresh=fresh, generation=generation)


class FakeClient:
    def __init__(self):
        self.loads = []
        self.decodes = []
        self.terminated = []
        self.backend = None
        self.model = None
        self.info = loaded_info()
        self.load_error = None
        self.terminate_result = True
        self.busy = [False]

    def ensure_loaded(self, backend, requested, request_extra=None, prepare=None, force=False):
        self.loads.append({'backend': backend, 'requested': requested,
                           'extra': request_extra, 'force': force})
        if self.load_error is not None:
            raise self.load_error
        return self.info

    def decode_whisper(self, mode, path, language, options, generation):
        self.decodes.append((mode, path, language, options, generation))
        return iter(()), HelperInfo('en', 0.9)

    def loaded_backend(self):
        return self.backend

    def is_loaded(self, backend):
        return self.backend == backend

    def current_model(self):
        return self.model

    def is_busy(self):
        return self.busy.pop(0) if len(self.busy) > 1 else self.busy[0]

    def terminate(self, reason='unload'):
        self.terminated.append(reason)
        if self.terminate_result:
            self.backend = None
        return self.terminate_result


@pytest.fixture
def fake(monkeypatch):
    client = FakeClient()
    monkeypatch.setattr(helper, '_client', client)
    monkeypatch.setattr(local, 'local_transcription_available', lambda backend: True)
    monkeypatch.setattr(local, 'resolve_whisper_device', lambda: 'cpu')
    monkeypatch.setattr(local, 'whisper_device_is_auto', lambda: False)
    monkeypatch.setattr(local, 'get_gpu_memory_info', lambda: None)
    monkeypatch.setattr(local, 'clear_gpu_memory', lambda: None)
    monkeypatch.setattr(Singleton, 'get_configured_model', classmethod(lambda cls: 'small'))
    monkeypatch.setattr(transcriber.settings, '_get_whisper_compute_type', lambda: 'int8')
    monkeypatch.setattr(transcriber.settings, '_get_whisper_cpu_threads', lambda: 4)
    monkeypatch.setattr(Singleton, '_needs_reload', False)
    return client


def test_load_request_carries_cpu_threads_only_on_cpu(fake, monkeypatch):
    Singleton.get_instance()
    assert fake.loads[-1]['requested'] == {
        'model': 'small', 'device': 'cpu', 'compute_type': 'int8', 'cpu_threads': 4}
    monkeypatch.setattr(local, 'resolve_whisper_device', lambda: 'cuda')
    Singleton.get_instance()
    assert fake.loads[-1]['requested']['cpu_threads'] == 0


def test_thread_change_changes_the_requested_config(fake, monkeypatch):
    Singleton.get_instance()
    monkeypatch.setattr(transcriber.settings, '_get_whisper_cpu_threads', lambda: 8)
    Singleton.get_instance()
    first, second = (call['requested'] for call in fake.loads)
    assert first != second and second['cpu_threads'] == 8


def test_thread_change_on_cuda_does_not_change_the_requested_config(fake, monkeypatch):
    monkeypatch.setattr(local, 'resolve_whisper_device', lambda: 'cuda')
    Singleton.get_instance()
    monkeypatch.setattr(transcriber.settings, '_get_whisper_cpu_threads', lambda: 8)
    Singleton.get_instance()
    assert fake.loads[0]['requested'] == fake.loads[1]['requested']


def test_device_change_requests_a_restart_through_a_changed_config(fake, monkeypatch):
    Singleton.get_instance()
    monkeypatch.setattr(local, 'resolve_whisper_device', lambda: 'cuda')
    Singleton.get_instance()
    assert [call['requested']['device'] for call in fake.loads] == ['cpu', 'cuda']
    assert not any(call['force'] for call in fake.loads)


def test_captured_load_config_is_requested_as_given(fake):
    config = {'model': 'tiny', 'device': 'cpu', 'compute_type': 'int8', 'cpu_threads': 0}
    Singleton.get_instance(load_config=config)
    assert fake.loads[-1]['requested'] == config


def test_mark_for_reload_forces_the_next_call(fake):
    Singleton.mark_for_reload()
    Singleton.get_instance()
    Singleton.get_instance()
    assert [call['force'] for call in fake.loads] == [True, False]


def test_loaded_fallback_calls_note_auto_cuda_failure_only_under_auto(fake, monkeypatch):
    noted = []
    monkeypatch.setattr(local, 'note_auto_cuda_failure', lambda: noted.append(1))
    fake.info = loaded_info(fallback={'from': 'cuda', 'reason': 'no_cuda_device'})
    Singleton.get_instance()
    assert noted == []
    monkeypatch.setattr(local, 'whisper_device_is_auto', lambda: True)
    Singleton.get_instance()
    assert noted == [1]


def test_a_reused_model_does_not_note_the_fallback_again(fake, monkeypatch):
    noted = []
    monkeypatch.setattr(local, 'note_auto_cuda_failure', lambda: noted.append(1))
    monkeypatch.setattr(local, 'whisper_device_is_auto', lambda: True)
    fake.info = loaded_info(fresh=False, fallback={'from': 'cuda', 'reason': 'cuda_load_failed'})
    Singleton.get_instance()
    assert noted == []


def test_fallback_cpu_threads_is_read_in_the_parent(fake, monkeypatch):
    monkeypatch.setattr(local, 'resolve_whisper_device', lambda: 'cuda')
    monkeypatch.setattr(local, 'whisper_device_is_auto', lambda: True)
    Singleton.get_instance()
    assert fake.loads[-1]['extra'] == {'device_auto': True, 'fallback_cpu_threads': 4}
    assert fake.loads[-1]['backend'] == 'local'


def _flagged_error(flag):
    exc = RuntimeError('cpu retry failed')
    exc.auto_cuda_failed = flag
    return exc


@pytest.mark.parametrize('auto,flag,noted', [
    (True, True, [1]), (True, False, []), (False, True, [])])
def test_failed_cpu_retry_notes_the_cuda_failure_only_under_auto(fake, monkeypatch, auto, flag, noted):
    seen = []
    monkeypatch.setattr(local, 'note_auto_cuda_failure', lambda: seen.append(1))
    monkeypatch.setattr(local, 'whisper_device_is_auto', lambda: auto)
    fake.load_error = _flagged_error(flag)
    with pytest.raises(RuntimeError, match='cpu retry failed'):
        Singleton.get_instance()
    assert seen == noted


def test_a_failed_cpu_retry_makes_the_next_auto_attempt_resolve_to_cpu(stored_device, fake):
    stored_device['device'] = 'auto'
    fake.load_error = _flagged_error(True)
    with pytest.raises(RuntimeError):
        Singleton.get_instance()
    assert config.resolve_whisper_device() == 'cpu'


def test_a_failed_load_clears_the_pending_reload(fake):
    fake.load_error = RuntimeError('load failed')
    Singleton.mark_for_reload()
    with pytest.raises(RuntimeError):
        Singleton.get_instance()
    assert Singleton._needs_reload is False
    assert fake.loads[-1]['force'] is True


def test_unload_model_reports_a_terminate_that_did_nothing(fake, caplog):
    fake.backend = 'local'
    fake.terminate_result = False
    with caplog.at_level(logging.INFO, logger='transcriber'):
        assert Singleton.unload_model() is False
    assert not any('Local models unloaded' in r.getMessage() for r in caplog.records)


def test_unload_model_returns_true_when_it_stopped_the_helper(fake, caplog):
    fake.backend = 'local'
    with caplog.at_level(logging.INFO, logger='transcriber'):
        assert Singleton.unload_model() is True
    assert any('Local models unloaded' in r.getMessage() for r in caplog.records)


def test_idle_unload_is_not_reported_when_the_terminate_did_nothing(fake, monkeypatch):
    fake.backend = 'local'
    fake.terminate_result = False
    monkeypatch.setattr(local.ParakeetModelSingleton, 'is_loaded', classmethod(lambda cls: False))
    monkeypatch.setattr(local, '_last_local_decode_at', time.monotonic() - 5000)
    monkeypatch.setattr(local, '_local_decode_count', 0)
    monkeypatch.setattr(local, '_local_probe_active', False)
    monkeypatch.setattr(local, '_GPU_ADMISSION_LIMITER', ResizableLimiter(1))
    monkeypatch.setattr(local, '_refresh_gpu_admission_limit', lambda: 1)
    monkeypatch.setattr(local.settings, 'local_model_idle_unload_seconds', lambda: 1800)
    assert local.unload_whisper_if_idle() is False
    assert fake.terminated == ['unload']
    fake.terminate_result = True
    assert local.unload_whisper_if_idle() is True


def test_unload_model_terminates_only_the_local_backend(fake):
    fake.backend = 'parakeet'
    Singleton._needs_reload = True
    Singleton.unload_model()
    assert fake.terminated == [] and Singleton._needs_reload is False
    fake.backend = 'local'
    Singleton.unload_model()
    assert fake.terminated == ['unload']


def test_is_loaded_and_model_name_follow_the_client(fake):
    assert not Singleton.is_loaded() and Singleton.get_current_model_name() is None
    fake.backend, fake.model = 'local', 'small'
    assert Singleton.is_loaded() and Singleton.get_current_model_name() == 'small'
    fake.backend = 'parakeet'
    assert not Singleton.is_loaded() and Singleton.get_current_model_name() is None


def test_gpu_memory_line_logged_once_per_fresh_load(fake, monkeypatch, caplog):
    monkeypatch.setattr(local, 'get_gpu_memory_info', lambda: {'used': 2 * 1024 ** 3, 'total': 8 * 1024 ** 3})
    with caplog.at_level(logging.INFO, logger='transcriber'):
        Singleton.get_instance()
        fake.info = loaded_info(fresh=False)
        Singleton.get_instance()
    assert sum('GPU memory after model load' in r.getMessage() for r in caplog.records) == 1


def test_require_local_transcription_runs_before_any_spawn(fake, monkeypatch):
    monkeypatch.setattr(local, 'local_transcription_available', lambda backend: False)
    with pytest.raises(LocalTranscriptionUnavailableError):
        Singleton.get_instance()
    assert fake.loads == []


def test_get_instance_returns_proxies_bound_to_the_generation(fake):
    fake.info = loaded_info(generation=7)
    model, pipeline = Singleton.get_instance()
    assert isinstance(model, HelperModel) and isinstance(pipeline, HelperPipeline)
    assert Singleton.get_batched_pipeline().transcribe('p.wav')[1].language == 'en'
    assert fake.decodes[-1][4] == 7


def test_pipeline_and_model_proxies_pick_the_mode(fake):
    options = {'beam_size': 5, 'batch_size': 8, 'vad_filter': False, 'clip_timestamps': [0.0, 30.0]}
    HelperPipeline(fake, 3).transcribe('p.wav', language='en', **options)
    HelperModel(fake, 3).transcribe('p.wav', language='en', beam_size=5)
    assert fake.decodes[0] == ('whisper_batched', 'p.wav', 'en', options, 3)
    assert fake.decodes[1] == ('whisper_sequential', 'p.wav', 'en', {'beam_size': 5}, 3)


@pytest.fixture
def stored_device(fake, monkeypatch):
    value = {'device': 'cpu'}
    monkeypatch.setattr(config, '_db_customized_setting',
                        lambda key: value['device'] if key == 'whisper_device' else None)
    monkeypatch.setattr(config, 'cuda_available', lambda: True)
    monkeypatch.setattr(local, 'resolve_whisper_device', config.resolve_whisper_device)
    monkeypatch.setattr(local, 'whisper_device_is_auto', config.whisper_device_is_auto)
    config.reset_auto_cuda_failure()
    yield value
    config.reset_auto_cuda_failure()


def test_a_saved_device_change_reaches_the_request(stored_device, fake):
    Singleton.get_instance()
    stored_device['device'] = 'cuda'
    Singleton.get_instance()
    assert [call['requested']['device'] for call in fake.loads] == ['cpu', 'cuda']


def test_a_running_transcription_keeps_its_requested_device(stored_device, fake):
    with config.pinned_whisper_device():
        Singleton.get_instance()
        stored_device['device'] = 'cuda'
        Singleton.get_instance()
    assert [call['requested']['device'] for call in fake.loads] == ['cpu', 'cpu']


def test_auto_fallback_is_remembered_until_a_reload_is_marked(stored_device, fake):
    stored_device['device'] = 'auto'
    fake.info = loaded_info(fallback={'from': 'cuda', 'reason': 'cuda_load_failed'})
    Singleton.get_instance()
    assert config.resolve_whisper_device() == 'cpu'
    Singleton.mark_for_reload()
    assert config.resolve_whisper_device() == 'cuda'


def test_auto_fallback_repins_a_running_transcription(stored_device, fake):
    stored_device['device'] = 'auto'
    fake.info = loaded_info(fallback={'from': 'cuda', 'reason': 'cuda_load_failed'})
    with config.pinned_whisper_device() as pinned:
        assert pinned == 'cuda'
        Singleton.get_instance()
        assert config.resolve_whisper_device() == 'cpu'


def test_explicit_cuda_fallback_does_not_remember_a_failure(stored_device, fake):
    stored_device['device'] = 'cuda'
    fake.info = loaded_info(fallback={'from': 'cuda', 'reason': 'no_cuda_device'})
    Singleton.get_instance()
    assert not config._auto_cuda_failed.is_set()


@pytest.fixture(autouse=True)
def fresh_package_probe():
    config.packages_installed.cache_clear()
    yield
    config.packages_installed.cache_clear()


def test_availability_uses_find_spec(monkeypatch):
    monkeypatch.setattr(importlib.util, 'find_spec',
                        lambda name: None if name == 'ctranslate2' else object())
    assert local.local_transcription_available('local') is False
    assert 'ctranslate2' in local._local_unavailable_message('local')
    config.packages_installed.cache_clear()
    monkeypatch.setattr(importlib.util, 'find_spec', lambda name: object())
    assert local.local_transcription_available('local') is True


def test_a_blocked_faster_whisper_reads_as_unavailable_without_raising(monkeypatch):
    monkeypatch.setitem(sys.modules, 'faster_whisper', None)
    assert local.local_transcription_available('local') is False


def test_probe_decodes_through_a_temp_wav_file(fake, monkeypatch):
    seen = {}

    class Model:
        def transcribe(self, path, **kwargs):
            seen['path'] = path
            seen['head'] = Path(path).read_bytes()[:4]
            seen['kwargs'] = kwargs
            return iter(()), None

    monkeypatch.setattr(Singleton, 'get_instance', classmethod(lambda cls, **kw: (Model(), None)))
    monkeypatch.setattr(run_context, 'in_background_thread', lambda: True)
    monkeypatch.setattr(local, '_latest_local_outcome', lambda device, backend: None)
    monkeypatch.setattr(local, '_GPU_ADMISSION_LIMITER', ResizableLimiter(1))
    monkeypatch.setattr(local, '_refresh_gpu_admission_limit', lambda: 1)
    monkeypatch.setattr(local, '_local_decode_count', 0)
    monkeypatch.setattr(local, '_local_probe_active', False)
    result = local.probe_local_transcription({
        'local_model': 'small', 'device': 'cpu', 'compute_type': 'int8', 'recover_runtime': True})
    assert result['reachable'] is True
    assert seen['path'].endswith('.wav') and seen['head'] == b'RIFF'
    assert seen['kwargs'] == {'language': 'en', 'beam_size': 1, 'vad_filter': False}
    assert not Path(seen['path']).exists()


@pytest.mark.helper_spawn
def test_auto_fallback_keeps_the_model_once_the_device_resolves_to_cpu():
    client = HelperClient(command=[sys.executable, '-u', str(ROOT / 'tests' / 'helper_fake_main.py')],
                          src_dir=str(ROOT / 'src'))
    cuda = {'model': 'fallback-load', 'device': 'cuda', 'compute_type': 'int8', 'cpu_threads': 0}
    cpu = {**cuda, 'device': 'cpu', 'cpu_threads': 3}
    try:
        first = client.ensure_loaded('local', cuda, {'device_auto': True, 'fallback_cpu_threads': 3})
        second = client.ensure_loaded('local', cpu, {'device_auto': True, 'fallback_cpu_threads': 3})
        assert first.fallback and second.fresh is False and second.generation == first.generation
    finally:
        client.terminate()


def _idle_for_long(monkeypatch):
    monkeypatch.setattr(local.ParakeetModelSingleton, 'is_loaded', classmethod(lambda cls: False))
    monkeypatch.setattr(local, '_last_local_decode_at', time.monotonic() - 5000)
    monkeypatch.setattr(local, '_local_decode_count', 0)
    monkeypatch.setattr(local, '_local_probe_active', False)
    monkeypatch.setattr(local, '_GPU_ADMISSION_LIMITER', ResizableLimiter(1))
    monkeypatch.setattr(local, '_refresh_gpu_admission_limit', lambda: 1)
    monkeypatch.setattr(local.settings, 'local_model_idle_unload_seconds', lambda: 1800)


@pytest.mark.parametrize('busy', [[True], [False, True]], ids=['pre-check', 'inside-the-probe'])
def test_idle_unload_does_not_stop_a_helper_that_is_busy(fake, monkeypatch, busy):
    fake.backend = 'local'
    fake.busy = busy
    _idle_for_long(monkeypatch)
    assert local.unload_whisper_if_idle() is False
    assert fake.terminated == []


@pytest.fixture
def live_client(fake, monkeypatch):
    client = HelperClient(command=[sys.executable, '-u', str(ROOT / 'tests' / 'helper_fake_main.py')],
                          src_dir=str(ROOT / 'src'))
    monkeypatch.setattr(helper, '_client', client)
    yield client
    client.terminate('shutdown')


@pytest.mark.helper_spawn
def test_live_decode_through_the_facade_and_a_stale_proxy_reloads_after_an_unload(live_client):
    model, pipeline = Singleton.get_instance()
    segments, info = model.transcribe('x.wav', language='en', beam_size=5)
    assert [s.text for s in segments] == ['hello'] * 3 and info.language == 'en'
    pid = live_client._current().proc.pid
    assert Singleton.unload_model() is True
    assert not Singleton.is_loaded()
    segments, _ = pipeline.transcribe('x.wav', language='en', batch_size=8)
    assert len(list(segments)) == 3
    assert live_client._current().proc.pid != pid and Singleton.is_loaded()


def test_unload_model_keeps_a_mark_for_reload_that_arrives_during_it(fake):
    fake.backend = 'local'
    real_terminate = fake.terminate

    def terminate_while_marked(reason='unload'):
        Singleton.mark_for_reload()
        return real_terminate(reason)

    fake.terminate = terminate_while_marked
    assert Singleton.unload_model() is True
    assert Singleton._needs_reload is True


def test_unload_without_a_loaded_model_keeps_a_mark_for_reload_that_arrives_during_it(fake):
    real_is_loaded = fake.is_loaded

    def is_loaded_while_marked(backend):
        Singleton.mark_for_reload()
        return real_is_loaded(backend)

    fake.is_loaded = is_loaded_while_marked
    assert Singleton.unload_model() is False
    assert Singleton._needs_reload is True


class UserCancelled(Exception):
    pass


def test_a_cancelled_decode_waiting_for_a_probe_raises_within_two_polls(monkeypatch):
    monkeypatch.setattr(helper, 'CONSUMER_POLL_SECONDS', 0.2)
    monkeypatch.setattr(local, '_local_probe_active', True)
    cancelled = threading.Event()
    out = {}

    def waiter():
        ctx = run_context.begin('feed', 'ep')
        ctx.llm_cancel_check = lambda: cancelled.is_set() and (_ for _ in ()).throw(UserCancelled())
        ctx.llm_cancel_exceptions = (UserCancelled,)
        try:
            with local._local_decode_activity():
                pass
        except BaseException as exc:
            out['exc'] = exc
        out['at'] = time.monotonic()
        run_context.end(ctx)

    thread = threading.Thread(target=waiter, daemon=True)
    thread.start()
    began = time.monotonic()
    cancelled.set()
    thread.join(10)
    assert isinstance(out['exc'], UserCancelled)
    assert out['at'] - began < 2 * 0.2 + 1.2
    assert local._local_decode_count == 0
