import io
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from tests.helper_fakes import FakeBackend
from transcribe_helper import __main__ as helper_main
from transcribe_helper import protocol

ROOT = Path(__file__).resolve().parents[2]
FAKE_MAIN = ROOT / 'tests' / 'helper_fake_main.py'
TERMINAL = ('loaded', 'done', 'result', 'error', 'pong')


BUDGET_S = helper_main.DECODE_JOIN_S
MARGIN_S = 6.0
WAIT_S = 30.0


class HelperProc:
    def __init__(self, *args):
        self.proc = subprocess.Popen(
            [sys.executable, '-u', str(FAKE_MAIN), *args], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=str(ROOT))
        self.frames = queue.Queue()
        self.stderr_lines = []
        self.stdout_bad = []
        self._out_thread = threading.Thread(target=self._read_out, daemon=True)
        self._err_thread = threading.Thread(target=self._read_err, daemon=True)
        self._out_thread.start()
        self._err_thread.start()
        self._next_id = 0

    def _read_out(self):
        for line in self.proc.stdout:
            try:
                self.frames.put(protocol.decode_frame(line))
            except protocol.ProtocolError:
                self.stdout_bad.append(line)
        self.frames.put(None)

    def _read_err(self):
        for line in self.proc.stderr:
            self.stderr_lines.append(line.decode('utf-8', 'replace'))

    def wait_exit(self, timeout):
        code = self.proc.wait(timeout=timeout)
        self._err_thread.join(timeout=WAIT_S)
        self._out_thread.join(timeout=WAIT_S)
        return code

    def wait_stderr(self, text, timeout=WAIT_S):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if any(text in ln for ln in list(self.stderr_lines)):
                return
            time.sleep(0.02)
        raise AssertionError(f'stderr never showed {text!r}')

    def drain(self):
        out = []
        while True:
            frame = self.get(WAIT_S)
            if frame is None:
                return out
            out.append(frame)

    def send_raw(self, data):
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def send(self, op, **fields):
        self._next_id += 1
        self.proc.stdin.write(protocol.encode_frame({'id': self._next_id, 'op': op, **fields}))
        self.proc.stdin.flush()
        return self._next_id

    def get(self, timeout=WAIT_S):
        return self.frames.get(timeout=timeout)

    def collect(self, rid, timeout=WAIT_S):
        out = []
        while True:
            frame = self.get(timeout)
            assert frame is not None, 'helper closed stdout early'
            if frame['id'] != rid:
                continue
            out.append(frame)
            if frame['ev'] in TERMINAL:
                return out

    def load(self, model='ok', **fields):
        return self.collect(self.send('load', backend='local', model=model, **fields))[-1]

    def decode(self, mode='whisper_batched', **fake):
        return self.collect(self.send('decode', mode=mode, audio_path='/x', options={'fake': fake}))

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=10)
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                stream.close()
            except OSError:
                pass


@pytest.fixture
def helper():
    procs = []

    def make(*args):
        h = HelperProc(*args)
        procs.append(h)
        return h

    yield make
    for h in procs:
        h.kill()


@pytest.fixture
def loaded(helper):
    h = helper()
    assert h.load()['ev'] == 'loaded'
    return h


def test_ping_load_decode_result_round_trip(helper):
    h = helper()
    assert h.collect(h.send('ping'))[-1]['ev'] == 'pong'
    loaded_frame = h.load(device='cpu')
    assert loaded_frame['ev'] == 'loaded' and loaded_frame['device'] == 'cpu'
    frames = h.decode(segments=3)
    assert [f['ev'] for f in frames] == ['info', 'segment', 'segment', 'segment', 'done']
    assert len({f['id'] for f in frames}) == 1


def test_parakeet_mode_emits_progress_then_result(loaded):
    frames = loaded.decode(mode='parakeet', windows=2)
    assert [f['ev'] for f in frames] == ['progress', 'progress', 'result']
    assert len(frames[-1]['segments']) == 2


@pytest.mark.parametrize('kind', ['oom', 'load', 'unavailable', 'cancelled', 'other'])
def test_every_error_kind(loaded, kind):
    frame = loaded.decode(error=kind)[-1]
    assert frame['ev'] == 'error'
    assert frame['kind'] == kind
    assert frame['message'] == f'fake {kind}'


def test_load_error_kinds(helper):
    h = helper()
    frame = h.load('oom-load')
    assert frame['kind'] == 'oom' and frame['message'] == protocol.LOAD_OOM_MESSAGE
    h2 = helper()
    assert h2.load('unavailable-load')['kind'] == 'unavailable'


def test_error_frames_carry_the_auto_cuda_failed_flag(helper):
    h = helper()
    assert h.load('cpu-retry-failed-load')['auto_cuda_failed'] is True
    assert helper().load('fail-load')['auto_cuda_failed'] is False


def test_fallback_load_reports_effective_values(helper):
    frame = helper().load('fallback-load')
    assert frame['device'] == 'cpu'
    assert frame['fallback'] == {'from': 'cuda', 'reason': 'no_cuda_device'}


def test_unknown_op_and_second_load_are_errors_not_exits(loaded):
    rid = loaded.send('bogus')
    assert loaded.collect(rid)[-1]['kind'] == 'other'
    assert loaded.load()['kind'] == 'other'
    assert loaded.collect(loaded.send('ping'))[-1]['ev'] == 'pong'


def test_decode_before_load_is_an_error(helper):
    h = helper()
    assert h.decode()[-1]['kind'] == 'other'


def test_hostile_text_survives_the_pipe(loaded):
    text = 'a\rb\u2028c\nd\ud800e \u65e5\u672c'
    segs = [f for f in loaded.decode(text=text) if f['ev'] == 'segment']
    assert len(segs) == 3
    for i, seg in enumerate(segs):
        assert seg['text'] == text
        assert seg['words'][0]['word'] == text
        assert seg['start'] == i * 0.1 + 0.2
    assert not loaded.stdout_bad


def test_cancel_between_segments(loaded):
    rid = loaded.send('decode', mode='whisper_batched', audio_path='/x',
                      options={'fake': {'segments': 50, 'delay_s': 0.05}})
    seen = 0
    while True:
        frame = loaded.get()
        if frame['ev'] == 'segment':
            seen += 1
            if seen == 1:
                loaded.send('cancel', target=rid)
        if frame['ev'] in ('error', 'done'):
            break
    assert frame['ev'] == 'error' and frame['kind'] == 'cancelled'
    assert seen < 50


def test_cancel_for_unknown_id_is_ignored(loaded):
    loaded.send('cancel', target=999)
    assert loaded.collect(loaded.send('ping'))[-1]['ev'] == 'pong'
    assert loaded.proc.poll() is None


def test_two_decodes_in_flight_return_their_own_segments_by_id(loaded):
    a = loaded.send('decode', mode='whisper_batched', audio_path='/x',
                    options={'fake': {'text': 'alpha', 'delay_s': 0.05}})
    b = loaded.send('decode', mode='whisper_batched', audio_path='/x',
                    options={'fake': {'text': 'beta', 'delay_s': 0.02}})
    texts = {a: set(), b: set()}
    done = set()
    while len(done) < 2:
        frame = loaded.get()
        if frame['ev'] == 'segment':
            texts[frame['id']].add(frame['text'])
        elif frame['ev'] == 'done':
            done.add(frame['id'])
    assert texts == {a: {'alpha'}, b: {'beta'}}


def test_stdout_noise_goes_to_stderr_and_framing_survives(loaded):
    frames = loaded.decode(noise=True)
    assert frames[-1]['ev'] == 'done'
    assert not loaded.stdout_bad
    loaded.send('exit')
    loaded.wait_exit(WAIT_S)
    err = ''.join(loaded.stderr_lines)
    assert 'noise from print' in err
    assert 'noise from os.write' in err


def test_logging_is_forwarded_as_at_log_lines(loaded):
    loaded.decode(log='forwarded message')
    loaded.send('exit')
    loaded.wait_exit(WAIT_S)
    lines = [ln for ln in loaded.stderr_lines if ln.startswith('@log ')]
    records = [json.loads(ln[len('@log '):]) for ln in lines]
    match = [r for r in records if r['msg'] == 'forwarded message']
    assert match and match[0]['level'] == 30 and match[0]['logger'] == 'helper.fake'


def test_exit_op_exits_zero(loaded):
    loaded.send('exit')
    assert loaded.wait_exit(WAIT_S) == 0


def test_stdin_eof_exits_zero(loaded):
    loaded.proc.stdin.close()
    assert loaded.wait_exit(WAIT_S) == 0


def test_sigterm_exits_zero(loaded):
    loaded.proc.send_signal(signal.SIGTERM)
    assert loaded.wait_exit(WAIT_S) == 0


def test_sigint_is_ignored(loaded):
    loaded.proc.send_signal(signal.SIGINT)
    assert loaded.collect(loaded.send('ping'))[-1]['ev'] == 'pong'
    assert loaded.proc.poll() is None


def test_load_failure_replies_error_load_and_helper_stays_up_for_exit(helper):
    h = helper()
    assert h.load('fail-load')['kind'] == 'load'
    h.send('exit')
    assert h.wait_exit(WAIT_S) == 0


def test_malformed_input_exits_two(helper):
    h = helper()
    h.send_raw(b'not json\n')
    assert h.wait_exit(WAIT_S) == 2


def test_check_mode_prints_versions_for_installed_libs():
    for lib in ('ctranslate2', 'faster_whisper', 'onnxruntime', 'onnx_asr'):
        pytest.importorskip(lib)
    out = subprocess.run([sys.executable, '-m', 'transcribe_helper', '--check'], cwd=str(ROOT),
                         env={**os.environ, 'PYTHONPATH': str(ROOT / 'src')},
                         capture_output=True, timeout=120)
    assert out.returncode == 0
    assert set(json.loads(out.stdout)) == {'ctranslate2', 'faster_whisper', 'onnxruntime', 'onnx_asr'}


def _check_in_subprocess(backend, blocked):
    code = (f"import sys; [sys.modules.__setitem__(m, None) for m in {blocked!r}]; "
            "from transcribe_helper.__main__ import main; sys.exit(main(argv=['--check']))")
    env = {**os.environ, 'PYTHONPATH': str(ROOT / 'src')}
    env.pop('WHISPER_BACKEND', None)
    if backend:
        env['WHISPER_BACKEND'] = backend
    return subprocess.run([sys.executable, '-c', code], cwd=str(ROOT), env=env,
                          capture_output=True, timeout=60)


def test_check_mode_parakeet_backend_ignores_whisper_modules():
    pytest.importorskip('onnx_asr')
    out = _check_in_subprocess('parakeet', ['ctranslate2', 'faster_whisper'])
    assert out.returncode == 0, out.stderr
    assert set(json.loads(out.stdout)) == {'onnxruntime', 'onnx_asr'}


def test_check_mode_local_backend_ignores_parakeet_modules():
    pytest.importorskip('faster_whisper')
    out = _check_in_subprocess('local', ['onnx_asr', 'onnxruntime'])
    assert out.returncode == 0, out.stderr
    assert set(json.loads(out.stdout)) == {'ctranslate2', 'faster_whisper'}


def test_check_mode_unset_backend_still_requires_every_module():
    out = _check_in_subprocess(None, ['onnx_asr'])
    assert out.returncode == 1
    assert b'onnx_asr' in out.stderr


def test_check_mode_parakeet_backend_fails_without_its_module():
    out = _check_in_subprocess('parakeet', ['onnx_asr'])
    assert out.returncode == 1
    assert b'onnx_asr' in out.stderr


def _check_with_fake_mlx(backend):
    code = ("import sys, types; "
            "[sys.modules.__setitem__(m, types.ModuleType(m)) for m in ('mlx', 'mlx.core', 'mlx_whisper')]; "
            "from transcribe_helper.__main__ import main; sys.exit(main(argv=['--check']))")
    env = {**os.environ, 'PYTHONPATH': str(ROOT / 'src'), 'WHISPER_BACKEND': backend}
    return subprocess.run([sys.executable, '-c', code], cwd=str(ROOT), env=env, capture_output=True, timeout=60)


def test_check_mode_mlx_backend_imports_only_the_mlx_modules():
    out = _check_with_fake_mlx('mlx-whisper')
    assert out.returncode == 0, out.stderr
    assert set(json.loads(out.stdout)) == {'mlx.core', 'mlx_whisper'}


def test_check_mode_mlx_backend_fails_without_its_module():
    out = _check_in_subprocess('mlx-whisper', ['mlx', 'mlx.core', 'mlx_whisper'])
    assert out.returncode == 1
    assert b'mlx' in out.stderr


def test_check_mode_unset_backend_does_not_need_mlx():
    for lib in ('ctranslate2', 'faster_whisper', 'onnxruntime', 'onnx_asr'):
        pytest.importorskip(lib)
    out = _check_in_subprocess(None, ['mlx', 'mlx.core', 'mlx_whisper'])
    assert out.returncode == 0, out.stderr
    assert not any(name.startswith('mlx') for name in json.loads(out.stdout))


def test_prefetch_prints_start_progress_and_done(monkeypatch, capsys):
    import parakeet_transcriber

    def fake_prefetch(quantization, on_progress):
        on_progress(5, 10)
        return True

    monkeypatch.setattr(parakeet_transcriber, 'prefetch_model', fake_prefetch)
    assert helper_main.main(argv=['--prefetch-parakeet']) == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert events == [{'event': 'start', 'quantization': 'int8'},
                      {'event': 'progress', 'done': 5, 'total': 10},
                      {'event': 'done'}]


def test_prefetch_fp32_and_failure_reporting(monkeypatch, capsys):
    import parakeet_transcriber
    seen = []

    def failing(quantization, on_progress):
        seen.append(quantization)
        raise OSError('disk full')

    monkeypatch.setattr(parakeet_transcriber, 'prefetch_model', failing)
    assert helper_main.main(argv=['--prefetch-parakeet', '--quantization', 'fp32']) == 1
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert seen == [None]
    assert events[-1] == {'event': 'error', 'message': 'disk full'}


def test_prefetch_incomplete_copy_and_bad_args(monkeypatch, capsys):
    import parakeet_transcriber
    monkeypatch.setattr(parakeet_transcriber, 'prefetch_model', lambda q, cb: False)
    assert helper_main.main(argv=['--prefetch-parakeet']) == 1
    assert json.loads(capsys.readouterr().out.splitlines()[-1])['event'] == 'error'
    assert helper_main.main(argv=['--prefetch-parakeet', '--bogus']) == 2


def test_prefetch_mlx_whisper_prints_start_progress_and_done(monkeypatch, capsys):
    import mlx_whisper_transcriber

    def fake_prefetch(model, on_progress):
        on_progress(5, None)
        return True

    monkeypatch.setattr(mlx_whisper_transcriber, 'prefetch_model', fake_prefetch)
    assert helper_main.main(argv=['--prefetch-mlx-whisper', '--model', 'medium']) == 0
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert events == [{'event': 'start', 'model': 'medium', 'repo': 'mlx-community/whisper-medium-mlx'},
                      {'event': 'progress', 'done': 5, 'total': None},
                      {'event': 'done'}]


def test_prefetch_mlx_whisper_defaults_to_the_configured_model(monkeypatch, capsys):
    import mlx_whisper_transcriber
    monkeypatch.setenv('WHISPER_MODEL', 'turbo')
    monkeypatch.setattr(mlx_whisper_transcriber, 'prefetch_model', lambda model, cb: True)
    assert helper_main.main(argv=['--prefetch-mlx-whisper']) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[0])['repo'] == 'mlx-community/whisper-large-v3-turbo'


def test_prefetch_mlx_whisper_errors(monkeypatch, capsys):
    import mlx_whisper_transcriber
    assert helper_main.main(argv=['--prefetch-mlx-whisper', '--model', 'nope']) == 2
    event = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert event['event'] == 'error' and 'supported: tiny' in event['message']

    def failing(model, cb):
        raise OSError('disk full')

    monkeypatch.setattr(mlx_whisper_transcriber, 'prefetch_model', failing)
    assert helper_main.main(argv=['--prefetch-mlx-whisper']) == 1
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {'event': 'error', 'message': 'disk full'}
    assert helper_main.main(argv=['--prefetch-mlx-whisper', '--bogus']) == 2
    assert helper_main.main(argv=['--prefetch-mlx-whisper', '--model']) == 2


def test_check_mode_fails_naming_the_missing_module():
    code = ("import sys; sys.modules['ctranslate2'] = None; "
            "from transcribe_helper.__main__ import main; sys.exit(main(argv=['--check']))")
    out = subprocess.run([sys.executable, '-c', code], cwd=str(ROOT),
                         env={**os.environ, 'PYTHONPATH': str(ROOT / 'src')},
                         capture_output=True, timeout=60)
    assert out.returncode == 1
    assert b'ctranslate2' in out.stderr


def _decode_ids(frames, rid):
    return [f for f in frames if f['id'] == rid]


@pytest.mark.parametrize('line', [
    b'{"op":"ping"}\n',
    b'{"id":1}\n',
    b'{"id":[1],"op":"ping"}\n',
    b'{"id":{"a":1},"op":"ping"}\n',
    b'{"id":1.5,"op":"ping"}\n',
    b'{"id":true,"op":"ping"}\n',
    b'{"id":1,"op":["ping"]}\n',
    b'{"id":1,"op":"cancel"}\n',
    b'{"id":1,"op":"cancel","target":[1]}\n',
    b'{"id":[2],"op":"decode"}\n',
    b'[1]\n',
    b'\xff\xfe\n',
])
def test_structurally_invalid_frame_exits_two(helper, line):
    h = helper()
    h.send_raw(line)
    assert h.wait_exit(WAIT_S) == 2


def test_string_ids_are_accepted(helper):
    h = helper()
    h.send_raw(b'{"id":"abc","op":"ping"}\n')
    frame = h.get()
    assert frame == {'id': 'abc', 'ev': 'pong'}


def test_oversize_line_exits_two(helper):
    h = helper()
    try:
        h.send_raw(b'x' * (protocol.FRAME_CAP_BYTES + 1))
    except BrokenPipeError:
        pass  # the helper exits once it has read past the cap, possibly mid-write
    assert h.wait_exit(WAIT_S) == 2


def test_cancel_during_a_load_is_accepted_and_harmless(helper):
    h = helper()
    rid = h.send('load', backend='local', model='slow-load', load_s=1.0)
    h.send('cancel', target=rid)
    assert h.collect(rid)[-1]['ev'] == 'loaded'
    assert h.collect(h.send('ping'))[-1]['ev'] == 'pong'
    assert h.proc.poll() is None


def test_unknown_backend_names_it(helper):
    h = helper()
    frame = h.collect(h.send('load', backend='nope', model='ok'))[-1]
    assert frame['ev'] == 'error' and frame['message'] == 'unknown backend: nope'
    assert h.collect(h.send('ping'))[-1]['ev'] == 'pong'


def test_memory_error_maps_to_oom(loaded):
    frame = loaded.decode(memory_error=True)[-1]
    assert frame['kind'] == 'oom'


def test_forwarded_log_carries_the_traceback(loaded):
    loaded.decode(log_exception='failed here')
    loaded.send('exit')
    loaded.wait_exit(WAIT_S)
    records = [json.loads(ln[len('@log '):]) for ln in loaded.stderr_lines if ln.startswith('@log ')]
    msg = [r['msg'] for r in records if r['msg'].startswith('failed here')][0]
    assert 'Traceback' in msg and 'ValueError: boom' in msg


def test_ping_is_answered_during_a_load(helper):
    h = helper()
    rid = h.send('load', backend='local', model='slow-load', load_s=4.0)
    h.wait_stderr('load started')
    assert h.collect(h.send('ping'))[-1]['ev'] == 'pong'
    assert h.collect(rid)[-1]['ev'] == 'loaded'


def test_done_then_raise_sends_one_terminal_frame(loaded):
    rid = loaded.send('decode', mode='whisper_batched', audio_path='/x',
                      options={'fake': {'done_then_raise': True}})
    assert loaded.collect(rid)[-1]['ev'] == 'done'
    loaded.send('exit')
    assert loaded.wait_exit(WAIT_S) == 0
    assert _decode_ids(loaded.drain(), rid) == []


def test_backend_returning_without_a_terminal_frame_gets_an_error(loaded):
    frame = loaded.decode(no_terminal=True)[-1]
    assert frame['ev'] == 'error' and frame['kind'] == 'other'
    assert 'terminal' in frame['message']


def test_protocol_garbage_really_reaches_the_protocol_stream(loaded):
    frames = loaded.decode(protocol_garbage=True)
    assert frames[-1]['ev'] == 'done'
    assert any(b'this is not json' in bad for bad in loaded.stdout_bad)


def test_block_db_flag_blocks_database_and_sqlite(helper):
    h = helper('--block-db')
    assert h.load()['ev'] == 'loaded'
    segs = [f for f in h.decode(probe_db=True) if f['ev'] == 'segment']
    probe = json.loads(segs[0]['text'])
    assert probe['database'] == 'ModuleNotFoundError'
    assert probe['sqlite'] == 'RuntimeError'


def test_sigterm_during_a_hung_load_exits_within_the_budget(helper):
    h = helper()
    h.send('load', backend='local', model='hang-load')
    h.wait_stderr('load started')
    start = time.monotonic()
    h.proc.send_signal(signal.SIGTERM)
    assert h.wait_exit(BUDGET_S + MARGIN_S) == 0
    assert time.monotonic() - start < BUDGET_S + MARGIN_S


def test_stdin_eof_during_a_hung_load_exits_within_the_budget(helper):
    h = helper()
    h.send('load', backend='local', model='hang-load')
    h.wait_stderr('load started')
    h.proc.stdin.close()
    assert h.wait_exit(BUDGET_S + MARGIN_S) == 0


def test_exit_op_during_a_hung_load_exits_within_the_budget(helper):
    h = helper()
    h.send('load', backend='local', model='hang-load')
    h.wait_stderr('load started')
    h.send('exit')
    assert h.wait_exit(BUDGET_S + MARGIN_S) == 0


def test_decodes_that_ignore_cancel_share_one_shutdown_budget(loaded):
    for _ in range(2):
        loaded.send('decode', mode='whisper_batched', audio_path='/x',
                    options={'fake': {'hang': True, 'log': 'hung decode'}})
    deadline = time.monotonic() + WAIT_S
    while sum('hung decode' in ln for ln in list(loaded.stderr_lines)) < 2:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    start = time.monotonic()
    loaded.proc.stdin.close()
    assert loaded.wait_exit(BUDGET_S + MARGIN_S) == 0
    assert time.monotonic() - start < BUDGET_S + 2.5


def test_finished_decode_threads_are_pruned():
    server = helper_main._Server({'local': FakeBackend}, io.BytesIO())
    server.handle({'id': 1, 'op': 'load', 'backend': 'local', 'model': 'ok'})
    for rid in (2, 3, 4):
        server.cancels[rid] = threading.Event()
        server.handle({'id': rid, 'op': 'decode', 'mode': 'whisper_batched',
                       'audio_path': '/x', 'options': {'fake': {'segments': 1}}})
    deadline = time.monotonic() + WAIT_S
    while server.threads and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.threads == []


def test_clean_shutdown_near_the_join_budget_is_not_cut_by_the_watchdog(monkeypatch):
    monkeypatch.setattr(helper_main, 'DECODE_JOIN_S', 0.5)
    # Shutdown outlasts the join budget alone; the wide allowance keeps a loaded runner from tripping the watchdog.
    monkeypatch.setattr(helper_main, 'CLOSE_ALLOWANCE_S', WAIT_S)
    forced = []
    monkeypatch.setattr(helper_main.os, '_exit', forced.append)
    closed = []

    class Backend:
        def close(self):
            time.sleep(0.3)
            closed.append(1)

    server = helper_main._Server({}, io.BytesIO())
    server.backend = Backend()
    server.threads.append(threading.Thread(target=time.sleep, args=(0.45,)))
    server.threads[0].start()
    watchdog = threading.Thread(target=server.watchdog, daemon=True)
    watchdog.start()
    server.stopping.set()
    server.shutdown()
    server.finished.set()
    watchdog.join(timeout=WAIT_S)
    assert closed == [1] and forced == []


def test_quiet_resource_tracker_silences_the_leak_warning_after_a_hard_exit():
    code = (
        "import os, sys\n"
        "sys.path.insert(0, 'src')\n"
        "from transcribe_helper.__main__ import quiet_resource_tracker\n"
        "os.environ['PYTHONWARNINGS'] = 'error::DeprecationWarning'\n"
        "quiet_resource_tracker()\n"
        "quiet_resource_tracker()\n"
        "print(os.environ['PYTHONWARNINGS'], flush=True)\n"
        "import multiprocessing as mp\n"
        "lock = mp.get_context('spawn').RLock()\n"
        "os._exit(0)\n"
    )
    # The tracker outlives the child and writes to the inherited stderr, so read until it closes.
    proc = subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out, err = proc.communicate(timeout=30)
    assert out.strip() == 'error::DeprecationWarning,ignore:resource_tracker:UserWarning'
    assert 'leaked semaphore' not in err

