"""Host facts that tests and modules share one seam for."""
import functools
import os
import sys


def is_macos() -> bool:
    return sys.platform == 'darwin'


@functools.cache
def proc_available() -> bool:
    """True when /proc is mounted with per-process stat files."""
    return os.path.exists('/proc/self/stat')
