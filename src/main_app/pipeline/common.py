"""Shared stage helpers: status publishing, stage timing, settings reads, transient-error classification."""
import functools
import inspect
import logging
import os
import shutil
import tempfile
from contextlib import contextmanager
import requests
import requests.exceptions
from cancel import ProcessingHardTimeout, _check_cancel

from config import (
    MIN_CUT_CONFIDENCE, ALLOWED_AUDIO_BITRATES, ALLOWED_AUDIO_ENCODER_COMPRESSION_LEVELS,
    ModelNotConfiguredError, is_pending_review,
)

from llm_client import (
    is_retryable_error, is_llm_api_error, is_limit_exceeded_error, ProviderRateLimitedError,
)

import run_context
from transcriber import CDN_REFUSED_PREFIX
from utils.errors import (
    AudioNotReadyError, AudioTooLargeError, HelperCrashedError,
    LocalTranscriptionUnavailableError, ModelLoadError, NoSpeechDetectedError, ServiceUnavailableError,
    TranscriptionRejectedError, YouTubeAccessBlockedError, YouTubeVideoUnavailableError,
)

from main_app.pipeline.shared import (db, status_service)

audio_logger = logging.getLogger('podcast.audio')


def _require_publication_owner(slug: str, episode_id: str) -> None:
    """Stop a run that cannot prove its durable lease before publication."""
    ctx = run_context.current()
    run_id = getattr(ctx, 'run_id', None)
    if run_id:
        _check_cancel(None, slug, episode_id, run_id)


@functools.lru_cache(maxsize=None)
def _method_accepts_run_id(method: str) -> bool:
    params = inspect.signature(getattr(status_service, method)).parameters
    return 'run_id' in params or any(
        p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())


def _publish_status(method: str, slug: str, episode_id: str, *args):
    _require_publication_owner(slug, episode_id)
    run_id = getattr(run_context.current(), 'run_id', None)
    fn = getattr(status_service, method)
    if run_id and _method_accepts_run_id(method):
        return fn(slug, episode_id, *args, run_id=run_id)
    return fn(slug, episode_id, *args)


@contextmanager
def _measure_run_stage(name: str):
    """Measure one stage when the caller is bound to a processing run."""
    ctx = run_context.current()
    if ctx is None:
        yield
        return
    with ctx.timing.measure(name):
        yield


def get_min_cut_confidence() -> float:
    """Minimum confidence for cutting an ad from audio.

    Set by the 'min_cut_confidence' setting (aggressiveness slider): lower
    removes more potential ads, higher only high-confidence ones. Defaults to
    MIN_CUT_CONFIDENCE from config.py.
    """
    try:
        value = db.get_setting('min_cut_confidence')
        if value:
            threshold = float(value)
            # Clamp to valid range
            return max(0.50, min(0.95, threshold))
    except (ValueError, TypeError):
        pass
    return MIN_CUT_CONFIDENCE


def resolve_audio_encode_settings() -> tuple[str, str]:
    """Global bitrate and libmp3lame compression level for an AudioProcessor."""
    bitrate = db.get_setting('audio_bitrate') or '128k'
    if bitrate not in ALLOWED_AUDIO_BITRATES:
        bitrate = '128k'
    compression_level = db.get_setting('audio_encoder_compression_level') or 'default'
    if compression_level not in ALLOWED_AUDIO_ENCODER_COMPRESSION_LEVELS:
        compression_level = 'default'
    return bitrate, compression_level


def resolve_output_settings(slug, podcast=None):
    """AudioProcessor kwargs for one feed plus whether leveling is on; the full pipeline and recut both use it."""
    bitrate, compression_level = resolve_audio_encode_settings()
    audio_output = db.resolve_audio_output(slug, podcast=podcast)
    normalize_enabled = db.resolve_audio_normalize(slug, podcast=podcast)
    if normalize_enabled:
        audio_output['mp3_stream_copy_enabled'] = False
    return dict(bitrate=bitrate, compression_level=compression_level, **audio_output), normalize_enabled


def apply_loudness_leveling(slug, episode_id, processor, enabled, processed_path,
                            run_stats=None, cancel_event=None):
    """Optional second ffmpeg pass on the final cut audio; a failed pass keeps the un-normalized file."""
    if run_stats is not None:
        run_stats['normalization_skipped'] = not enabled
    if enabled:
        intensity = db.get_setting('audio_normalize_intensity') or 'normal'
        with _measure_run_stage('normalization'):
            normalized_path = processor.normalize_audio(processed_path, intensity=intensity)
        if normalized_path:
            if os.path.exists(processed_path):
                try:
                    os.unlink(processed_path)
                except OSError as e:
                    audio_logger.warning(
                        f"[{slug}:{episode_id}] Failed to remove pre-normalize file: {e}")
            processed_path = normalized_path
            audio_logger.info(f"[{slug}:{episode_id}] Applied audio normalization ({intensity})")
        else:
            audio_logger.warning(
                f"[{slug}:{episode_id}] Normalize pass failed, keeping un-normalized output")
    _check_cancel(cancel_event, slug, episode_id)
    return processed_path


_CDN_TRANSIENT_PATTERNS = (
    'cdn not ready', 'cdn timeout', 'cdn server error', 'cdn check failed', 'cdn blocked',
)


def is_known_upstream_error(error: Exception) -> bool:
    """Whether an error is a recognized upstream or network condition, not a fall-through to the default."""
    return (
        isinstance(error, (
            AudioNotReadyError, ServiceUnavailableError, ProviderRateLimitedError, ModelLoadError,
            YouTubeAccessBlockedError, requests.RequestException, ConnectionError, TimeoutError,
        ))
        or is_retryable_error(error)
        or any(pattern in str(error).lower() for pattern in _CDN_TRANSIENT_PATTERNS)
    )


def is_transient_error(error: Exception) -> bool:
    """Whether an error is transient (worth retrying) or permanent.

    Delegates LLM API classification to llm_client.is_retryable_error(), then
    checks network, OOM, CDN and audio-format errors.
    """
    # Typed before any message pattern: their text may mention words the patterns read as permanent.
    if isinstance(error, (ProcessingHardTimeout, HelperCrashedError)):
        return True

    if isinstance(error, NoSpeechDetectedError):
        return False

    # Unconfigured model is operator-fixable but never self-resolves on retry.
    if isinstance(error, ModelNotConfiguredError):
        return False

    # Endpoint-unreachable errors are transient by definition; with the
    # offline queue (#482) disabled this keeps today's retry behavior.
    if isinstance(error, ServiceUnavailableError):
        return True

    # YouTube's verdict, typed at the download (youtube.download.classify_error). Checked before the
    # message patterns: the bot check names "authentication" but lifts on its own or with cookies.
    if isinstance(error, YouTubeAccessBlockedError):
        return True
    if isinstance(error, YouTubeVideoUnavailableError):
        return False

    # Whisper API auth rejection: a retry sends the same bad credentials (#806).
    if isinstance(error, TranscriptionRejectedError) and error.status in (401, 403):
        return False

    # Provider spend/usage limits are terminal until the operator adds
    # credits or raises the limit (#491).
    if is_limit_exceeded_error(error):
        return False

    # Held 429s (#696) are transient throttles: the hold-enabled branch in
    # _handle_processing_failure intercepts them first; disabled, they fall
    # through to the legacy rate-limited retry path.
    if isinstance(error, ProviderRateLimitedError):
        return True

    # Oversized enclosures never shrink on retry; the operator can raise
    # MAX_AUDIO_DOWNLOAD_MB and reprocess (#493).
    if isinstance(error, AudioTooLargeError):
        return False

    # Missing local Whisper packages need an install or a backend change (#795).
    if isinstance(error, LocalTranscriptionUnavailableError):
        return False

    # A GPU too full to load the model frees up; an OOM mid-transcription stays permanent below.
    if isinstance(error, ModelLoadError):
        return True

    # Network/connection errors are transient
    if isinstance(error, (
        requests.exceptions.Timeout,
        requests.exceptions.ConnectionError,
        ConnectionError,
        TimeoutError,
    )):
        return True

    # Delegate LLM API error checks to the shared classifier
    if is_retryable_error(error):
        return True

    # Known LLM API error that wasn't retryable: permanent
    if is_llm_api_error(error):
        return False

    # Permanent errors - don't retry
    if isinstance(error, (
        ValueError,
        FileNotFoundError,
        PermissionError,
        TypeError,
    )):
        return False

    # Check error message for patterns
    error_msg = str(error).lower()

    # OOM errors are PERMANENT - retrying without more RAM won't help
    oom_patterns = [
        'out of memory', 'oom', 'cuda out of memory',
        'cannot allocate memory', 'memory allocation failed',
        'killed', 'memoryerror', 'torch.cuda.outofmemoryerror',
    ]
    if any(pattern in error_msg for pattern in oom_patterns):
        return False

    # CDN errors are transient. A refusal of one User-Agent is not, and is
    # matched below; a 403 that ignores the identifier is a block that lifts.
    if any(pattern in error_msg for pattern in _CDN_TRANSIENT_PATTERNS):
        return True

    # Permanent content/auth errors. 404 / "not found" is deliberately absent:
    # a freshly published episode 404s briefly while the host provisions the
    # media URL, so it is transient (the retry cap still fails a dead link).
    permanent_patterns = [
        'invalid audio', 'unsupported format', 'corrupt',
        'authentication', 'unauthorized', 'forbidden',
        '400 ', '401 ', '403 ',
        # A refusal answers the same way on every retry.
        CDN_REFUSED_PREFIX.lower(),
        # Local feeds have no upstream to retry against: a missing retained
        # original never recovers on its own, so retrying just burns the
        # full ladder before landing on permanently_failed anyway.
        'original audio missing',
    ]
    if any(pattern in error_msg for pattern in permanent_patterns):
        return False

    # Default: assume transient for unknown errors (safer to retry)
    return True


def _setting_float(db, key: str, default: float, allow_zero: bool = False) -> float:
    """Read a float setting, falling back on missing/invalid values.

    allow_zero: accept 0 as valid (for settings where 0 means disabled).
    """
    value = db.get_setting(key)
    if value is None or value == '':
        return default
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        audio_logger.warning(f"Invalid float for setting {key!r}: {value!r}; using default {default}")
        return default
    if parsed > 0 or (allow_zero and parsed == 0):
        return parsed
    return default


def refresh_feed_rss(slug):
    """Force-rebuild one feed's served RSS when the feed is configured."""
    from main_app.feeds import get_feed_map, refresh_rss_feed
    feed_map = get_feed_map()
    if slug in feed_map:
        refresh_rss_feed(slug, feed_map[slug]['in'], force=True)


def rebuild_recents():
    """Rebuild the Recents feed from the current servable episodes."""
    from recents_feed import rebuild_recents_feed
    rebuild_recents_feed()


def _refresh_rss_for_slug(slug, episode_id):
    """Force-refresh the RSS feed cache for ``slug``, logging on failure."""
    try:
        refresh_feed_rss(slug)
        rebuild_recents()
    except Exception as cache_err:
        audio_logger.warning(f"[{slug}:{episode_id}] Failed to regenerate RSS cache: {cache_err}")


def record_file_size(run_stats, key, path):
    """Stamp a file's byte size into run_stats[key]; a missing file leaves it unset."""
    try:
        run_stats[key] = os.path.getsize(path)
    except (OSError, TypeError):
        pass


def _copy_retained_original_to_temp(original_path):
    """Copy a retained original to a fresh temp file so the later retain-move and
    cleanup-unlink operate on the copy, never on the retained original. Returns
    the temp path."""
    fd, tmp_path = tempfile.mkstemp(suffix='.mp3')
    os.close(fd)
    shutil.copyfile(original_path, tmp_path)
    return tmp_path


def render_cuts(processor, input_path, audio_segments, duration, detect_only=False, **barriers):
    """Cut audio_segments out of input_path: (output_path, applied_cuts), or None when ffmpeg fails.

    Detect-only renders nothing: the output is a copy of the input, and applied_cuts are the cuts a render would
    apply, so marker state and learning match standard mode."""
    if not detect_only:
        return processor.process_episode(input_path, audio_segments, **barriers)
    return (_copy_retained_original_to_temp(input_path),
            processor.compute_applied_cuts(audio_segments, duration, **barriers))


def marker_stats(markers) -> dict:
    """Counts of cut, held and other uncut markers for run_stats."""
    cut = sum(1 for m in markers if m.get('was_cut'))
    held = sum(1 for m in markers if is_pending_review(m))
    return {'cut': cut, 'held': held, 'not_cut': len(markers) - cut - held}
