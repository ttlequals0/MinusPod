"""In-flight pass-through downloads that the listener who started one can follow."""
import os
import threading
import time

PENDING = 'pending'
STREAMING = 'streaming'
DONE = 'done'
FAILED = 'failed'
INELIGIBLE = 'ineligible'

FIRST_BYTES_WAIT_SECONDS = 8
STALL_SECONDS = 60
CHUNK_BYTES = 64 * 1024
MP3_CONTENT_TYPES = ('audio/mpeg', 'audio/mp3')
_HEAD_BYTES = 3


class StreamAborted(Exception):
    """The followed download failed or stalled before the last byte."""


def looks_like_mp3(head: bytes) -> bool:
    """ID3 tag, or an MPEG-1/2/2.5 Layer III frame sync (rules out ADTS AAC)."""
    if head[:3] == b'ID3':
        return True
    return (len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0
            and (head[1] >> 1) & 3 == 1 and (head[1] >> 3) & 3 != 1)


class StreamEntry:
    """One download's progress; the job writes it, the starting request follows it."""

    def __init__(self):
        self.cond = threading.Condition()
        self.state = PENDING
        self.path = None
        self.length = None
        self.written = 0
        self.adopted = False
        self.fetched_live = False
        self.last_progress = time.monotonic()
        self._fd = None
        self._claimed = False

    def _set(self, state):
        self.state = state
        self.cond.notify_all()

    def ineligible(self):
        with self.cond:
            if self.state == PENDING:
                self._set(INELIGIBLE)

    def begin(self, path, headers):
        """Response headers are in and the temp file exists; decide eligibility from them."""
        with self.cond:
            if self.state == INELIGIBLE:
                return
            if self.state != PENDING:
                self._set(FAILED)  # a restarted download after bytes were exposed
                return
            content_type = (headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
            length = headers.get('Content-Length') or ''
            encoded = (headers.get('Content-Encoding') or 'identity').lower() != 'identity'
            if content_type not in MP3_CONTENT_TYPES or not length.isdigit() or int(length) == 0 or encoded:
                self._set(INELIGIBLE)
                return
            self.path = path
            self.length = int(length)

    def advance(self, total):
        """Bytes written so far; the first chunk's head decides the MP3 check."""
        with self.cond:
            if self.path is None or self.state not in (PENDING, STREAMING):
                return
            if self.state == PENDING:
                if total < _HEAD_BYTES:
                    return
                with open(self.path, 'rb') as fh:
                    head = fh.read(_HEAD_BYTES)
                if not looks_like_mp3(head):
                    self._set(INELIGIBLE)
                    return
                self._fd = os.open(self.path, os.O_RDONLY)
                self.state = STREAMING
            self.written = total
            self.last_progress = time.monotonic()
            self.cond.notify_all()

    def finish(self):
        with self.cond:
            if self.state == STREAMING:
                self._set(DONE)

    def fail(self):
        with self.cond:
            if self.state in (PENDING, STREAMING):
                self._set(FAILED)

    def wait_decided(self, timeout):
        """Block until the entry leaves pending or the timeout passes; returns the state."""
        deadline = time.monotonic() + timeout
        with self.cond:
            while self.state == PENDING:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.cond.wait(left)
            return self.state

    def claim(self, fetched):
        """A private read handle on the temp file, once; None when it cannot be followed."""
        with self.cond:
            if self._claimed or self._fd is None or self.state not in (STREAMING, DONE):
                return None
            self._claimed = True
            self.fetched_live = fetched
            reader = os.fdopen(os.dup(self._fd), 'rb')
        reader.seek(0)
        return reader

    def close(self):
        """The job is over: a download that never completed is failed, and the entry's own handle closes."""
        with self.cond:
            if self.state in (PENDING, STREAMING):
                self._set(FAILED)
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None

    def follow(self, reader):
        return StreamFollower(self, reader)


class StreamFollower:
    """Iterator over a growing temp file; raises StreamAborted so the client sees a short body.

    Under gunicorn a dead client is only noticed on the next yield, so STALL_SECONDS bounds the wait.
    """

    def __init__(self, entry, reader):
        self._entry = entry
        self._reader = reader
        self._sent = 0
        self._closed = False
        self._io = threading.Lock()

    def __iter__(self):
        return self

    def __next__(self):
        entry = self._entry
        if self._sent >= entry.length:
            raise StopIteration
        with entry.cond:
            while True:
                if self._closed:
                    raise StopIteration
                if entry.state == FAILED:
                    raise StreamAborted('download failed')
                available = min(entry.written, entry.length) - self._sent
                if available > 0:
                    break
                if entry.state == DONE:
                    raise StreamAborted('upstream ended short')
                left = STALL_SECONDS - (time.monotonic() - entry.last_progress)
                if left <= 0:
                    raise StreamAborted('download stalled')
                entry.cond.wait(left)
        with self._io:
            chunk = b'' if self._closed else self._reader.read(min(available, CHUNK_BYTES))
        if self._closed:
            raise StopIteration
        if not chunk:
            raise StreamAborted('temp file ended short')
        self._sent += len(chunk)
        return chunk

    def interrupt(self):
        """Wake a blocked __next__ from another thread; the fd stays open until close()."""
        with self._entry.cond:
            self._closed = True
            self._entry.cond.notify_all()

    def close(self):
        """Free the handle; idempotent."""
        self.interrupt()
        with self._io:
            self._reader.close()


_lock = threading.Lock()
_entries = {}


def expect(slug, episode_id):
    """Reserve the entry for a job about to start; None when one already exists."""
    with _lock:
        if (slug, episode_id) in _entries:
            return None
        entry = _entries[(slug, episode_id)] = StreamEntry()
        return entry


def register(slug, episode_id):
    """The job's entry: the reserved one, else a new one."""
    with _lock:
        entry = _entries.get((slug, episode_id))
        if entry is None:
            entry = _entries[(slug, episode_id)] = StreamEntry()
        entry.adopted = True
        return entry


def remove(slug, episode_id, entry):
    """Drop the entry and close its handle; returns whether a listener fetched live."""
    with _lock:
        if _entries.get((slug, episode_id)) is entry:
            del _entries[(slug, episode_id)]
    entry.close()
    return entry.fetched_live


def abandon(slug, episode_id, entry):
    """Drop an entry no job ever adopted; the check and the removal share the registry lock with register."""
    with _lock:
        if entry.adopted:
            return
        if _entries.get((slug, episode_id)) is entry:
            del _entries[(slug, episode_id)]
    entry.close()
