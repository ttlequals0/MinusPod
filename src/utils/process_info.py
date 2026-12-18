"""Process facts: start time and state (from /proc where it exists, psutil elsewhere) and container detection."""
import os

try:
    import psutil
except ImportError:
    psutil = None

_PROC_ROOT = '/proc'


def running_in_container() -> bool:
    """True under Docker, by the DOCKER_CONTAINER variable or /.dockerenv."""
    return bool(os.environ.get('DOCKER_CONTAINER')) or os.path.exists('/.dockerenv')


def _proc_available() -> bool:
    return os.path.exists(f'{_PROC_ROOT}/self/stat')


def pid_stat(pid: int) -> tuple[float, str] | None:
    """(start time, state letter) for pid, or None when unreadable.

    The source is fixed per host (/proc if mounted, else psutil), so stored values only ever
    meet values from the same source.
    """
    if _proc_available():
        try:
            with open(f'{_PROC_ROOT}/{pid}/stat') as fd:
                fields = fd.read().rpartition(')')[2].split()
            return float(fields[19]), fields[0]
        except (OSError, IndexError, ValueError):
            return None
    if psutil is None:
        return None
    try:
        proc = psutil.Process(pid)
        return proc.create_time(), 'Z' if proc.status() == psutil.STATUS_ZOMBIE else 'S'
    except (psutil.Error, OSError, ValueError):
        return None
