"""Process-wide count of committed writes on any Database connection."""
import threading

_lock = threading.Lock()
_generation = 0


def current() -> int:
    return _generation


def bump() -> None:
    global _generation
    with _lock:
        _generation += 1
