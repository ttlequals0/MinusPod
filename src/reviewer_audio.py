"""Audio clips for the ad reviewer: capability probe, clip planning and extraction, per-run limits."""
import io
import json
import logging
import math
import os
import random
import re
import threading
import wave
from dataclasses import dataclass, field

import llm_route
from cancel import STOP_EXCEPTIONS
from config import reviewer_audio_enabled, reviewer_audio_padding_seconds
from database.error_text import redact_error
from llm_audio import MP3_BYTES_PER_SECOND, AudioClip, is_audio_rejection, provider_encodes_audio, user_content
from llm_client import get_llm_timeout
from utils.audio import get_audio_duration
from utils.audio_slice import slice_to_mp3
from utils.time import parse_iso_utc, utc_now, utc_now_iso

logger = logging.getLogger(__name__)

PROBE_SETTING = 'reviewer_audio_probe'
PROBE_TTL_SECONDS = 7 * 24 * 3600
PROBE_DEAF_TTL_SECONDS = 24 * 3600
PROBE_MAX_ENTRIES = 16
PROBE_TIMEOUT_SECONDS = 60.0
PROBE_PROMPT = 'Is this audio clip SILENT or does it contain a TONE? Answer with one word: SILENT or TONE.'
PROBE_TRIALS = 3
PROBE_ROUNDS = 2
PROBE_MAX_TOKENS = 2048
PROBE_SILENT, PROBE_TONE = 'SILENT', 'TONE'
PROBE_KINDS = (PROBE_SILENT, PROBE_TONE)
PROBE_CLIP_SECONDS = 1.6
PROBE_TONE_SECONDS = 0.8
PROBE_PAD_SECONDS = (PROBE_CLIP_SECONDS - PROBE_TONE_SECONDS) / 2

STATE_HEARD = 'heard'
STATE_REJECTED = 'rejected'
STATE_DEAF = 'deaf'
STATE_ERROR = 'error'
STATE_UNTESTED = 'untested'
CACHED_STATES = (STATE_HEARD, STATE_REJECTED, STATE_DEAF)

CLIP_MAX_SECONDS = 150.0
CLIP_EDGE_SECONDS = 30.0
EPISODE_AUDIO_CAP_SECONDS = 1800.0
MAX_FFMPEG_RUNS = 4
MAX_BYTES_IN_FLIGHT = 8 * 1024 * 1024
CLIP_ENCODE_ARGS = ('-b:a', '32k', '-ac', '1', '-ar', '16000')

AUDIO_USED = 'used'
AUDIO_FAILED = 'failed'
REASON_REJECTED = 'rejected_at_runtime'
REASON_EXTRACT_FAILED = 'extract_failed'
REASON_PROVIDER_ERROR = 'provider_error'
REASON_UNPARSEABLE = 'unparseable_response'
REASON_DISABLED = 'disabled'
REASON_NO_ORIGINAL = 'no_original'
REASON_UNSUPPORTED = 'unsupported'

_ffmpeg_slots = threading.BoundedSemaphore(MAX_FFMPEG_RUNS)
_probe_lock = threading.Lock()
_WORD_RE = re.compile(r"[a-z']+", re.IGNORECASE)
_PROBE_WORDS = {'silent': PROBE_SILENT, 'silence': PROBE_SILENT, 'tone': PROBE_TONE, 'tones': PROBE_TONE}
_NEGATORS = frozenset({'no', 'not', 'without', "isn't", 'isnt', 'never'})


def route_parts(route, provider=None, model=None):
    """(provider, base_url, model) of a Route or frozen route dict; the arguments fill gaps."""
    if route is None:
        return provider, None, model
    if isinstance(route, dict):
        return (route.get('provider_key') or provider, route.get('base_url'),
                route.get('configured_model') or model)
    return route.provider_key or provider, route.base_url, route.model_id or model


def _slot(route) -> str:
    slot = route.get('credential_slot') if isinstance(route, dict) else route.credential_slot
    return slot or llm_route.SLOT_PRIMARY


def route_key(provider, base_url, model) -> str:
    return f'{provider}|{base_url or ""}|{model}'


def _read_entries(db) -> dict:
    try:
        entries = json.loads(db.get_setting(PROBE_SETTING) or '{}')
    except (TypeError, ValueError):
        return {}
    return entries if isinstance(entries, dict) else {}


def _fresh(entry) -> bool:
    try:
        age = (utc_now() - parse_iso_utc(entry['checkedAt'])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return False
    ttl = PROBE_DEAF_TTL_SECONDS if entry.get('state') == STATE_DEAF else PROBE_TTL_SECONDS
    return entry.get('state') in CACHED_STATES and age < ttl


def cached_probe(db, provider, base_url, model) -> dict | None:
    """The stored result for this route while it is inside its TTL, else None."""
    entry = _read_entries(db).get(route_key(provider, base_url, model))
    return entry if isinstance(entry, dict) and _fresh(entry) else None


def _store(db, key, entry) -> None:
    with _probe_lock:
        entries = _read_entries(db)
        entries[key] = entry
        newest = sorted(entries.items(), key=lambda kv: str(kv[1].get('checkedAt')), reverse=True)
        db.set_setting(PROBE_SETTING, json.dumps(dict(newest[:PROBE_MAX_ENTRIES])), is_default=False)


def probe_view(state, provider, model, checked_at=None, message=None) -> dict:
    """The reviewerAudioProbe object the API serves."""
    return {'state': state, 'checkedAt': checked_at, 'provider': provider, 'model': model,
            'message': message}


def _entry_view(entry, provider, model) -> dict:
    return probe_view(entry['state'], provider, model, entry.get('checkedAt'), entry.get('message'))


def current_review_route():
    """The route a review call would use right now, resolved like the reviewer does outside a run."""
    detection = llm_route.resolve_route('detection')
    return llm_route.resolve_route(
        'review', pass_model=detection.model_id, pass_provider=detection.provider_key,
        pass_base_url=detection.base_url, pass_credential_slot=detection.credential_slot)


def probe_payload(db, route=None) -> dict:
    """The stored probe state for the current review route; untested when none is stored or it expired."""
    try:
        route = route or current_review_route()
    except Exception as e:
        logger.warning('Reviewer audio probe: review route not resolved: %s', redact_error(e, 200))
        return probe_view(STATE_UNTESTED, None, None)
    provider, base_url, model = route_parts(route)
    entry = cached_probe(db, provider, base_url, model)
    if entry is None:
        return probe_view(STATE_UNTESTED, provider, model)
    return _entry_view(entry, provider, model)


def _probe_wav(kind: str) -> bytes:
    """16 kHz mono 16-bit WAV: silence, or a centered 880 Hz tone between silent pads."""
    rate = 16000
    if kind == PROBE_TONE:
        tone = b''.join(int(12000 * math.sin(2 * math.pi * 880 * n / rate)).to_bytes(2, 'little', signed=True)
                        for n in range(int(PROBE_TONE_SECONDS * rate)))
        pad = bytes(2 * int(PROBE_PAD_SECONDS * rate))
        samples = pad + tone + pad
    else:
        samples = bytes(2 * int(PROBE_CLIP_SECONDS * rate))
    out = io.BytesIO()
    with wave.open(out, 'wb') as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples)
    return out.getvalue()


def _probe_kinds(rng=random) -> list:
    """Clip kinds for one probe run: at least one of each, so a constant answer cannot pass."""
    kinds = list(PROBE_KINDS) + [rng.choice(PROBE_KINDS) for _ in range(PROBE_TRIALS - len(PROBE_KINDS))]
    rng.shuffle(kinds)
    return kinds


def _parse_probe_answer(text: str):
    """SILENT or TONE when the answer names exactly one kind and no negator, else None."""
    words = [w.lower() for w in _WORD_RE.findall(text or '')]
    found = {_PROBE_WORDS[w] for w in words if w in _PROBE_WORDS}
    if len(found) != 1 or _NEGATORS.intersection(words):
        return None
    return found.pop()


def _ask_probe(client, model, provider, kind, timeout):
    """(text, finish_reason) the model gave for one probe clip."""
    clip = AudioClip(_probe_wav(kind), 'wav', 0.0, PROBE_CLIP_SECONDS)
    response = client.messages_create(
        model=model, max_tokens=PROBE_MAX_TOKENS, system='', temperature=0.0, timeout=timeout,
        messages=[{'role': 'user', 'content': user_content(PROBE_PROMPT, [clip], provider)}])
    return getattr(response, 'content', '') or '', getattr(response, 'finish_reason', None)


def _probe_round(client, model, provider, timeout):
    """(heard, error): heard is False at the first wrong answer; error is set for an unusable answer."""
    for kind in _probe_kinds():
        answer, finish_reason = _ask_probe(client, model, provider, kind, timeout)
        parsed = _parse_probe_answer(answer)
        if parsed is None:
            if finish_reason in ('length', 'max_tokens'):
                return False, 'The model ran out of output tokens before answering'
            if not answer.strip():
                return False, 'The model returned an empty answer'
            return False, "The model's answer was not SILENT or TONE"
        if parsed != kind:
            return False, None
    return True, None


def run_probe(db, route=None, client=None) -> dict:
    """Send silent or tone clips to the review route's model; store a heard, rejected or deaf result.

    A wrong answer gets one more round before deaf is stored. An error (timeout, 5xx, 429, network, auth,
    empty answer) is returned but never stored.
    """
    route = route or current_review_route()
    provider, base_url, model = route_parts(route)
    key = route_key(provider, base_url, model)

    def finish(state, message=None):
        view = probe_view(state, provider, model, utc_now_iso(), message)
        if state in CACHED_STATES:
            _store(db, key, {'state': state, 'checkedAt': view['checkedAt'], 'message': message})
        logger.info('Reviewer audio probe: provider=%s model=%s state=%s', provider, model, state)
        return view

    if not provider_encodes_audio(provider):
        return finish(STATE_REJECTED, 'This provider type takes no audio input')
    try:
        client = client or llm_route.client_for_route(route)
        timeout = min(get_llm_timeout(provider, _slot(route)), PROBE_TIMEOUT_SECONDS)
        for round_no in range(1, PROBE_ROUNDS + 1):
            heard, error = _probe_round(client, model, provider, timeout)
            if error:
                return finish(STATE_ERROR, error)
            if heard:
                return finish(STATE_HEARD)
            if round_no < PROBE_ROUNDS:
                logger.info('Reviewer audio probe: provider=%s model=%s mismatch in round %d, retrying',
                            provider, model, round_no)
        return finish(STATE_DEAF, 'The model answered but did not tell silence from a tone')
    except STOP_EXCEPTIONS:
        raise
    except Exception as e:
        message = redact_error(e, 300)
        return finish(STATE_REJECTED if is_audio_rejection(e) else STATE_ERROR, message)


def ensure_probe(db, route, client=None) -> dict:
    """The cached result for the route, or a fresh probe when none is stored or it expired."""
    provider, base_url, model = route_parts(route)
    entry = cached_probe(db, provider, base_url, model)
    if entry is not None:
        return _entry_view(entry, provider, model)
    return run_probe(db, route, client=client)


def mark_rejected(db, route, message) -> None:
    """Record that a real review call was refused for its audio, so later runs go text only."""
    provider, base_url, model = route_parts(route)
    _store(db, route_key(provider, base_url, model),
           {'state': STATE_REJECTED, 'checkedAt': utc_now_iso(), 'message': message})


def plan_clips(start: float, end: float, padding: float, duration: float | None = None):
    """Clip ranges (start, end) in episode seconds: one clip with padding, or two edge clips past the cap."""
    lo = max(0.0, start - padding)
    hi = end + padding if duration is None else min(end + padding, duration)
    if hi - lo <= 0:
        return []
    if hi - lo <= CLIP_MAX_SECONDS:
        return [(lo, hi)]
    first_end, last_start = start + CLIP_EDGE_SECONDS + padding, end - CLIP_EDGE_SECONDS - padding
    if first_end >= last_start:
        trim = (hi - lo - CLIP_MAX_SECONDS) / 2
        return [(lo + trim, hi - trim)]
    return [(lo, first_end), (max(last_start, 0.0), hi)]


def audio_prompt_note(clips) -> str:
    """The paragraph appended to a review prompt that carries clips."""
    ranges = ', '.join(f'{c.start:.1f}-{c.end:.1f}' for c in clips)
    return (
        f'Audio: {"clips" if len(clips) > 1 else "a clip"} of this candidate '
        f'{"are" if len(clips) > 1 else "is"} attached, covering episode seconds {ranges}. '
        'Every timestamp in your answer stays in episode seconds, not clip seconds. '
        'Where the audio and the transcript disagree about what is audible, such as music, '
        'a sung lyric or an untranscribed trailer, the audio outranks the transcript. '
        'The transcript wins on wording.')


class _ByteBudget:
    """Caps the clip bytes held at once; a lone request always proceeds."""

    def __init__(self, limit):
        self._limit, self._used = limit, 0
        self._cond = threading.Condition()

    def acquire(self, n):
        with self._cond:
            while self._used and self._used + n > self._limit:
                self._cond.wait()
            self._used += n

    def release(self, n):
        with self._cond:
            self._used -= n
            self._cond.notify_all()


_byte_budget = _ByteBudget(MAX_BYTES_IN_FLIGHT)


@dataclass
class AudioAttempt:
    """The audio side of one review call: the clips sent, or why none were, and how it ended."""
    clips: list = field(default_factory=list)
    reason: str | None = None
    state: str | None = None
    error: str | None = None
    reserved_bytes: int = 0

    @property
    def attached(self) -> bool:
        return bool(self.clips)

    @property
    def total_bytes(self) -> int:
        return sum(len(c.data) for c in self.clips)

    @property
    def seconds(self) -> float:
        return sum(c.end - c.start for c in self.clips)

    def fail(self, reason, error=None) -> None:
        self.state, self.reason, self.error = AUDIO_FAILED, reason, error

    def succeed(self) -> None:
        if self.clips and self.state is None:
            self.state = AUDIO_USED

    def close(self) -> None:
        """Release the byte reservation; safe to call twice."""
        if self.reserved_bytes:
            _byte_budget.release(self.reserved_bytes)
            self.reserved_bytes = 0

    def marker_value(self) -> dict | None:
        """The audioReview stored on the marker; None when audio played no part or an expected reason applied."""
        if self.state == AUDIO_USED:
            count = len(self.clips)
            return {'state': AUDIO_USED, 'reason': f'{count} clip{"s" if count > 1 else ""}, {self.seconds:.0f} s'}
        if self.state == AUDIO_FAILED:
            return {'state': AUDIO_FAILED, 'reason': self.reason}
        return None


class ReviewerAudioRun:
    """Audio clips for one review run: capability, episode budget and the per-run counters."""

    def __init__(self, db, *, slug, episode_id, original_path, probe_client=None, enabled=None):
        self.db, self.slug, self.episode_id = db, slug, episode_id
        self.original_path = original_path
        self._probe_client = probe_client
        self.enabled = self._read_enabled() if enabled is None else enabled
        self._padding = self._read_padding() if self.enabled else None
        self._lock = threading.Lock()
        self._duration_lock = threading.Lock()
        self._probe_gate = threading.Lock()
        self._duration = None
        self._duration_read = False
        self._capable = {}
        self._cap_logged = False
        self.clips_sent = self.bytes_sent = self.fallbacks = 0
        self.seconds_sent = 0.0

    @classmethod
    def off(cls):
        """A run with audio off that reads no settings."""
        return cls(None, slug=None, episode_id=None, original_path=None, enabled=False)

    @staticmethod
    def _read_enabled() -> bool:
        try:
            return reviewer_audio_enabled()
        except Exception as e:
            logger.warning('Reviewer audio switch not read, audio off: %s', redact_error(e, 200))
            return False

    @staticmethod
    def _read_padding() -> int:
        try:
            return reviewer_audio_padding_seconds()
        except Exception as e:
            logger.warning('Reviewer audio padding not read, using 30 s: %s', redact_error(e, 200))
            return 30

    def _tag(self) -> str:
        return f'[{self.slug}:{self.episode_id}]'

    def _heard(self, route, provider, model) -> bool:
        """Whether the probe says this route hears audio; one lookup or probe per route and run."""
        key = route_key(*route_parts(route, provider, model))
        with self._lock:
            known = self._capable.get(key)
        if known is not None:
            return known
        with self._probe_gate:
            with self._lock:
                known = self._capable.get(key)
            if known is None:
                known = (provider_encodes_audio(provider) and ensure_probe(
                    self.db, route, client=self._probe_client)['state'] == STATE_HEARD)
                with self._lock:
                    self._capable[key] = known
            return known

    def _file_duration(self):
        with self._duration_lock:
            if not self._duration_read:
                try:
                    self._duration = get_audio_duration(self.original_path)
                except Exception:
                    self._duration = None
                self._duration_read = True
            return self._duration

    def _claim_seconds(self, seconds) -> bool:
        with self._lock:
            if self.seconds_sent + seconds > EPISODE_AUDIO_CAP_SECONDS:
                return False
            self.seconds_sent += seconds
            return True

    def begin(self, route, provider, model, start, end) -> AudioAttempt:
        """Decide and build the clips for one candidate; never raises for an audio reason."""
        if not self.enabled:
            return AudioAttempt(reason=REASON_DISABLED)
        if not (self.original_path and os.path.exists(self.original_path)):
            return AudioAttempt(reason=REASON_NO_ORIGINAL)
        try:
            if not self._heard(route, provider, model):
                return AudioAttempt(reason=REASON_UNSUPPORTED)
        except STOP_EXCEPTIONS:
            raise
        except Exception as e:
            logger.error('%s Reviewer audio capability check failed: %s', self._tag(), redact_error(e, 300))
            return AudioAttempt(reason=REASON_UNSUPPORTED)
        try:
            ranges = plan_clips(start, end, self._padding, self._file_duration())
        except Exception as e:
            return self._failed(REASON_EXTRACT_FAILED, e)
        planned = sum(b - a for a, b in ranges)
        if not ranges:
            return self._failed(REASON_EXTRACT_FAILED, 'empty clip range')
        if not self._claim_seconds(planned):
            if not self._cap_logged:
                self._cap_logged = True
                logger.info('%s Reviewer audio: episode cap of %.0f s reached, later candidates go text only',
                            self._tag(), EPISODE_AUDIO_CAP_SECONDS)
            return AudioAttempt(reason='episode_cap')
        attempt = AudioAttempt(reserved_bytes=int(planned * MP3_BYTES_PER_SECOND))
        _byte_budget.acquire(attempt.reserved_bytes)
        try:
            attempt.clips = [self._extract(a, b) for a, b in ranges]
        except STOP_EXCEPTIONS:
            attempt.close()
            raise
        except Exception as e:
            attempt.close()
            return self._failed(REASON_EXTRACT_FAILED, e)
        return attempt

    def _extract(self, start, end) -> AudioClip:
        with _ffmpeg_slots:
            data = slice_to_mp3(self.original_path, start, end, CLIP_ENCODE_ARGS)
        return AudioClip(data, 'mp3', start, end)

    @staticmethod
    def _failed(reason, error) -> AudioAttempt:
        return AudioAttempt(reason=reason, state=AUDIO_FAILED, error=redact_error(error, 300))

    def mark_rejected(self, route, provider, model, message) -> None:
        """A real call was refused for its audio: later candidates and runs on this route go text only."""
        key = route_key(*route_parts(route, provider, model))
        with self._lock:
            self._capable[key] = False
        try:
            mark_rejected(self.db, route, message)
        except Exception as e:
            logger.warning('%s Reviewer audio rejection not stored: %s', self._tag(), redact_error(e, 200))

    def log_call(self, attempt, start, end) -> None:
        """The one line per review call; failures log at ERROR with the redacted provider message."""
        seg = f'segment={start:.1f}-{end:.1f}s'
        if attempt.state == AUDIO_USED:
            with self._lock:
                self.clips_sent += len(attempt.clips)
                self.bytes_sent += attempt.total_bytes
            ranges = ','.join(f'{c.start:.1f}-{c.end:.1f}' for c in attempt.clips)
            logger.info('%s Reviewer audio=attached clip=%ss bytes=%d %s',
                        self._tag(), ranges, attempt.total_bytes, seg)
        elif attempt.state == AUDIO_FAILED:
            with self._lock:
                self.fallbacks += 1
            logger.error('%s Reviewer audio=none reason=%s %s text-only review used; error: %s',
                         self._tag(), attempt.reason, seg, attempt.error or 'none')
        else:
            quiet = attempt.reason in (REASON_DISABLED, REASON_NO_ORIGINAL)
            logger.log(logging.DEBUG if quiet else logging.INFO,
                       '%s Reviewer audio=none reason=%s %s', self._tag(), attempt.reason, seg)

    def log_summary(self) -> None:
        if self.enabled:
            logger.info('%s Reviewer audio summary: clips=%d seconds=%.0f bytes=%d text_only_fallbacks=%d',
                        self._tag(), self.clips_sent, self.seconds_sent, self.bytes_sent, self.fallbacks)
