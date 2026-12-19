"""Entry point of the transcription helper process."""
import faulthandler
import gc
import importlib
import json
import logging
import os
import queue
import signal
import sys
import threading
import time
import traceback

from config import LOCAL_BACKEND_INFO, WHISPER_BACKEND_LOCAL, WHISPER_BACKEND_MLX, WHISPER_BACKEND_PARAKEET
from transcribe_helper import protocol
from utils.errors import ModelLoadError

DECODE_JOIN_S = 5.0
# Close time on top of the join; DECODE_JOIN_S + this stays under the parent's 10 s SIGTERM+SIGKILL ladder.
CLOSE_ALLOWANCE_S = 2.0
_STOP = object()
_TERMINAL = ('done', 'result', 'error')


def default_backends() -> dict:
    from transcribe_helper.mlx_whisper_backend import MlxWhisperBackend
    from transcribe_helper.parakeet_backend import ParakeetBackend
    from transcribe_helper.whisper_backend import WhisperBackend
    return {'local': WhisperBackend, 'parakeet': ParakeetBackend, WHISPER_BACKEND_MLX: MlxWhisperBackend}


# Packages per backend, plus the runtime modules a --check also proves importable.
_CHECK_EXTRA = {WHISPER_BACKEND_PARAKEET: ('onnxruntime',), WHISPER_BACKEND_MLX: ('mlx.core',)}
_CHECK_MODULES = {
    backend: _CHECK_EXTRA.get(backend, ()) + packages for backend, (packages, _name) in LOCAL_BACKEND_INFO.items()
}


def _check() -> int:
    """Import the modules the backend named in WHISPER_BACKEND needs; the faster-whisper and Parakeet ones when it is unset."""
    modules = _CHECK_MODULES.get(os.environ.get('WHISPER_BACKEND', '').strip().lower())
    if modules is None:
        # MLX stays out of the unset check: Docker and Linux installs never carry it.
        modules = tuple(m for name in (WHISPER_BACKEND_LOCAL, WHISPER_BACKEND_PARAKEET) for m in _CHECK_MODULES[name])
    versions = {}
    for module in modules:
        try:
            mod = importlib.import_module(module)
        except Exception as exc:
            print(f'transcribe_helper --check failed: {module}: {exc}', file=sys.stderr)
            return 1
        versions[module] = getattr(mod, '__version__', 'imported')
    print(json.dumps(versions))
    return 0


class _LogHandler(logging.Handler):
    def __init__(self, stream):
        super().__init__()
        self._stream = stream

    def emit(self, record):
        try:
            msg = record.getMessage()
            if record.exc_info:
                msg += '\n' + logging.Formatter().formatException(record.exc_info)
            payload = json.dumps({'level': record.levelno, 'logger': record.name, 'msg': msg})
            self._stream.write(f'@log {payload}\n')
            self._stream.flush()
        except Exception:
            pass


def _classify(exc: Exception, loading: bool) -> protocol.BackendError:
    if isinstance(exc, protocol.BackendError):
        return exc
    text = str(exc)
    if isinstance(exc, ImportError):
        kind = 'unavailable'
    elif isinstance(exc, MemoryError) or 'out of memory' in text.lower():
        kind = 'oom'
    else:
        kind = 'load' if loading else 'other'
    return protocol.BackendError(kind, text, type(exc).__name__)


def _is_id(value) -> bool:
    return isinstance(value, (int, str)) and not isinstance(value, bool)


def _validate(req: dict) -> None:
    if not _is_id(req.get('id')):
        raise protocol.ProtocolError('request id is missing or not an int or str')
    if not isinstance(req.get('op'), str):
        raise protocol.ProtocolError('request op is missing or not a string')
    if req['op'] == 'cancel' and not _is_id(req.get('target')):
        raise protocol.ProtocolError('cancel target is missing or not an int or str')


class _Server:
    def __init__(self, backends: dict, proto):
        self.backends = backends
        self.proto = proto
        self.requests = queue.SimpleQueue()
        self.write_lock = threading.Lock()
        self.cancel_lock = threading.Lock()
        self.cancels = {}
        self.threads = []
        self.backend = None
        self.exit_code = 0
        self.broken = False
        self.stopping = threading.Event()
        self.finished = threading.Event()

    def request_stop(self) -> None:
        self.requests.put(_STOP)
        self.stopping.set()

    def watchdog(self) -> None:
        self.stopping.wait()
        # A load holding the GIL in native code cannot run this; the parent escalates to SIGKILL.
        if not self.finished.wait(DECODE_JOIN_S + CLOSE_ALLOWANCE_S):
            sys.stderr.flush()
            os._exit(self.exit_code)

    def send(self, frame: dict) -> None:
        data = memoryview(protocol.encode_frame(frame))
        with self.write_lock:
            if self.broken:
                return
            try:
                while data:
                    data = data[self.proto.write(data):]
            except (BrokenPipeError, OSError):
                self.broken = True
                self.request_stop()

    def read_stdin(self) -> None:
        try:
            while True:
                req = protocol.read_frame(sys.stdin.buffer)
                if req is None:
                    break
                _validate(req)
                if req['op'] == 'cancel':
                    with self.cancel_lock:
                        event = self.cancels.get(req['target'])
                    if event is not None:
                        event.set()
                    continue
                if req['op'] == 'ping':
                    self.send({'id': req['id'], 'ev': 'pong'})
                    continue
                if req['op'] == 'decode':
                    with self.cancel_lock:
                        self.cancels[req['id']] = threading.Event()
                self.requests.put(req)
                if req['op'] == 'exit':
                    break
        except protocol.ProtocolError as exc:
            print(f'transcribe_helper protocol error: {exc}', file=sys.stderr)
            self.exit_code = 2
        except Exception:
            traceback.print_exc()
            self.exit_code = 2
        self.request_stop()

    def error(self, rid, exc: Exception, loading: bool) -> None:
        err = _classify(exc, loading)
        self.send(self.error_frame(rid, err.kind, err.message,
                                   err.exc_type or type(exc).__name__, err.model_file_error,
                                   err.auto_cuda_failed))

    @staticmethod
    def error_frame(rid, kind, message, exc_type, model_file_error=False, auto_cuda_failed=False) -> dict:
        return {'id': rid, 'ev': 'error', 'kind': kind, 'message': message, 'exc_type': exc_type,
                'model_file_error': model_file_error, 'auto_cuda_failed': auto_cuda_failed}

    def load(self, req: dict) -> None:
        if self.backend is not None:
            self.send(self.error_frame(req['id'], 'other', 'helper already loaded', 'ProtocolError'))
            return
        name = req.get('backend')
        if name not in self.backends:
            self.send(self.error_frame(req['id'], 'other', f'unknown backend: {name}', 'ProtocolError'))
            return
        try:
            backend = self.backends[name]()
            info = backend.load(req)
        except Exception as exc:
            self.error(req['id'], exc, True)
            return
        self.backend = backend
        self.send({'id': req['id'], 'ev': 'loaded', **info})

    def decode(self, req: dict) -> None:
        rid = req['id']
        event = self.cancels[rid]
        terminal = False
        lock = threading.Lock()

        def emit(frame):
            nonlocal terminal
            with lock:
                if terminal:
                    return
                terminal = frame.get('ev') in _TERMINAL
                self.send({**frame, 'id': rid})

        def fail(kind, message, exc_type):
            emit(self.error_frame(rid, kind, message, exc_type))

        try:
            if self.backend is None:
                raise protocol.BackendError('other', 'helper is not loaded', 'ProtocolError')
            self.backend.decode(req, emit, event.is_set)
            fail('other', 'backend returned without a terminal frame', 'ProtocolError')
        except protocol.Cancelled:
            fail('cancelled', 'cancelled', 'Cancelled')
        except Exception as exc:
            err = _classify(exc, False)
            fail(err.kind, err.message, err.exc_type or type(exc).__name__)
        finally:
            with self.cancel_lock:
                self.cancels.pop(rid, None)
                if threading.current_thread() in self.threads:
                    self.threads.remove(threading.current_thread())
            gc.collect()

    def handle(self, req: dict) -> None:
        op = req['op']
        if op == 'load':
            self.load(req)
        elif op == 'decode':
            thread = threading.Thread(target=self.decode, args=(req,), daemon=True)
            with self.cancel_lock:
                self.threads.append(thread)
            thread.start()
        else:
            self.send(self.error_frame(req['id'], 'other', f'unsupported op: {op}', 'ProtocolError'))

    def shutdown(self) -> None:
        with self.cancel_lock:
            for event in self.cancels.values():
                event.set()
            threads = list(self.threads)
        deadline = time.monotonic() + DECODE_JOIN_S
        for thread in threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
        if self.backend is not None:
            try:
                self.backend.close()
            except Exception:
                pass
        gc.collect()

    def serve(self) -> int:
        threading.Thread(target=self.read_stdin, daemon=True).start()
        threading.Thread(target=self.watchdog, daemon=True).start()
        while True:
            req = self.requests.get()
            if req is _STOP or req['op'] == 'exit':
                break
            try:
                self.handle(req)
            except Exception as exc:
                self.error(req['id'], exc, False)
        self.stopping.set()
        self.shutdown()
        self.finished.set()
        return self.exit_code


def _prefetch_parakeet(args: list[str]) -> int:
    """Download the Parakeet model, printing one JSON event per line on stdout."""
    if args not in ([], ['--quantization', 'int8'], ['--quantization', 'fp32']):
        print('usage: --prefetch-parakeet [--quantization int8|fp32]', file=sys.stderr)
        return 2
    quantization = None if args[1:] == ['fp32'] else 'int8'

    def emit(**event):
        print(json.dumps(event), flush=True)

    emit(event='start', quantization=quantization or 'fp32')
    try:
        from parakeet_transcriber import prefetch_model
        ok = prefetch_model(quantization, lambda done, total: emit(event='progress', done=done, total=total))
    except Exception as exc:
        emit(event='error', message=str(exc))
        return 1
    emit(event='done' if ok else 'error', **({} if ok else {'message': 'model files are not complete'}))
    return 0 if ok else 1


def _prefetch_mlx_whisper(args: list[str]) -> int:
    """Download the MLX Whisper model, printing one JSON event per line on stdout."""
    if args and not (len(args) == 2 and args[0] == '--model' and args[1]):
        print('usage: --prefetch-mlx-whisper [--model NAME]', file=sys.stderr)
        return 2
    from mlx_whisper_transcriber import model_repo, prefetch_model
    model = args[1] if args else os.environ.get('WHISPER_MODEL', 'small')

    def emit(**event):
        print(json.dumps(event), flush=True)

    try:
        repo = model_repo(model)
        emit(event='start', model=model, repo=repo)
        prefetch_model(model, lambda done, total: emit(event='progress', done=done, total=total))
    except ModelLoadError as exc:
        emit(event='error', message=str(exc))
        return 2
    except Exception as exc:
        emit(event='error', message=str(exc))
        return 1
    emit(event='done')
    return 0


def quiet_resource_tracker() -> None:
    """Silence the tracker's leak warning: os._exit skips the cleanup it expects, and the tracker frees the rest."""
    rule = 'ignore:resource_tracker:UserWarning'
    current = os.environ.get('PYTHONWARNINGS', '')
    if rule not in current.split(','):
        os.environ['PYTHONWARNINGS'] = f'{current},{rule}' if current else rule


def main(backends: dict | None = None, argv: list[str] | None = None) -> int:
    if argv == ['--check']:
        return _check()
    if argv and argv[0] == '--prefetch-parakeet':
        return _prefetch_parakeet(argv[1:])
    if argv and argv[0] == '--prefetch-mlx-whisper':
        return _prefetch_mlx_whisper(argv[1:])
    # fd 1 becomes stderr before anything else so library output cannot reach the protocol
    proto = os.fdopen(os.dup(1), 'wb', buffering=0)
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    server = _Server(backends if backends is not None else default_backends(), proto)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, lambda *_: server.request_stop())
    logging.getLogger().addHandler(_LogHandler(sys.stderr))
    logging.getLogger().setLevel(logging.INFO)
    faulthandler.enable()
    return server.serve()


if __name__ == '__main__':
    quiet_resource_tracker()
    code = main(argv=sys.argv[1:])
    sys.stdout.flush()
    os._exit(code)
