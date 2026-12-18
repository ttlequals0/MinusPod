"""Byte-count progress for a model download that runs in the calling thread."""
import contextlib
import os
import threading


def tree_bytes(path):
    """Bytes under path, partial downloads included; unreadable entries count as zero."""
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            with contextlib.suppress(OSError):
                total += os.path.getsize(os.path.join(root, name))
    return total


@contextlib.contextmanager
def report_progress(directory, lookup_total, on_progress, poll_seconds=1.0):
    """Call on_progress(done_bytes, total_or_None) about every poll_seconds while the with body runs.

    lookup_total() runs on the first tick, off the download path; the total is None until it returns.
    """
    if not on_progress:
        yield
        return
    stop = threading.Event()

    def poll():
        total, looked_up = None, False
        while not stop.wait(poll_seconds):
            if not looked_up:
                total, looked_up = lookup_total(), True
            done = tree_bytes(directory)
            on_progress(min(done, total) if total else done, total)

    poller = threading.Thread(target=poll, daemon=True)
    on_progress(0, None)
    poller.start()
    try:
        yield
    finally:
        stop.set()
        poller.join()
