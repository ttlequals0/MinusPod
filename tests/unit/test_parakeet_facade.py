"""ParakeetModelSingleton fetches model files in the parent and asks the helper client to load them."""
import fcntl
import json
import logging
import os
import subprocess
import sys
import threading
import time
import types
from pathlib import Path

import pytest

import parakeet_transcriber as pt
import run_context
from transcriber import helper
from transcriber.helper import HelperClient
from utils import helper_model
from utils.errors import HelperRestartedError, ModelLoadError

Singleton = pt.ParakeetModelSingleton
ROOT = Path(__file__).resolve().parents[2]


def loaded_info(fresh=True, device='cpu', providers=None):
    return types.SimpleNamespace(backend='parakeet', device=device, fresh=fresh, generation=1, providers=providers)


class FakeClient:
    def __init__(self):
        self.loads = []
        self.prepared = []
        self.decodes = []
        self.terminated = []
        self.held = None
        self.outcomes = []
        self.terminate_result = True
        self.providers = None
        self.segments = [{'start': 0.0, 'end': 1.0, 'text': 'hi', 'words': []}]

    def ensure_loaded(self, backend, requested, request_extra=None, prepare=None, force=False):
        self.loads.append({'backend': backend, 'requested': requested, 'extra': request_extra, 'force': force})
        if self.held == (backend, requested) and not force:
            return loaded_info(fresh=False, providers=self.providers)
        self.held = None
        self.prepared.append(prepare() if prepare else {})
        outcome = self.outcomes.pop(0) if self.outcomes else None
        if outcome is not None:
            raise outcome
        self.held = (backend, dict(requested))
        return loaded_info(device=requested['device'], providers=self.providers)

    def decode_parakeet(self, path, language, workers, device, on_progress=None):
        self.decodes.append((path, language, workers, device, on_progress))
        return self.segments

    def is_loaded(self, backend):
        return self.held is not None and self.held[0] == backend

    def terminate(self, reason='unload'):
        self.terminated.append(reason)
        if self.terminate_result:
            self.held = None
        return self.terminate_result


def _lock_refused(path, mode):
    with open(path, 'a') as f:
        try:
            fcntl.flock(f, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        return False


@pytest.fixture
def fake(monkeypatch, tmp_path):
    client = FakeClient()
    env = types.SimpleNamespace(
        client=client, model_dir=str(tmp_path / 'parakeet' / pt.PARAKEET_MODEL_NAME),
        events=[], fetch_result=(True, False), noted=[], discarded=[], rechecks=[],
        device='cpu', auto=False, quantization_mode='auto')

    def fetch(model_dir, quantization):
        env.events.append(('fetch', model_dir, quantization))
        return env.fetch_result

    def resolve_q(device):
        if env.quantization_mode == 'fp32':
            return None
        if env.quantization_mode == 'int8':
            return 'int8'
        return None if device == 'cuda' else 'int8'

    monkeypatch.setenv('HF_HOME', str(tmp_path))
    monkeypatch.setattr(helper_model, 'helper_client', lambda: client)
    monkeypatch.setattr(pt, 'resolve_whisper_device', lambda: env.device)
    monkeypatch.setattr(pt, '_resolve_quantization', resolve_q)
    monkeypatch.setattr(pt, 'whisper_device_is_auto', lambda: env.auto)
    monkeypatch.setattr(pt, 'note_auto_cuda_failure', lambda: env.noted.append(1))
    monkeypatch.setattr(pt, '_restore_backup', lambda model_dir: env.events.append(('restore', model_dir)))
    monkeypatch.setattr(pt, '_fetch_model_files', fetch)
    monkeypatch.setattr(pt, '_discard_record', lambda d, q: env.discarded.append((d, q)))
    monkeypatch.setattr(pt, '_start_recheck', lambda d, q: env.rechecks.append((d, q)))
    monkeypatch.setattr(Singleton, '_needs_reload', False)
    return env


@pytest.mark.parametrize('device,quantization', [('cuda', None), ('cpu', 'int8')])
def test_get_instance_fetches_in_the_parent_then_sends_paths(fake, device, quantization):
    fake.device = device
    Singleton.get_instance()
    assert fake.events == [('restore', fake.model_dir), ('fetch', fake.model_dir, quantization)]
    assert fake.client.loads == [{'backend': 'parakeet',
                                  'requested': {'device': device, 'quantization': quantization},
                                  'extra': {'device': device}, 'force': False}]
    assert fake.client.prepared == [{'model_dir': fake.model_dir, 'quantization': quantization}]


@pytest.mark.parametrize('device,mode,expected', [
    ('cpu', 'auto', 'int8'),
    ('cpu', 'int8', 'int8'),
    ('cpu', 'fp32', None),
    ('cuda', 'auto', None),
    ('cuda', 'int8', 'int8'),
    ('cuda', 'fp32', None),
])
def test_resolve_parakeet_quantization_modes(device, mode, expected):
    from transcriber.settings import resolve_parakeet_quantization
    assert resolve_parakeet_quantization(device, mode=mode) == expected


def test_quantization_change_requests_a_new_config(fake):
    Singleton.get_instance()
    fake.quantization_mode = 'fp32'
    assert Singleton.get_instance().fresh is True
    assert [load['requested'] for load in fake.client.loads] == [
        {'device': 'cpu', 'quantization': 'int8'},
        {'device': 'cpu', 'quantization': None},
    ]
    assert [p['quantization'] for p in fake.client.prepared] == ['int8', None]


def test_second_call_does_not_fetch_again(fake):
    Singleton.get_instance()
    info = Singleton.get_instance()
    assert info.fresh is False
    assert [e[0] for e in fake.events] == ['restore', 'fetch']
    assert len(fake.client.loads) == 2


def test_fetch_runs_under_the_shared_lock(fake, monkeypatch):
    lock = f'{fake.model_dir}.lock'
    seen = []

    def fetch(model_dir, quantization):
        seen.append((_lock_refused(lock, fcntl.LOCK_EX), _lock_refused(lock, fcntl.LOCK_SH)))
        return True, False

    monkeypatch.setattr(pt, '_fetch_model_files', fetch)
    Singleton.get_instance()
    assert seen == [(True, False)]
    assert _lock_refused(lock, fcntl.LOCK_EX) is False


@pytest.mark.parametrize('target', ['_fetch_model_files', '_restore_backup'])
def test_fetch_failure_is_a_model_load_error(fake, monkeypatch, target):
    def boom(*args):
        raise OSError('no network')

    monkeypatch.setattr(pt, target, boom)
    with pytest.raises(ModelLoadError, match='no network'):
        Singleton.get_instance()
    assert not Singleton.is_loaded()


def test_load_error_from_the_helper_propagates_and_leaves_nothing_loaded(fake):
    fake.client.outcomes = [ModelLoadError('no weights')]
    with pytest.raises(ModelLoadError, match='no weights'):
        Singleton.get_instance()
    assert not Singleton.is_loaded()


@pytest.mark.parametrize('recorded,file_error,expect', [
    (True, True, True), (False, True, False), (True, False, False)])
def test_file_error_from_the_helper_discards_the_record_when_recorded(fake, recorded, file_error, expect):
    err = ModelLoadError('bad model file')
    err.model_file_error = file_error
    fake.client.outcomes = [err]
    fake.fetch_result = (recorded, False)
    with pytest.raises(ModelLoadError):
        Singleton.get_instance()
    assert fake.discarded == ([(fake.model_dir, 'int8')] if expect else [])


def test_cuda_load_failure_under_auto_retries_on_cpu_and_notes_it(fake, caplog):
    fake.device, fake.auto = 'cuda', True
    fake.client.outcomes = [ModelLoadError('CUDA execution provider failed'), None]
    with caplog.at_level(logging.WARNING, logger=pt.logger.name):
        info = Singleton.get_instance()
    assert info.device == 'cpu'
    assert [load['requested'] for load in fake.client.loads] == [
        {'device': 'cuda', 'quantization': None},
        {'device': 'cpu', 'quantization': 'int8'},
    ]
    assert [p['quantization'] for p in fake.client.prepared] == [None, 'int8']
    assert fake.noted == [1]
    assert sum('Device auto: the CUDA load failed' in r.getMessage() for r in caplog.records) == 1


def test_explicit_cuda_failure_does_not_retry(fake):
    fake.device = 'cuda'
    fake.client.outcomes = [ModelLoadError('CUDA execution provider failed')]
    with pytest.raises(ModelLoadError):
        Singleton.get_instance()
    assert len(fake.client.loads) == 1 and fake.noted == []


def test_cpu_failure_under_auto_does_not_retry(fake):
    fake.auto = True
    fake.client.outcomes = [ModelLoadError('broken')]
    with pytest.raises(ModelLoadError):
        Singleton.get_instance()
    assert len(fake.client.loads) == 1 and fake.noted == []


def test_helper_restart_under_cuda_auto_is_not_retried_on_cpu(fake):
    fake.device, fake.auto = 'cuda', True
    fake.client.outcomes = [HelperRestartedError('stopped while loading')]
    with pytest.raises(HelperRestartedError):
        Singleton.get_instance()
    assert len(fake.client.loads) == 1 and fake.noted == []


def test_recheck_starts_after_a_fresh_load_only(fake):
    fake.fetch_result = (True, True)
    Singleton.get_instance()
    Singleton.get_instance()
    assert fake.rechecks == [(fake.model_dir, 'int8')]
    Singleton.mark_for_reload()
    Singleton.get_instance()
    assert fake.rechecks == [(fake.model_dir, 'int8')] * 2


def test_recheck_does_not_start_when_the_load_fails(fake):
    fake.fetch_result = (True, True)
    fake.client.outcomes = [ModelLoadError('boom')]
    with pytest.raises(ModelLoadError):
        Singleton.get_instance()
    assert fake.rechecks == []


def test_mark_for_reload_forces(fake):
    Singleton.get_instance()
    Singleton.mark_for_reload()
    Singleton.get_instance()
    Singleton.get_instance()
    assert [load['force'] for load in fake.client.loads] == [False, True, False]


def test_device_change_requests_a_new_config(fake):
    Singleton.get_instance()
    fake.device = 'cuda'
    assert Singleton.get_instance().fresh is True
    assert [load['requested'] for load in fake.client.loads] == [
        {'device': 'cpu', 'quantization': 'int8'},
        {'device': 'cuda', 'quantization': None},
    ]
    assert [p['quantization'] for p in fake.client.prepared] == ['int8', None]


def test_unload_and_is_loaded_follow_the_client(fake):
    assert Singleton.unload_model() is False and fake.client.terminated == []
    Singleton.get_instance()
    assert Singleton.is_loaded()
    Singleton.mark_for_reload()
    assert Singleton.unload_model() is True
    assert fake.client.terminated == ['unload'] and not Singleton.is_loaded()
    assert Singleton._needs_reload is False


def test_unload_reports_false_when_the_helper_could_not_be_stopped(fake):
    Singleton.get_instance()
    fake.client.terminate_result = False
    assert Singleton.unload_model() is False
    assert Singleton.is_loaded()


def test_unload_does_not_wait_for_a_loader_holding_the_class_lock(fake):
    Singleton.get_instance()
    result = []
    with Singleton._lock:
        thread = threading.Thread(target=lambda: result.append(Singleton.unload_model()))
        thread.start()
        thread.join(timeout=5)
        assert not thread.is_alive()
    assert result == [True]


def test_decode_calls_the_client_with_device_and_workers(fake):
    fake.device = 'cuda'
    assert pt.decode('p.wav', 'en', 3) == fake.client.segments
    assert len(fake.client.loads) == 1
    assert fake.client.decodes == [('p.wav', 'en', 3, 'cuda', None)]


@pytest.mark.parametrize('providers,expected', [
    (['CPUExecutionProvider'], 'cpu'),
    (['CUDAExecutionProvider', 'CPUExecutionProvider'], 'cuda'),
    (None, 'cuda'),
])
def test_decode_device_follows_the_providers_the_encoder_really_uses(fake, providers, expected):
    fake.device = 'cuda'
    fake.client.providers = providers
    pt.decode('p.wav', 'en', 3)
    assert fake.client.decodes == [('p.wav', 'en', 3, expected, None)]


def test_decode_defaults_to_one_worker(fake):
    pt.decode('p.wav', None)
    assert fake.client.decodes[0][2] == 1


def test_progress_callback_is_forwarded(fake):
    def on_progress(done_s, total_s):
        pass

    pt.decode('p.wav', 'en', 1, on_progress)
    assert fake.client.decodes[0][4] is on_progress


def test_decode_uses_the_device_resolved_after_a_cpu_fallback(fake, monkeypatch):
    fake.auto = True
    state = {'cuda_failed': False}
    monkeypatch.setattr(pt, 'resolve_whisper_device', lambda: 'cpu' if state['cuda_failed'] else 'cuda')
    monkeypatch.setattr(pt, 'note_auto_cuda_failure', lambda: state.update(cuda_failed=True))
    fake.client.outcomes = [ModelLoadError('CUDA execution provider failed'), None]
    pt.decode('p.wav', 'en', 4)
    assert fake.client.decodes[0][3] == 'cpu'


def test_helper_client_import_is_function_level():
    probe = ("import sys, parakeet_transcriber; "
             "print(sorted({'transcriber', 'database', 'run_context'} & set(sys.modules)))")
    env = {**os.environ, 'PYTHONPATH': str(ROOT / 'src')}
    out = subprocess.run([sys.executable, '-c', probe], env=env, cwd=ROOT, capture_output=True,
                         text=True, timeout=60, check=True)
    assert out.stdout.strip() == '[]'


def test_unload_keeps_a_mark_for_reload_that_arrives_during_it(fake):
    Singleton.get_instance()
    real_terminate = fake.client.terminate

    def terminate_while_marked(reason='unload'):
        Singleton.mark_for_reload()
        return real_terminate(reason)

    fake.client.terminate = terminate_while_marked
    assert Singleton.unload_model() is True
    assert Singleton._needs_reload is True


def test_unload_without_a_loaded_model_keeps_a_mark_for_reload_that_arrives_during_it(fake):
    real_is_loaded = fake.client.is_loaded

    def is_loaded_while_marked(backend):
        Singleton.mark_for_reload()
        return real_is_loaded(backend)

    fake.client.is_loaded = is_loaded_while_marked
    assert Singleton.unload_model() is False
    assert Singleton._needs_reload is True


class UserCancelled(Exception):
    pass


def test_a_cancelled_loader_waiting_for_the_class_lock_raises_within_two_polls(fake, monkeypatch):
    monkeypatch.setattr(helper, 'CONSUMER_POLL_SECONDS', 0.2)
    entered, release = threading.Event(), threading.Event()
    real_load = fake.client.ensure_loaded

    def blocked_load(*args, **kwargs):
        entered.set()
        release.wait(30)
        return real_load(*args, **kwargs)

    fake.client.ensure_loaded = blocked_load
    held = {}
    holder = threading.Thread(target=lambda: held.update(info=Singleton.get_instance()), daemon=True)
    holder.start()
    assert entered.wait(10)
    cancelled = threading.Event()
    out = {}

    def waiter():
        ctx = run_context.begin('feed', 'ep')
        ctx.llm_cancel_check = lambda: cancelled.is_set() and (_ for _ in ()).throw(UserCancelled())
        ctx.llm_cancel_exceptions = (UserCancelled,)
        try:
            Singleton.get_instance()
        except BaseException as exc:
            out['exc'] = exc
        out['at'] = time.monotonic()
        run_context.end(ctx)

    thread = threading.Thread(target=waiter, daemon=True)
    thread.start()
    began = time.monotonic()
    cancelled.set()
    thread.join(10)
    release.set()
    holder.join(10)
    assert isinstance(out['exc'], UserCancelled)
    assert out['at'] - began < 2 * 0.2 + 1.2
    assert held['info'].fresh


LIVE_WAIT_S = 30.0
FAKE_MAIN = ROOT / 'tests' / 'helper_fake_main.py'


@pytest.fixture
def live(monkeypatch, tmp_path):
    """The facade over a real HelperClient and a fake helper subprocess."""
    client = HelperClient(command=[sys.executable, '-u', str(FAKE_MAIN)], src_dir=str(ROOT / 'src'))
    spawned = []
    real_spawn = client._spawn
    client._spawn = lambda: spawned.append(real_spawn()) or spawned[-1]
    env = types.SimpleNamespace(
        client=client, spawned=spawned, discarded=[], fetch_result=(True, False),
        model_dir=str(tmp_path / 'parakeet' / pt.PARAKEET_MODEL_NAME))
    monkeypatch.setenv('HF_HOME', str(tmp_path))
    monkeypatch.setattr(helper_model, 'helper_client', lambda: client)
    monkeypatch.setattr(pt, 'resolve_whisper_device', lambda: 'cpu')
    monkeypatch.setattr(pt, 'whisper_device_is_auto', lambda: False)
    monkeypatch.setattr(pt, '_restore_backup', lambda model_dir: None)
    monkeypatch.setattr(pt, '_fetch_model_files', lambda model_dir, quantization: env.fetch_result)
    monkeypatch.setattr(pt, '_discard_record', lambda d, q: env.discarded.append((d, q)))
    monkeypatch.setattr(pt, '_start_recheck', lambda d, q: None)
    monkeypatch.setattr(Singleton, '_needs_reload', False)
    yield env
    try:
        client.terminate('shutdown')
    finally:
        for proc in spawned:
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=10)


def fake_language(**fake):
    return 'fake:' + json.dumps(fake)


def until(condition, timeout=LIVE_WAIT_S):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return
        time.sleep(0.02)
    raise AssertionError('condition never became true')


@pytest.mark.helper_spawn
def test_live_first_load_is_fresh_and_the_prepared_fields_reach_the_helper(live):
    assert Singleton.get_instance().fresh is True
    segments = pt.decode('x.wav', fake_language(report_load=True), 1)
    assert json.loads(segments[0]['text']) == {
        'backend': 'parakeet', 'device': 'cpu', 'model': None,
        'model_dir': live.model_dir, 'quantization': 'int8'}


@pytest.mark.helper_spawn
def test_live_decode_returns_the_segments_and_reports_increasing_progress(live):
    assert [s['text'] for s in pt.decode('x.wav', 'en', 2)] == ['hello']
    seen = []
    result = pt.decode('x.wav', fake_language(windows=4), 2, lambda done, total: seen.append((done, total)))
    assert len(result) == 4
    assert seen == [(30.0, 120.0), (60.0, 120.0), (90.0, 120.0), (120.0, 120.0)]


@pytest.mark.helper_spawn
def test_live_second_get_instance_reuses_and_a_marked_reload_spawns_a_new_helper(live):
    assert Singleton.get_instance().fresh is True
    pid = live.client._current().proc.pid
    assert Singleton.get_instance().fresh is False
    assert live.client._current().proc.pid == pid
    Singleton.mark_for_reload()
    assert Singleton.get_instance().fresh is True
    assert live.client._current().proc.pid != pid
    until(lambda: live.spawned[0].poll() is not None)


@pytest.mark.helper_spawn
def test_live_model_file_error_from_the_helper_discards_the_record(live, monkeypatch):
    monkeypatch.setattr(pt, 'PARAKEET_MODEL_NAME', 'file-error-load')
    model_dir = str(Path(live.model_dir).parent / 'file-error-load')
    with pytest.raises(ModelLoadError) as err:
        Singleton.get_instance()
    assert err.value.model_file_error is True
    assert live.discarded == [(model_dir, 'int8')]


@pytest.mark.helper_spawn
def test_live_unload_during_a_decode_lets_it_finish(live):
    Singleton.get_instance()
    out = {}

    def run():
        try:
            out['segments'] = pt.decode('x.wav', fake_language(windows=10, delay_s=0.05), 1,
                                        lambda done, total: out.setdefault('started', True))
        except BaseException as exc:
            out['exc'] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    until(lambda: 'started' in out or 'exc' in out)
    assert Singleton.unload_model() is True
    assert not Singleton.is_loaded()
    thread.join(LIVE_WAIT_S)
    assert len(out['segments']) == 10
    until(lambda: live.spawned[0].poll() is not None)


@pytest.mark.helper_spawn
@pytest.mark.parametrize('retiring_calls,succeeds', [(1, True), (3, False)])
def test_live_stale_handle_is_resubmitted_up_to_three_attempts(live, retiring_calls, succeeds):
    real = live.client.decode_parakeet
    calls = []

    def retire_first(*args, **kwargs):
        calls.append(1)
        if len(calls) <= retiring_calls:
            live.client.terminate('unload')
        return real(*args, **kwargs)

    live.client.decode_parakeet = retire_first
    if succeeds:
        assert [s['text'] for s in pt.decode('x.wav', 'en', 1)] == ['hello']
        assert len(calls) == 2 and len(live.spawned) == 2
    else:
        with pytest.raises(HelperRestartedError):
            pt.decode('x.wav', 'en', 1)
        assert len(calls) == 3


@pytest.mark.parametrize('device,mode,expected', [
    ('cpu', 'fp32', None),
    ('cuda', 'int8', 'int8'),
    ('cpu', 'auto', 'int8'),
])
def test_mark_if_moved_to_pin_reads_the_resolved_record(fake, monkeypatch, device, mode, expected):
    fake.quantization_mode = mode
    seen = []
    monkeypatch.setattr(pt, '_read_record', lambda model_dir, q: seen.append(q) or None)
    monkeypatch.setattr(Singleton, '_loaded_sha', 'a' * 40)
    Singleton._mark_if_moved_to_pin(device)
    assert seen == [expected]
