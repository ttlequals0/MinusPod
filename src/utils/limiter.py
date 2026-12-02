"""Counting limiter whose limit can change while holders and waiters exist."""
import threading


class ResizableLimiter:
    """Admits at most `limit` holders; a new limit applies to the next acquire without replacing the lock."""

    def __init__(self, limit: int = 1):
        self._cond = threading.Condition()
        self._limit = max(1, int(limit))
        self._held = 0

    @property
    def limit(self) -> int:
        with self._cond:
            return self._limit

    def set_limit(self, limit: int) -> None:
        """Apply a new limit; holders keep running, waiters re-check against it."""
        limit = max(1, int(limit))
        with self._cond:
            if limit != self._limit:
                self._limit = limit
                self._cond.notify_all()

    def acquire(self, blocking: bool = True) -> bool:
        with self._cond:
            if not blocking and self._held >= self._limit:
                return False
            self._cond.wait_for(lambda: self._held < self._limit)
            self._held += 1
            return True

    def release(self) -> None:
        with self._cond:
            if self._held <= 0:
                raise ValueError('release without a matching acquire')
            self._held -= 1
            self._cond.notify_all()
