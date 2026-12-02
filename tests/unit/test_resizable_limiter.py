import threading
import time

from utils.limiter import ResizableLimiter


def _start(target):
    t = threading.Thread(target=target, daemon=True)
    t.start()
    return t


def test_raising_the_limit_releases_waiters():
    limiter = ResizableLimiter(1)
    limiter.acquire()
    admitted = threading.Event()

    def waiter():
        limiter.acquire()
        admitted.set()

    t = _start(waiter)
    assert not admitted.wait(0.2)
    limiter.set_limit(2)
    assert admitted.wait(2)
    t.join(2)


def test_lowering_the_limit_blocks_until_holders_drop_below_it():
    limiter = ResizableLimiter(3)
    for _ in range(3):
        limiter.acquire()
    limiter.set_limit(1)
    assert limiter.acquire(blocking=False) is False
    limiter.release()
    limiter.release()
    assert limiter.acquire(blocking=False) is False
    limiter.release()
    assert limiter.acquire(blocking=False) is True


def test_nonblocking_acquire_fails_at_the_limit():
    limiter = ResizableLimiter(1)
    assert limiter.acquire(blocking=False) is True
    assert limiter.acquire(blocking=False) is False


def test_concurrent_acquire_release_never_exceeds_the_limit():
    limiter = ResizableLimiter(2)
    active = 0
    peak = 0
    guard = threading.Lock()

    def worker():
        nonlocal active, peak
        for _ in range(20):
            limiter.acquire()
            with guard:
                active += 1
                peak = max(peak, active)
            time.sleep(0.001)
            with guard:
                active -= 1
            limiter.release()

    threads = [_start(worker) for _ in range(8)]
    for t in threads:
        t.join(10)
    assert peak <= 2 and active == 0
    assert limiter.acquire(blocking=False) and limiter.acquire(blocking=False)


def test_limit_floor_is_one():
    limiter = ResizableLimiter(0)
    assert limiter.limit == 1
    limiter.set_limit(-3)
    assert limiter.limit == 1


def test_an_unchanged_limit_does_not_wake_waiters():
    limiter = ResizableLimiter(1)
    limiter.acquire()
    wakeups = []
    original = limiter._cond.notify_all
    limiter._cond.notify_all = lambda: (wakeups.append(1), original())[1]
    limiter.set_limit(1)
    assert wakeups == []
    limiter.set_limit(2)
    assert wakeups == [1]
