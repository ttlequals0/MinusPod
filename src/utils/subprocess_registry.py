"""Process registry for graceful shutdown.

Tracks long-running subprocesses (ffmpeg, whisper) so SIGTERM on the gunicorn worker can
escalate SIGTERM -> SIGKILL on them instead of leaving orphans. Thread-safe; prefer
``tracked_popen`` over bare ``register`` / ``unregister`` so cleanup is guaranteed.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
import time
from contextlib import contextmanager
from collections.abc import Iterator

import run_context

logger = logging.getLogger(__name__)

_lock = threading.Lock()
# Child -> owning run id; None for shared processes such as the transcription helper.
_processes: dict[subprocess.Popen, str | None] = {}


def _is_ffmpeg_command(args) -> bool:
    try:
        executable = args if isinstance(args, (str, bytes, os.PathLike)) else args[0]
        return os.path.basename(os.fsdecode(executable)) == 'ffmpeg'
    except (IndexError, TypeError, ValueError):
        return False


def _record_ffmpeg_elapsed(started: float | None) -> None:
    if started is None:
        return
    run_context.record_ffmpeg_elapsed(time.monotonic() - started)


def register(proc: subprocess.Popen, run_id: str | None = None) -> None:
    with _lock:
        _processes[proc] = run_id


def unregister(proc: subprocess.Popen) -> None:
    with _lock:
        _processes.pop(proc, None)


def terminate_all(timeout: float = 5.0) -> None:
    """SIGTERM every tracked process; SIGKILL any still alive after ``timeout``."""
    with _lock:
        victims = list(_processes)

    if not victims:
        return

    logger.warning("subprocess_registry: terminating %d tracked processes", len(victims))
    _terminate(victims, timeout)


def terminate_run(run_id: str, timeout: float = 5.0) -> int:
    """SIGTERM then SIGKILL the live children tagged with run_id; returns how many were signalled."""
    with _lock:
        victims = [p for p, owner in _processes.items() if owner == run_id and p.poll() is None]
    if victims:
        logger.warning("subprocess_registry: terminating %d child(ren) of run %s", len(victims), run_id)
        _terminate(victims, timeout)
    return len(victims)


def signal_process(proc: subprocess.Popen, sig: int) -> None:
    """Send sig; a process that is already gone is not an error."""
    try:
        proc.send_signal(sig)
    except ProcessLookupError:
        pass
    except OSError as exc:
        logger.warning("subprocess_registry: signal %s failed pid=%s: %s", sig, proc.pid, exc)


def _escalate(proc: subprocess.Popen, term_wait: float, kill_wait: float) -> bool:
    """Wait term_wait for a signalled process, then SIGKILL it and wait kill_wait; True once it has exited."""
    try:
        proc.wait(timeout=term_wait)
        return True
    except subprocess.TimeoutExpired:
        logger.warning("subprocess_registry: SIGKILL pid=%s after %.1fs", proc.pid, term_wait)
    signal_process(proc, signal.SIGKILL)
    try:
        proc.wait(timeout=kill_wait)
        return True
    except subprocess.TimeoutExpired:
        return False


def terminate_process(proc: subprocess.Popen, term_wait: float, kill_wait: float = 0.0) -> bool:
    """SIGTERM, wait term_wait, then SIGKILL and wait kill_wait; True once the process has exited."""
    signal_process(proc, signal.SIGTERM)
    return _escalate(proc, term_wait, kill_wait)


def _terminate(victims: list, timeout: float) -> None:
    for proc in victims:
        if proc.poll() is None:
            signal_process(proc, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    for proc in victims:
        _escalate(proc, max(0.0, deadline - time.monotonic()), 0.0)


@contextmanager
def tracked_popen(*args, **kwargs) -> Iterator[subprocess.Popen]:
    command = args[0] if args else kwargs.get('args')
    started = time.monotonic() if _is_ffmpeg_command(command) else None
    proc = subprocess.Popen(*args, **kwargs)
    register(proc, run_id=run_context.current_run_id())
    try:
        yield proc
    finally:
        unregister(proc)
        if proc.poll() is not None:
            _record_ffmpeg_elapsed(started)


def tracked_run(
    args,
    *,
    timeout: float | None = None,
    check: bool = False,
    input: bytes | None = None,
    capture_output: bool = False,
    stdout=None,
    stderr=None,
    stdin=None,
    **kwargs,
) -> subprocess.CompletedProcess:
    """Drop-in replacement for ``subprocess.run`` that registers the child.

    With ``subprocess.run`` the Python signal handler only fires between C calls, so a child
    can outlive a SIGTERM to the worker and become an orphan under PID 1 if gunicorn then
    SIGKILLs it. Popen plus the registry lets ``terminate_all`` (called from the graceful-shutdown
    handler) forward SIGTERM, then SIGKILL after a deadline, to every tracked child.
    """
    if capture_output:
        if stdout is not None or stderr is not None:
            raise ValueError("capture_output may not be used with stdout/stderr")
        stdout = subprocess.PIPE
        stderr = subprocess.PIPE

    if input is not None:
        if stdin is not None:
            raise ValueError("input may not be used with stdin")
        stdin = subprocess.PIPE

    started = time.monotonic() if _is_ffmpeg_command(args) else None
    proc = subprocess.Popen(
        args,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        **kwargs,
    )
    register(proc, run_id=run_context.current_run_id())
    try:
        try:
            stdout_data, stderr_data = proc.communicate(input=input, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            proc.kill()
            # Drain pipes so FDs close and the child actually reaps.
            drained_stdout, drained_stderr = proc.communicate()
            # Mirror stdlib `subprocess.run` contract: populate the
            # exception's stdout/stderr so callers that handle the
            # timeout can still inspect what was produced.
            e.stdout = drained_stdout
            e.stderr = drained_stderr
            raise
        completed = subprocess.CompletedProcess(
            args=args,
            returncode=proc.returncode,
            stdout=stdout_data,
            stderr=stderr_data,
        )
        if check and completed.returncode != 0:
            raise subprocess.CalledProcessError(
                completed.returncode, args, completed.stdout, completed.stderr
            )
        return completed
    finally:
        unregister(proc)
        _record_ffmpeg_elapsed(started)
