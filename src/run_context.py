"""Per-run context: which episode a thread is working on.

Runs are threads. Pool workers (chunk uploads, detection windows, reviewer
ads) are bound to the run of the thread that submitted them, so per-run
state (token totals, run log) is looked up by thread, not by process.
"""
import copy
import threading
import time
from collections import defaultdict
from contextlib import contextmanager

import llm_route
from utils.url import url_has_userinfo

_lock = threading.Lock()
_by_thread: dict[int, 'RunContext'] = {}
_background_thread_flag = threading.local()


def mark_background_thread() -> None:
    """Flag the calling thread as the background queue processor loop (R2)."""
    _background_thread_flag.active = True


def clear_background_thread() -> None:
    """Undo mark_background_thread when the loop actually returns (tests
    call background_queue_processor synchronously on a reused thread)."""
    _background_thread_flag.active = False


def in_background_thread() -> bool:
    """True only inside the leader's background_queue_processor thread,
    never in a web request thread, even on the leader process."""
    return getattr(_background_thread_flag, 'active', False)


class TokenAccumulator:
    def __init__(self):
        self._lock = threading.Lock()
        self.active = False
        self.input_tokens = 0
        self.output_tokens = 0
        self.cost = 0.0

    def start(self):
        with self._lock:
            self.active = True
            self.input_tokens = 0
            self.output_tokens = 0
            self.cost = 0.0

    def add(self, input_tokens: int, output_tokens: int, cost: float) -> None:
        with self._lock:
            if not self.active:
                return
            self.input_tokens += input_tokens
            self.output_tokens += output_tokens
            self.cost += cost

    def is_active(self) -> bool:
        with self._lock:
            return self.active

    def collect_and_reset(self) -> dict:
        with self._lock:
            totals = {'input_tokens': self.input_tokens,
                      'output_tokens': self.output_tokens, 'cost': self.cost}
            self.active = False
            self.input_tokens = 0
            self.output_tokens = 0
            self.cost = 0.0
        return totals


class RunTiming:
    """Thread-safe wall-clock timing for one processing run."""

    def __init__(self, clock=None):
        self._lock = threading.Lock()
        self._elapsed = defaultdict(float)
        self._active = defaultdict(list)
        self._clock = clock or time.monotonic

    def add(self, name: str, seconds: float) -> None:
        if seconds < 0:
            return
        with self._lock:
            self._elapsed[name] += seconds

    @contextmanager
    def measure(self, name: str):
        started = self._clock()
        with self._lock:
            self._active[name].append(started)
        try:
            yield
        finally:
            finished = self._clock()
            with self._lock:
                starts = self._active[name]
                if started in starts:
                    starts.remove(started)
                self._elapsed[name] += finished - started
                if not starts:
                    del self._active[name]

    def snapshot(self) -> dict[str, float]:
        with self._lock:
            result = dict(self._elapsed)
            if not self._active:
                return result
            now = self._clock()
            for name, starts in self._active.items():
                result[name] = result.get(name, 0.0) + sum(
                    max(0.0, now - started) for started in starts)
            return result


_FORBIDDEN_ROUTE_KEYS = {'api_key', 'apikey', 'authorization', 'headers', 'secret', 'token'}

# Ledger attempt the calling thread is dispatching under, so a compatibility
# retry inside a provider adapter can be counted against it.
_dispatch = threading.local()
_llm_call = threading.local()


def begin_dispatch(attempt_id: str) -> None:
    """Mark `attempt_id` as the calling thread's active ledger attempt."""
    _dispatch.attempt_id = attempt_id


def end_dispatch() -> None:
    """Clear the calling thread's active ledger attempt."""
    _dispatch.attempt_id = None


def current_dispatch_attempt() -> str | None:
    """The calling thread's active ledger attempt, or None outside a dispatch."""
    return getattr(_dispatch, 'attempt_id', None)


def begin_llm_dispatch_context(metadata: dict) -> None:
    """Expose secret-free logical-call metadata to a per-request transport."""
    _llm_call.metadata = dict(metadata)
    _llm_call.first_attempt_id = None


def current_llm_dispatch_context() -> dict | None:
    """Current logical-call metadata for a provider transport callback."""
    return getattr(_llm_call, 'metadata', None)


def note_llm_dispatch(attempt_id: str) -> None:
    """Remember the first request row for the logical-call latency value."""
    if getattr(_llm_call, 'first_attempt_id', None) is None:
        _llm_call.first_attempt_id = attempt_id


def first_llm_dispatch_attempt() -> str | None:
    return getattr(_llm_call, 'first_attempt_id', None)


def end_llm_dispatch_context() -> None:
    _llm_call.metadata = None
    _llm_call.first_attempt_id = None


class RunContext:
    def __init__(self, slug: str, episode_id: str, run_id: str | None = None):
        self.slug = slug
        self.episode_id = episode_id
        self.key = f"{slug}:{episode_id}"
        self.run_id = run_id
        self.recorder = None
        self.tokens = TokenAccumulator()
        self.timing = RunTiming()
        self.timing.add('ffmpeg', 0.0)
        self.route_snapshot = None
        self.whisper_failover_used = False
        self.reviewer_skip_logged = False
        self._llm_failover_used = set()
        self._failover_usage_lock = threading.Lock()
        self._failover_account_id = None
        self.llm_cancel_check = lambda: None
        self.llm_cancel_exceptions = ()
        self.thread = threading.current_thread()
        # Monotonic start for the hard timeout; only a run that armed it is bound by it.
        self.started_at = time.monotonic()
        self.deadline_armed = False
        # Episode row before the run started; the cancel outcome compares it with the published one.
        self.episode_at_start = None
        self._thinking_notices = {}
        self._thinking_notice_lock = threading.Lock()
        self.stage_detail_at = float('-inf')

    def arm_deadline(self) -> None:
        self.deadline_armed = True

    def disarm_deadline(self) -> None:
        """Stop the deadline raising, so failure bookkeeping can pass its own ownership checks."""
        self.deadline_armed = False

    def note_llm_failover(self, phase: str, invoking_pass: int | None, original_slot: str | None = None) -> None:
        route = (self.route_snapshot or {}).get(phase, {})
        if phase == 'review' and route.get('gate', {}).get('review_provider') in (None, '', 'same_as_pass'):
            phase = 'verification' if invoking_pass == 2 else 'detection'
            route = (self.route_snapshot or {}).get(phase, {})
        slot = route.get('credential_slot') or original_slot
        if slot in ('primary', 'secondary'):
            with self._failover_usage_lock:
                self._llm_failover_used.add(slot)

    def pin_failover_account(self, account_id: str | None) -> str | None:
        """First standby account this run resolved; later routes compare against it."""
        with self._failover_usage_lock:
            if self._failover_account_id is None:
                self._failover_account_id = account_id
            return self._failover_account_id

    def note_whisper_failover(self) -> None:
        with self._failover_usage_lock:
            self.whisper_failover_used = True

    def failover_usage(self) -> dict | None:
        with self._failover_usage_lock:
            if self._llm_failover_used or self.whisper_failover_used:
                return {'llm': sorted(self._llm_failover_used), 'whisper': self.whisper_failover_used}
        return None

    def set_route_snapshot(self, snapshot: dict) -> None:
        """Store the non-secret per-phase route for this run. Rejects credential
        keys and any base_url that embeds userinfo credentials."""
        for phase in snapshot.values():
            if not isinstance(phase, dict):
                continue
            if _FORBIDDEN_ROUTE_KEYS & {k.lower() for k in phase}:
                raise ValueError("route snapshot must not contain credentials")
            base_url = phase.get('base_url')
            if url_has_userinfo(base_url):
                raise ValueError("route snapshot base_url must not embed credentials")
        self.route_snapshot = copy.deepcopy(snapshot)

    def add_thinking_notice(self, run_id: str, notice: dict) -> bool:
        """Add one notice to this run, deduplicated across worker threads."""
        if not run_id or run_id != self.run_id:
            return False
        key = (
            notice['pass'], notice['provider'], notice['model'],
            str(notice['requested']),
        )
        with self._thinking_notice_lock:
            current = self._thinking_notices.get(key)
            if current is None:
                self._thinking_notices[key] = copy.deepcopy(notice)
            elif current['compatibility'] == 'incompatible':
                current['compatibility'] = notice['compatibility']
            elif (notice['compatibility'] != 'incompatible'
                  and current['compatibility'] != notice['compatibility']):
                current['compatibility'] = 'incompatible'
        return True

    def thinking_notices(self, run_id: str) -> list[dict]:
        """Return this run's notices only when the run ID still matches."""
        if not run_id or run_id != self.run_id:
            return []
        with self._thinking_notice_lock:
            return copy.deepcopy(list(self._thinking_notices.values()))


def begin(slug: str, episode_id: str, run_id: str | None = None) -> RunContext:
    ctx = RunContext(slug, episode_id, run_id=run_id)
    with _lock:
        _by_thread[threading.get_ident()] = ctx
    return ctx


def end(ctx: RunContext) -> None:
    with _lock:
        if _by_thread.get(threading.get_ident()) is ctx:
            del _by_thread[threading.get_ident()]


def current() -> RunContext | None:
    with _lock:
        return _by_thread.get(threading.get_ident())


def current_run_id() -> str | None:
    return getattr(current(), 'run_id', None)


def find_run(run_id: str) -> RunContext | None:
    """The context bound to a run on any thread, or None once its thread has ended."""
    with _lock:
        return next((c for c in _by_thread.values() if c.run_id == run_id), None)


@contextmanager
def bound_to(ctx: RunContext):
    """Bind ctx to the calling thread, for bookkeeping done on a run's behalf."""
    ident = threading.get_ident()
    with _lock:
        previous = _by_thread.get(ident)
        _by_thread[ident] = ctx
    try:
        yield ctx
    finally:
        with _lock:
            if previous is None:
                _by_thread.pop(ident, None)
            else:
                _by_thread[ident] = previous


def raise_if_cancelled() -> None:
    """Raise the run's cancel exception if the user cancelled; no-op outside a run."""
    ctx = current()
    if ctx is not None:
        ctx.llm_cancel_check()


def is_cancellation(exc: BaseException) -> bool:
    """Whether exc is the run's cancel or ownership-lost signal."""
    ctx = current()
    return ctx is not None and isinstance(exc, ctx.llm_cancel_exceptions)


def record_ffmpeg_elapsed(seconds: float) -> None:
    """Add one ffmpeg subprocess's wall time to the current run."""
    ctx = current()
    if ctx is not None:
        ctx.timing.add('ffmpeg', seconds)


def route_for_phase(phase: str, *, apply_live_failover: bool = True) -> dict | None:
    """Return the run phase route with an optional live standby override."""
    ctx = current()
    if ctx is None or not ctx.route_snapshot:
        return None
    route = ctx.route_snapshot.get(phase)
    if route is None or not apply_live_failover or route.get('credential_slot') == 'failover':
        return route
    overridden = llm_route.apply_failover_dict({**route, 'phase': phase})
    if overridden.get('credential_slot') != 'failover':
        return route  # not overridden: return the stored entry unchanged
    overridden.pop('phase', None)
    return overridden


def run_in_worker_thread(fn):
    """Bind a pool task to the submitting thread's run. Call on the
    submitting thread: exe.submit(run_in_worker_thread(fn), *args)."""
    ctx = current()

    def bound(*args, **kwargs):
        if ctx is None:
            return fn(*args, **kwargs)
        ident = threading.get_ident()
        with _lock:
            _by_thread[ident] = ctx
        try:
            if ctx.recorder is not None:
                ctx.recorder.register_thread()
            return fn(*args, **kwargs)
        finally:
            if ctx.recorder is not None:
                ctx.recorder.unregister_thread()
            with _lock:
                if _by_thread.get(ident) is ctx:
                    del _by_thread[ident]
    return bound


_cleanup_review = threading.local()


@contextmanager
def cleanup_review(run_id, pattern_id):
    previous = getattr(_cleanup_review, 'attribution', None)
    _cleanup_review.attribution = {'cleanup_run_id': run_id, 'cleanup_pattern_id': pattern_id}
    try:
        yield
    finally:
        _cleanup_review.attribution = previous


def current_cleanup_review():
    return getattr(_cleanup_review, 'attribution', None) or {}
