"""Parent-side client for the transcription helper process."""
import dataclasses
import itertools
import json
import logging
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TypeVar

import run_context
import processing_timeouts
from config import WHISPER_BACKEND_MLX
from transcribe_helper import protocol
from utils import subprocess_registry
from utils.gpu import get_available_gpu_memory_gb
from utils.http import redact_log_text
from utils.errors import (
    GpuMemoryBusyError, HelperCrashedError, HelperRestartedError, LocalTranscriptionUnavailableError,
    ModelLoadError)

logger = logging.getLogger(__name__)

T = TypeVar('T')

SRC_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
START_DEADLINE_S = 60.0
CONSUMER_POLL_SECONDS = 2.0
CANCEL_GRACE_S = 5.0
EXIT_WAIT_S = 5.0
TERM_WAIT_S = 5.0
READER_JOIN_S = 2.0
STDERR_TAIL_LINES = 20
STDERR_LINE_MAX = 500
STDERR_READ_MAX = 64 * 1024
ANSI_CSI_RE = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]')
# Benign onnxruntime warning printed on every model load.
BENIGN_STDERR_PARTS = ('onnxruntime', 'GPU device discovery failed')
MAX_ATTEMPTS = 3

_TERMINAL = ('loaded', 'done', 'result', 'error', 'pong')
_STARTUP = ('ping', 'load')
_EXIT = object()


@dataclass
class LoadedInfo:
    backend: str
    device: str
    compute_type: str | None
    model: str | None
    fallback: dict | None
    providers: list[str] | None
    fresh: bool
    generation: int


@dataclass
class HelperWord:
    word: str
    start: float
    end: float


@dataclass
class HelperSegment:
    start: float
    end: float
    text: str
    words: list[HelperWord]


@dataclass
class HelperInfo:
    language: str | None
    language_probability: float | None


class _Request:
    def __init__(self, rid: int, kind: str):
        self.id = rid
        self.kind = kind
        self.queue = queue.SimpleQueue()
        self.started = time.monotonic()
        self.checked = self.started
        self.abandoned = False


class _Helper:
    def __init__(self, proc: subprocess.Popen, generation: int):
        self.proc = proc
        self.generation = generation
        self.mu = threading.Lock()
        self.write_lock = threading.Lock()
        self.pending: dict[int, _Request] = {}
        # retiring: takes no new request, stops when its last one ends; stopping: one thread owns the stop;
        # reaped: process gone and slot cleared, which a loader waits for before it spawns.
        self.retiring: str | None = None
        self.stopping = False
        self.reaped = threading.Event()
        self.retired: str | None = None
        self.dead = False
        self.kill_sent = False
        self.failure: str | None = None
        self.crash_logged = False
        self.stderr_tail = deque(maxlen=STDERR_TAIL_LINES)
        self.threads: list[threading.Thread] = []
        self.held: dict | None = None
        self.info: LoadedInfo | None = None

    @property
    def loaded(self) -> bool:
        return self.info is not None

    @property
    def backend(self) -> str | None:
        return self.info.backend if self.info is not None else None


_GPU_OOM_NEEDLES = ('failed to allocate memory', 'cuda_error_out_of_memory')


# Whisper's reworded load-OOM message is left unmatched: it can mean the model never fits this GPU.
def _is_gpu_oom(message: str) -> bool:
    text = message.lower()
    return any(n in text for n in _GPU_OOM_NEEDLES) or ('out of memory' in text and 'cuda' in text)


def _gpu_busy_message() -> str:
    free_gb = get_available_gpu_memory_gb()
    free = f' ({free_gb:.1f} GB free)' if free_gb is not None else ''
    return f'GPU memory is in use by another process{free}; the transcription model could not load'


def _raise_for_error(frame: dict, op: str, device: str | None = None) -> None:
    kind = frame.get('kind')
    message = frame.get('message') or ''
    exc_type = frame.get('exc_type')
    auto_cuda_failed = bool(frame.get('auto_cuda_failed')) and op == 'load'
    if kind == 'unavailable':
        raise LocalTranscriptionUnavailableError(message)
    if kind == 'cancelled':
        # a cancel the parent did not ask for; the run's own cancel is re-raised by the consumer wait
        raise HelperCrashedError('transcription helper cancelled the request on its own')
    if op == 'load' and kind in ('load', 'oom'):
        if device == 'cuda' and _is_gpu_oom(message):
            exc = GpuMemoryBusyError(_gpu_busy_message())
            exc.__cause__ = ModelLoadError(message)
        else:
            exc = ModelLoadError(message)
        exc.model_file_error = bool(frame.get('model_file_error')) and kind == 'load'
    else:
        exc = RuntimeError(message)
    exc.exc_type = exc_type
    exc.auto_cuda_failed = auto_cuda_failed
    raise exc


@contextmanager
def hold_cancellable(lock: threading.Lock):
    """Hold lock; a waiter re-raises the run's cancel between attempts instead of blocking."""
    while not lock.acquire(timeout=CONSUMER_POLL_SECONDS):
        run_context.raise_if_cancelled()
    try:
        yield
    finally:
        lock.release()


def _describe_exit(returncode: int | None) -> str:
    if returncode is None:
        return 'transcription helper closed its output unexpectedly'
    if returncode < 0:
        try:
            name = signal.Signals(-returncode).name
        except ValueError:
            name = f'signal {-returncode}'
        return f'transcription helper ended on signal {name}'
    return f'transcription helper exited with code {returncode}'


def _hard_timeout_message(limit: float) -> str:
    return f'transcription helper request stopped at the processing hard timeout of {limit:g}s'


_SHUT_DOWN_MESSAGE = 'transcription helper was shut down'
_STOPPED_WHILE_LOADING = 'transcription helper was stopped while it was loading'


def _start_timeout_message(limit: float) -> str:
    return f'transcription helper did not start within {limit:g}s'


class _SegmentStream:
    """Iterator over one decode request; closing or dropping it cancels the request."""

    def __init__(self, client: 'HelperClient', helper: _Helper, request: _Request):
        self._client = client
        self._helper = helper
        self._request = request
        self._done = False

    def __iter__(self) -> Iterator[HelperSegment]:
        return self

    def __next__(self) -> HelperSegment:
        while True:
            if self._done:
                raise StopIteration
            try:
                frame = self._client._wait_frame(self._helper, self._request)
            except BaseException:
                self._done = True
                raise
            ev = frame['ev']
            if ev == 'segment':
                words = [HelperWord(w['word'], w['start'], w['end']) for w in frame.get('words') or []]
                return HelperSegment(frame['start'], frame['end'], frame['text'], words)
            if ev == 'done':
                self._done = True
                raise StopIteration
            if ev == 'error':
                self._done = True
                _raise_for_error(frame, 'decode')

    def _finish(self) -> bool:
        """Mark the stream done; True only the first time."""
        if self._done:
            return False
        self._done = True
        return True

    def close(self) -> None:
        if not self._finish():
            return
        if self._client._on_helper_thread(self._helper):
            self._client._abandon(self._helper, self._request)
        else:
            self._client._cancel_request(self._helper, self._request)

    def __del__(self):
        # the collector may run this on a thread holding a client lock: no locks, no waiting
        try:
            if self._finish():
                self._client._abandon(self._helper, self._request)
        except Exception:
            pass


class HelperClient:
    def __init__(self, command: list[str] | None = None, src_dir: str | None = None):
        self._command = command or [sys.executable, '-u', '-m', 'transcribe_helper']
        self._src_dir = src_dir or SRC_DIR
        self._lock = threading.Lock()
        self._state = threading.Lock()
        self._helper: _Helper | None = None
        self._generations = itertools.count(1)
        self._ids = itertools.count(1)
        self._closed = False

    def _spawn(self) -> subprocess.Popen:
        proc = subprocess.Popen(
            self._command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            close_fds=True, cwd=self._src_dir, env={**os.environ, 'PYTHONPATH': self._src_dir})
        subprocess_registry.register(proc)
        return proc

    def _start_helper(self) -> _Helper:
        self._raise_if_closed()
        try:
            proc = self._spawn()
        except OSError as exc:
            raise ModelLoadError(f'transcription helper could not be started: {exc}') from exc
        helper = _Helper(proc, next(self._generations))
        try:
            for target in (self._read_stdout, self._read_stderr):
                thread = threading.Thread(target=target, args=(helper,), daemon=True, name='transcription-helper-io')
                thread.start()
                helper.threads.append(thread)
        except BaseException as exc:
            self._dispose(helper)
            raise ModelLoadError(f'transcription helper could not be started: {exc}') from exc
        with self._state:
            closed = self._closed
            if not closed:
                self._helper = helper
        if closed:
            self._dispose(helper)
            raise HelperRestartedError(_SHUT_DOWN_MESSAGE)
        return helper

    def _dispose(self, helper: _Helper) -> None:
        subprocess_registry.signal_process(helper.proc, signal.SIGKILL)
        self._fail_pending(helper)
        self._wait_exit(helper.proc, TERM_WAIT_S)
        for thread in helper.threads:
            thread.join(timeout=READER_JOIN_S)
        self._close_pipes(helper)
        subprocess_registry.unregister(helper.proc)

    def _on_helper_thread(self, helper: _Helper) -> bool:
        return threading.current_thread() in helper.threads

    def _current(self) -> _Helper | None:
        with self._state:
            return self._helper

    @staticmethod
    def _alive(helper: _Helper) -> bool:
        return not helper.dead and helper.proc.poll() is None

    def _usable(self, helper: _Helper) -> bool:
        return self._alive(helper) and helper.retiring is None

    def _holds(self, helper: _Helper, backend: str, requested: dict) -> bool:
        return self._usable(helper) and helper.loaded and helper.backend == backend and requested == helper.held

    def holds(self, backend: str, requested: dict) -> bool:
        helper = self._current()
        return helper is not None and self._holds(helper, backend, requested)

    def loaded_backend(self) -> str | None:
        helper = self._current()
        return helper.backend if helper is not None and self._usable(helper) and helper.loaded else None

    def current_model(self) -> str | None:
        helper = self._current()
        if helper is None or not self._usable(helper) or not helper.loaded:
            return None
        return helper.info.model

    def is_loaded(self, backend: str) -> bool:
        return self.loaded_backend() == backend

    def is_busy(self) -> bool:
        helper = self._current()
        return helper is not None and self._alive(helper) and (not helper.loaded or bool(helper.pending))

    def ensure_loaded(self, backend: str, requested: dict, request_extra: dict | None = None,
                      prepare: Callable[[], dict] | None = None, force: bool = False) -> LoadedInfo:
        with hold_cancellable(self._lock):
            self._raise_if_closed(_STOPPED_WHILE_LOADING)
            old = self._current()
            if old is not None:
                if not force and self._holds(old, backend, requested):
                    return dataclasses.replace(old.info, fresh=False)
                self._begin_drain(old, 'restart')
            prepared = prepare() if prepare is not None else {}
            if old is not None:
                self._await_reaped(old)
            self._raise_if_closed(_STOPPED_WHILE_LOADING)
            helper = self._start_helper()
            try:
                self._raise_if_closed(_STOPPED_WHILE_LOADING)
                info = self._start_and_load(helper, backend, requested, {**(request_extra or {}), **prepared})
                self._raise_if_closed(_STOPPED_WHILE_LOADING)
                return info
            except BaseException:
                self._stop(helper, 'failed')
                raise

    def _raise_if_closed(self, message: str = _SHUT_DOWN_MESSAGE) -> None:
        with self._state:
            closed = self._closed
        if closed:
            raise HelperRestartedError(message)

    def _start_and_load(self, helper: _Helper, backend: str, requested: dict, extra: dict) -> LoadedInfo:
        started = time.monotonic()
        ping = self._submit(helper, 'ping', {'op': 'ping'})
        self._wait_frame(helper, ping)
        logger.info(f"transcription helper answered after {time.monotonic() - started:.2f}s")
        fields = {**requested, **extra}
        request = self._submit(helper, 'load', {**fields, 'op': 'load', 'backend': backend})
        frame = self._wait_frame(helper, request)
        if frame['ev'] == 'error':
            _raise_for_error(frame, 'load', fields.get('device'))
        fallback = frame.get('fallback')
        held = dict(requested)
        # Only an auto device re-requests the CPU it fell back to; an explicit device keeps its own request.
        if fallback and fields.get('device_auto'):
            held = {**requested, 'device': frame.get('device'),
                    'cpu_threads': fields.get('fallback_cpu_threads', requested.get('cpu_threads'))}
        helper.held = held
        # Set last: a reader treats a set info as a loaded helper.
        helper.info = LoadedInfo(
            backend=backend, device=frame.get('device'), compute_type=frame.get('compute_type'),
            model=requested.get('model'), fallback=fallback, providers=frame.get('providers'),
            fresh=True, generation=helper.generation)
        return helper.info

    def decode_whisper(self, mode: str, path: str, language: str | None, options: dict,
                       generation: int) -> tuple[Iterator[HelperSegment], HelperInfo]:
        helper = self._current()
        if helper is None or helper.generation != generation or not helper.loaded:
            raise HelperRestartedError('transcription helper was replaced since the model was loaded')
        request = self._submit(helper, 'decode', {'op': 'decode', 'mode': mode, 'audio_path': path,
                                                  'language': language, 'options': options})
        frame = self._wait_frame(helper, request)
        if frame['ev'] == 'error':
            _raise_for_error(frame, 'decode')
        if frame['ev'] != 'info':
            self._kill(helper, 'transcription helper sent an unexpected frame')
            raise HelperCrashedError('transcription helper sent an unexpected frame')
        info = HelperInfo(frame.get('language'), frame.get('language_probability'))
        return _SegmentStream(self, helper, request), info

    def _decode_result(self, backend: str, mode: str, path: str, language: str | None, options: dict,
                       on_progress: Callable[[float, float], None] | None = None) -> dict:
        """Run a whole-file decode on the helper's loaded backend and return its result frame."""
        helper = self._current()
        if helper is None or not helper.loaded or helper.backend != backend:
            raise HelperRestartedError(f'transcription helper has no {backend} model loaded')
        request = self._submit(helper, 'decode', {
            'op': 'decode', 'mode': mode, 'audio_path': path, 'language': language, 'options': options})
        while True:
            frame = self._wait_frame(helper, request)
            ev = frame['ev']
            if ev == 'progress' and on_progress is not None:
                try:
                    on_progress(frame['done_s'], frame['total_s'])
                except BaseException:
                    self._cancel_request(helper, request)
                    raise
            elif ev == 'result':
                return frame
            elif ev == 'error':
                _raise_for_error(frame, 'decode')

    def decode_parakeet(self, path: str, language: str | None, workers: int, device: str,
                        on_progress: Callable[[float, float], None] | None = None) -> list[dict]:
        frame = self._decode_result('parakeet', 'parakeet', path, language,
                                    {'workers': workers, 'device': device}, on_progress)
        return frame['segments']

    def decode_mlx(self, path: str, language: str | None) -> tuple[list[dict], str | None]:
        frame = self._decode_result(WHISPER_BACKEND_MLX, protocol.MODE_MLX_WHISPER, path, language, {})
        return frame['segments'], frame.get('language')

    def terminate(self, reason: str = 'unload') -> bool:
        """Unload drains in-flight decodes then stops off-thread; shutdown kills now and is final. False if nothing to stop or a load is in flight."""
        if reason == 'shutdown':
            return self._shutdown_now()
        if not self._lock.acquire(blocking=False):
            return False
        try:
            helper = self._current()
            if helper is None:
                return False
            self._begin_drain(helper, reason)
            return True
        finally:
            self._lock.release()

    def _shutdown_now(self) -> bool:
        with self._state:
            self._closed = True
        helper = self._current()
        if helper is None:
            return False
        with helper.mu:
            if helper.retiring is None:
                helper.retiring = 'shutdown'
        self._kill(helper)
        self._stop(helper, 'shutdown')
        return True

    def _begin_drain(self, helper: _Helper, reason: str) -> None:
        """Refuse new requests; the drain thread stops the helper now if idle, else when its last request ends."""
        with helper.mu:
            if helper.retiring is None:
                helper.retiring = reason
            idle = not helper.pending and not helper.stopping
        if idle and not self._hand_off_stop(helper, reason):
            self._stop(helper, reason)

    def _stop(self, helper: _Helper, reason: str) -> None:
        """Stop and reap the helper once; a second caller waits for the first to finish."""
        with helper.mu:
            claimed = not helper.stopping
            helper.stopping = True
            if helper.retiring is None:
                helper.retiring = reason
        if not claimed:
            helper.reaped.wait(timeout=EXIT_WAIT_S + 2 * TERM_WAIT_S + 3 * READER_JOIN_S + 5)
            return
        try:
            self._shutdown(helper, reason)
        finally:
            with self._state:
                if self._helper is helper:
                    self._helper = None
            helper.reaped.set()

    def _hand_off_stop(self, helper: _Helper, reason: str) -> bool:
        """Start the thread that stops the helper; False when no thread could be started."""
        try:
            threading.Thread(target=self._stop, args=(helper, reason), daemon=True,
                             name='transcription-helper-drain').start()
            return True
        except RuntimeError:
            logger.warning('transcription helper drain thread could not start; stopping without it')
            return False

    def _spawn_stop_if_drained(self, helper: _Helper) -> None:
        """Called from the reader thread, which cannot join itself, so a retiring helper is stopped elsewhere."""
        with helper.mu:
            reason = helper.retiring
            due = reason is not None and not helper.pending and not helper.stopping
        if due:
            self._hand_off_stop(helper, reason)

    def _await_reaped(self, helper: _Helper) -> None:
        """Wait for a retiring helper's process to be gone; its own requests bound the wait."""
        while not helper.reaped.wait(CONSUMER_POLL_SECONDS):
            run_context.raise_if_cancelled()
            with helper.mu:
                reason = helper.retiring
                stopping = helper.stopping
                oldest = min((r.started for r in helper.pending.values()), default=None)
            if oldest is None:
                if not stopping:
                    self._stop(helper, reason or 'restart')
                continue
            past, limit = processing_timeouts.past_hard_timeout(time.monotonic() - oldest)
            if past:
                self._kill(helper, _hard_timeout_message(limit))
                self._stop(helper, reason or 'restart')

    @staticmethod
    def _wait_exit(proc: subprocess.Popen, timeout: float) -> bool:
        try:
            proc.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            return False

    def _shutdown(self, helper: _Helper, reason: str) -> None:
        logger.info(f"stopping transcription helper pid={helper.proc.pid} ({reason})")
        self._retire(helper, reason)
        proc = helper.proc
        if proc.poll() is None:
            self._send_exit(helper)
            if not self._wait_exit(proc, EXIT_WAIT_S) and not subprocess_registry.terminate_process(
                    proc, TERM_WAIT_S, TERM_WAIT_S):
                logger.error(f"transcription helper pid={proc.pid} did not exit after SIGKILL")
        for thread in helper.threads:
            thread.join(timeout=READER_JOIN_S)
        self._close_pipes(helper)
        subprocess_registry.unregister(proc)

    def _send_exit(self, helper: _Helper) -> None:
        # off-thread: a helper that stopped reading blocks the write and holds write_lock
        frame = {'op': 'exit', 'id': next(self._ids)}
        try:
            threading.Thread(target=self._send, args=(helper, frame), daemon=True,
                             name='transcription-helper-exit').start()
        except RuntimeError:
            pass

    @staticmethod
    def _close_pipes(helper: _Helper) -> None:
        proc = helper.proc
        # closing a stream a reader still blocks on would deadlock on the buffer lock
        streams = (proc.stdout, proc.stderr)
        reader_alive = dict(zip(streams, (t.is_alive() for t in helper.threads), strict=False))
        # the process is dead, so a blocked writer has failed and released write_lock
        locked = helper.write_lock.acquire(timeout=READER_JOIN_S)
        try:
            for stream, closable in ((proc.stdin, locked), *((s, not reader_alive.get(s, False)) for s in streams)):
                if closable:
                    try:
                        stream.close()
                    except (OSError, ValueError):
                        pass
        finally:
            if locked:
                helper.write_lock.release()

    def _retire(self, helper: _Helper, reason: str) -> None:
        with helper.mu:
            if helper.retired is None:
                helper.retired = reason
        self._fail_pending(helper)

    @staticmethod
    def _fail_pending(helper: _Helper) -> None:
        with helper.mu:
            helper.dead = True
            waiting = list(helper.pending.values())
            helper.pending.clear()
            for request in waiting:
                request.queue.put(_EXIT)

    def _kill(self, helper: _Helper, failure: str | None = None) -> None:
        with helper.mu:
            if failure and helper.failure is None:
                helper.failure = failure
            first = not helper.kill_sent
            helper.kill_sent = True
        # a late exit-frame write failing on the dying pipe must not signal a process that is already dying
        if first:
            subprocess_registry.signal_process(helper.proc, signal.SIGKILL)
        self._fail_pending(helper)
        if not self._wait_exit(helper.proc, TERM_WAIT_S):
            logger.error(f"transcription helper pid={helper.proc.pid} did not exit after SIGKILL")

    def _submit(self, helper: _Helper, kind: str, fields: dict) -> _Request:
        rid = next(self._ids)
        frame = {**fields, 'id': rid}
        data = protocol.encode_frame(frame)
        request = _Request(rid, kind)
        with helper.mu:
            if helper.retiring is not None or helper.retired is not None:
                raise HelperRestartedError('transcription helper was replaced since the model was loaded')
            if helper.dead:
                request.queue.put(_EXIT)
                return request
            helper.pending[rid] = request
        self._send(helper, frame, data)
        return request

    def _send(self, helper: _Helper, frame: dict, data: bytes | None = None) -> bool:
        data = data if data is not None else protocol.encode_frame(frame)
        try:
            with helper.write_lock:
                helper.proc.stdin.write(data)
                helper.proc.stdin.flush()
            return True
        except (OSError, ValueError):
            self._kill(helper)
            return False

    def _read_stdout(self, helper: _Helper) -> None:
        try:
            while True:
                frame = protocol.read_frame(helper.proc.stdout)
                if frame is None:
                    break
                protocol.validate_response(frame)
                if not self._route(helper, frame):
                    break
        except protocol.ProtocolError as exc:
            logger.warning(f"transcription helper protocol error: {exc}")
            self._kill(helper, 'transcription helper sent an invalid frame')
        except Exception:
            logger.exception('transcription helper output could not be read')
            self._kill(helper, 'transcription helper output could not be read')
        finally:
            self._fail_pending(helper)
            self._spawn_stop_if_drained(helper)

    def _route(self, helper: _Helper, frame: dict) -> bool:
        with helper.mu:
            request = helper.pending.get(frame.get('id'))
            terminal = False
            if request is not None:
                terminal = frame['ev'] in _TERMINAL
                if terminal:
                    del helper.pending[request.id]
                # an abandoned request keeps only its terminal frame, which its cancel waiter watches for
                if terminal or not request.abandoned:
                    request.queue.put(frame)
            # requests failed by a restart or kill have no queue left; their late frames are dropped
            ignorable = helper.dead or helper.retired is not None
        if request is None:
            if ignorable:
                return True
            self._kill(helper, 'transcription helper sent a frame for an unknown request')
            return False
        if terminal:
            self._spawn_stop_if_drained(helper)
        return True

    def _read_stderr(self, helper: _Helper) -> None:
        stream = helper.proc.stderr
        try:
            while True:
                raw = stream.readline(STDERR_READ_MAX)
                if not raw:
                    break
                overlong = len(raw) >= STDERR_READ_MAX and not raw.endswith(b'\n')
                more = overlong
                while more:
                    rest = stream.readline(STDERR_READ_MAX)
                    more = bool(rest) and not rest.endswith(b'\n')
                try:
                    self._on_stderr_line(helper, raw.decode('utf-8', 'replace').rstrip('\r\n'), plain=overlong)
                except Exception:
                    logger.exception('transcription helper stderr line could not be handled')
        except (OSError, ValueError):
            pass

    @staticmethod
    def _on_stderr_line(helper: _Helper, line: str, plain: bool = False) -> None:
        if line.startswith('@log ') and not plain:
            try:
                record = json.loads(line[5:])
                level, name, msg = int(record['level']), str(record['logger']), str(record['msg'])
            except (ValueError, TypeError, KeyError, RecursionError):
                pass
            else:
                logging.getLogger(name).log(level, msg)
                return
        line = ANSI_CSI_RE.sub('', line)[:STDERR_LINE_MAX]
        if not line.strip():
            return
        helper.stderr_tail.append(line)
        level = logging.INFO if all(part in line for part in BENIGN_STDERR_PARTS) else logging.WARNING
        logger.log(level, f"transcription helper stderr: {line}")

    def _wait_frame(self, helper: _Helper, request: _Request) -> dict:
        while True:
            try:
                frame = request.queue.get(timeout=CONSUMER_POLL_SECONDS)
            except queue.Empty:
                frame = None
            if frame is _EXIT:
                raise self._exit_error(helper, request)
            now = time.monotonic()
            # a chatty helper never times out the queue, so the checks also run on elapsed time
            terminal = frame is not None and frame['ev'] in _TERMINAL
            if not terminal and (frame is None or now - request.checked >= CONSUMER_POLL_SECONDS):
                request.checked = now
                self._check(helper, request)
            if frame is not None:
                return frame
            frame = self._on_idle(helper, request)
            if frame is not None:
                return frame

    def _check(self, helper: _Helper, request: _Request) -> None:
        try:
            run_context.raise_if_cancelled()
        except Exception:
            self._cancel_request(helper, request)
            raise
        elapsed = time.monotonic() - request.started
        if request.kind == 'ping':
            expired, message = elapsed >= START_DEADLINE_S, _start_timeout_message(START_DEADLINE_S)
        else:
            expired, limit = processing_timeouts.past_hard_timeout(elapsed)
            message = _hard_timeout_message(limit)
        if expired:
            self._kill(helper, message)
            raise self._exit_error(helper, request)

    def _on_idle(self, helper: _Helper, request: _Request):
        if helper.proc.poll() is None:
            return None
        # let the reader hand over frames the helper wrote before it exited
        helper.threads[0].join(timeout=READER_JOIN_S)
        try:
            frame = request.queue.get_nowait()
        except queue.Empty:
            raise self._exit_error(helper, request) from None
        if frame is _EXIT:
            raise self._exit_error(helper, request)
        return frame

    def _cancel_request(self, helper: _Helper, request: _Request) -> None:
        if request.kind in _STARTUP:
            self._kill(helper)
            return
        with helper.mu:
            live = request.id in helper.pending
        if not live:
            return
        if self._send(helper, {'op': 'cancel', 'id': next(self._ids), 'target': request.id}):
            deadline = time.monotonic() + CANCEL_GRACE_S
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    frame = request.queue.get(timeout=remaining)
                except queue.Empty:
                    break
                if frame is _EXIT or frame.get('ev') in _TERMINAL:
                    return
        self._give_up(helper, request)

    def _give_up(self, helper: _Helper, request: _Request) -> None:
        """The helper ignored the cancel: leave it to finish when other work is live, else kill it."""
        with helper.mu:
            request.abandoned = True
            others = any(r is not request and not r.abandoned for r in helper.pending.values())
            if helper.dead:
                return
            if not others and helper.retiring is None:
                # a request submitted after this point is refused, not killed with the helper
                helper.retiring = 'cancel'
        if not others:
            self._kill(helper)

    def _abandon(self, helper: _Helper, request: _Request) -> None:
        """Cancel a request nobody reads any more without blocking or taking a lock on the caller."""
        request.abandoned = True
        if helper.dead:
            return
        try:
            threading.Thread(target=self._cancel_request, args=(helper, request), daemon=True,
                             name='transcription-helper-cancel').start()
        except RuntimeError:
            pass

    def _exit_error(self, helper: _Helper, request: _Request) -> Exception:
        if not self._wait_exit(helper.proc, READER_JOIN_S):
            self._kill(helper)
        helper.threads[1].join(timeout=READER_JOIN_S)
        returncode = helper.proc.returncode
        tail = [redact_log_text(line) for line in helper.stderr_tail]  # the exception outlives the log scrub
        failure = helper.failure
        message = failure or _describe_exit(returncode)
        if request.kind in _STARTUP:
            exc = ModelLoadError(message)
            exc.returncode, exc.stderr_tail = returncode, tail
            return exc
        with helper.mu:
            first = not helper.crash_logged
            helper.crash_logged = True
        if first:
            logger.warning(f"{message}; stderr tail: {' | '.join(tail)}")
        return HelperCrashedError(message, returncode, tail)


def retry_restarted(call: Callable[[], T], reload: Callable[[], None] | None) -> T:
    """Run call; a HelperRestartedError (raised before anything was sent) reloads and resubmits, up to MAX_ATTEMPTS."""
    for attempt in range(MAX_ATTEMPTS):
        try:
            return call()
        except HelperRestartedError:
            if reload is None or attempt == MAX_ATTEMPTS - 1:
                raise
            reload()


class HelperPipeline:
    """Stand-in for a faster-whisper batched pipeline, bound to one helper generation."""
    mode = 'whisper_batched'

    def __init__(self, client: HelperClient, generation: int, reload: Callable[[], int] | None = None):
        self._client = client
        self._generation = generation
        self._reload = reload

    def transcribe(self, path: str, language: str | None = None,
                   **options) -> tuple[Iterator[HelperSegment], HelperInfo]:
        return retry_restarted(
            lambda: self._client.decode_whisper(self.mode, path, language, options, self._generation),
            self._reload_generation if self._reload is not None else None)

    def _reload_generation(self) -> None:
        self._generation = self._reload()


class HelperModel(HelperPipeline):
    """Stand-in for the sequential faster-whisper model."""
    mode = 'whisper_sequential'


_client = HelperClient()


def get_client() -> HelperClient:
    return _client
