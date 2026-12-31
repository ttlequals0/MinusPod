"""Audio chunk extraction, segment merging and chunk sizing helpers."""

import logging
import math
import tempfile
import os
import re
import subprocess
import utils.audio
from utils.segments import is_word_segment, words_spell_text
from utils.errors import AudioExtractionTimeout
from utils.gpu import get_available_memory_gb
from utils.http import safe_url_for_log
from utils.text import transcript_gaps
import utils.subprocess_registry
from utils.ffmpeg_run import SAFE_MEDIA_INPUT_ARGS
from config import (
    CHUNK_MIN_DURATION_SECONDS,
    CHUNK_MAX_DURATION_SECONDS,
    CHUNK_DEFAULT_DURATION_SECONDS,
    MEMORY_SAFETY_MARGIN,
    WHISPER_MEMORY_PROFILES,
    WHISPER_DEFAULT_PROFILE,
    FFMPEG_LONG_TIMEOUT,
    FFMPEG_CHUNK_TIMEOUT,
)
from transcriber import common, settings, local

logger = logging.getLogger('transcriber')


# Whisper's encoder window. A clip handed to BatchedInferencePipeline longer
# than this is silently truncated to its first 30s.
WHISPER_CHUNK_SECONDS = 30.0

# Shortest clip worth handing to the pipeline.
MIN_CLIP_SECONDS = 0.1

# Largest chunk sent to a remote API (they reject uploads near 25 MB).
API_UPLOAD_LIMIT_BYTES = 24 * 1024 * 1024
_oversize_copy_logged: set[str] = set()


def extract_audio_chunk(
    audio_path: str,
    start_time: float,
    end_time: float,
    preprocess: bool = False,
    flac: bool = False,
    raw_copy: bool = False,
) -> str | None:
    """Extract a time range (seconds) from an audio file using ffmpeg.

    preprocess: apply the preprocess_audio filter chain in this pass; callers must then
        skip preprocessing downstream (transcribe(..., preprocessed=True)).
    flac: encode FLAC (ready for API upload) instead of PCM WAV.
    raw_copy: stream-copy the span of an MP3 source instead of decoding, filtering and re-encoding it,
        for remote APIs that normalise on their own; ignored for other sources.

    Returns the temporary chunk path (caller cleans it up), or None on failure.
    """
    raw_copy = raw_copy and audio_path.lower().endswith('.mp3')
    suffix = '.mp3' if raw_copy else '.flac' if flac else '.wav'
    tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
    output_path = tmp.name
    tmp.close()

    success = False
    try:
        duration = end_time - start_time
        cmd = [
            'ffmpeg', *SAFE_MEDIA_INPUT_ARGS, '-y',
            '-ss', str(start_time),
            '-i', audio_path,
            '-t', str(duration),
            # Ignore embedded cover art (#556): FLAC output can carry pictures, so a
            # malformed APIC frame (ID3 says PNG, bytes are JPEG) aborts the extract.
            '-vn',
        ]
        if not raw_copy:
            cmd += ['-ar', '16000', '-ac', '1']  # Whisper native rate, mono
            if preprocess:
                cmd += ['-af', settings.preprocess_filters_for(audio_path)]
        # Copy for raw MP3, FLAC for upload, otherwise uncompressed for faster processing
        cmd += ['-c:a', 'copy' if raw_copy else 'flac' if flac else 'pcm_s16le', output_path]

        # With filtering folded in, use the standalone preprocess budget (FFMPEG_LONG_TIMEOUT
        # floor). Scale by chunk length (#644): chunks grow with GPU memory, so a flat budget fails.
        long_budget = preprocess and not raw_copy
        timeout = (FFMPEG_LONG_TIMEOUT if long_budget else FFMPEG_CHUNK_TIMEOUT) + int(duration / 12)
        result = utils.subprocess_registry.tracked_run(cmd, capture_output=True, timeout=timeout)

        if result.returncode == 0 and os.path.exists(output_path):
            if raw_copy and os.path.getsize(output_path) > API_UPLOAD_LIMIT_BYTES:
                if len(_oversize_copy_logged) > 256:
                    _oversize_copy_logged.clear()
                if audio_path not in _oversize_copy_logged:
                    _oversize_copy_logged.add(audio_path)
                    logger.info("Raw MP3 chunk exceeds the API upload limit; re-encoding oversize chunks for this episode")
                return extract_audio_chunk(audio_path, start_time, end_time,
                                           preprocess=preprocess, flac=flac, raw_copy=False)
            logger.debug(f"Extracted chunk {start_time:.1f}s-{end_time:.1f}s to {output_path}")
            success = True
            return output_path

        logger.warning(
            f"Chunk extraction failed (returncode={result.returncode}): "
            f"{_ffmpeg_error_tail(result.stderr)}"
        )
        return None

    except subprocess.TimeoutExpired:
        logger.warning(
            f"Chunk extraction timed out after {timeout}s for "
            f"{start_time:.1f}s-{end_time:.1f}s ({duration / 60:.1f} min chunk)"
        )
        raise AudioExtractionTimeout(
            f'Audio chunk extraction timed out (ffmpeg exceeded {timeout}s '
            f'preparing a {duration / 60:.1f} min chunk)'
        ) from None
    except Exception as e:
        logger.warning(f"Chunk extraction error: {e}")
        return None
    finally:
        # Clean up temp file on failure (caller cleans up on success)
        if not success:
            common.unlink_quiet(output_path)


# The two chunks put the same segment boundary a little apart. A cut pairs a
# segment start of the previous chunk with one of the new chunk. When the new
# chunk's start comes first, the stretch between them is kept twice; when it
# comes later, that stretch is in neither chunk's kept segments, so it may only
# be timestamp jitter: a word between two boundaries the chunks place less than
# this far apart can still be lost.
_SEAM_DUPLICATE_SECONDS = 0.5
_SEAM_GAP_SECONDS = 0.15

# Keep the cut away from the edges of the span both chunks transcribed, where
# one chunk's audio starts or stops mid-sentence and its segment is truncated.
_SEAM_EDGE_SECONDS = 1.0

# A cut hands everything after it to the new chunk. When a gap of at least this
# length between new-chunk segments holds more than this much of the
# previous-chunk segments the cut drops (the new chunk's decoder skipped that
# speech), the cut is not used.
_SEAM_HOLE_SECONDS = 1.0


def merge_overlapping_segments(
    existing_segments: list[dict],
    new_segments: list[dict],
    chunk_start: float,
    overlap_duration: float
) -> list[dict]:
    """Merge new segments into existing, deduplicating the overlap_duration seconds transcribed in both chunks.

    The previous chunk ends at chunk_start + overlap_duration and the new one starts at
    chunk_start, so both transcribe that span, each with a truncated segment at its own edge.
    The cut is a segment boundary both chunks agree on, nearest the middle of the stretch
    where both have speech, provided the new chunk has speech wherever the existing
    segments it replaces do: existing segments starting before it and new segments starting
    at or after it are kept. Without such a boundary, every existing segment is kept plus
    the new ones ending after the last of them: a sentence kept twice is a lesser harm than
    one missing from both. new_segments timestamps are already adjusted to the full audio.
    """
    if not existing_segments:
        return new_segments

    if not new_segments:
        return existing_segments

    last_existing_end = max(seg['end'] for seg in existing_segments)
    shared_start = max(chunk_start, min(seg['start'] for seg in new_segments))
    shared_end = min(chunk_start + overlap_duration, last_existing_end)
    if shared_end <= shared_start:
        # The chunks have no speech in common (silence in the overlap, a failed
        # previous chunk): nothing can be a duplicate.
        return existing_segments + new_segments

    def starts(segments):
        return [s['start'] for s in segments
                if shared_start + _SEAM_EDGE_SECONDS <= s['start'] <= shared_end - _SEAM_EDGE_SECONDS]

    # Stretches of the shared span where the new segments a cut keeps leave no cover.
    # transcript_gaps only reports gaps between segments; the zero-length mark at
    # shared_end makes it also report a new chunk that stops before the span ends.
    new_in_span = sorted((s for s in new_segments if s['start'] < shared_end), key=lambda s: s['start'])
    end_mark = {'start': shared_end, 'end': shared_end}

    def new_chunk_has_the_text(existing_cut, new_cut):
        new_holes = transcript_gaps([s for s in new_in_span if s['start'] >= new_cut] + [end_mark],
                                    _SEAM_HOLE_SECONDS)
        dropped = [s for s in existing_segments if s['start'] >= existing_cut]
        return not any(
            sum(max(0.0, min(s['end'], hole_end) - max(s['start'], hole_start)) for s in dropped)
            > _SEAM_HOLE_SECONDS
            for hole_start, hole_end in new_holes)

    cuts = [(e, n) for e in starts(existing_segments) for n in starts(new_segments)
            if -_SEAM_DUPLICATE_SECONDS <= n - e <= _SEAM_GAP_SECONDS and new_chunk_has_the_text(e, n)]
    if not cuts:
        logger.debug("Merging chunk at %.1fs: no usable shared boundary, keeping the previous chunk whole",
                     chunk_start)
        return existing_segments + [s for s in new_segments if s['end'] > last_existing_end]

    middle = (shared_start + shared_end) / 2
    existing_cut, new_cut = min(cuts, key=lambda c: abs((c[0] + c[1]) / 2 - middle))
    logger.debug("Merging chunk at %.1fs: overlap cut at %.2fs/%.2fs",
                 chunk_start, existing_cut, new_cut)
    return ([s for s in existing_segments if s['start'] < existing_cut]
            + [s for s in new_segments if s['start'] >= new_cut])


def _chunk_bounds_ahead(start, chunk_duration, duration, overlap, count):
    """Next `count` (start, end_with_overlap) pairs of the chunked loop.

    Single owner of the boundary math: the loop and the prefetcher key on the same pairs.
    """
    bounds = []
    while start < duration and len(bounds) < count:
        end = min(start + chunk_duration, duration)
        end_with_overlap = min(end + overlap, duration) if end < duration else end
        bounds.append((start, end_with_overlap))
        start = end
    return bounds


def _unlink_future_chunk(future):
    """Done-callback for a discarded extraction: swallow its error, drop its file."""
    try:
        common.unlink_quiet(future.result())
    except Exception:
        pass


def _ffmpeg_error_tail(stderr, limit: int = 500) -> str:
    """The diagnosable part of ffmpeg stderr for logs.

    The head is all version banner and config (#556), so surface error-looking lines, else the tail.
    """
    if not stderr:
        return 'no error output'
    text = stderr.decode('utf-8', errors='replace')
    error_lines = [ln for ln in text.splitlines()
                   if re.search(r'error|invalid|fail|denied|no such',
                                ln, re.IGNORECASE)]
    picked = '\n'.join(error_lines[-5:]) if error_lines else text
    return picked[-limit:]


def usable_top_level_words(words) -> list[dict]:
    """Return well-formed top-level words (non-blank text, finite start <= end), sorted by time."""
    if not isinstance(words, list):
        return []
    clean = []
    for w in words:
        if (is_word_segment(w) and w['word'].strip()
                and math.isfinite(w['start']) and math.isfinite(w['end']) and w['end'] >= w['start']):
            clean.append({'word': w['word'], 'start': w['start'], 'end': w['end']})
    return sorted(clean, key=lambda w: (w['start'], w['end']))


def _attach_top_level_words(segments, words) -> None:
    """Fold an OpenAI verbose_json top-level `words` array into segments.

    Servers return words top-level, not nested; each goes to the segment nearest its midpoint.
    A zero-length word on a boundary shared by two segments is ambiguous: whisper stacks both
    the last words of the earlier segment and the first word of the next on the boundary.
    Words are taken in time order, and such a word stays in the earlier segment until that
    segment's words spell its text; after that it goes to the segment it starts in."""
    if not segments or not words:
        return
    if any(seg.get('words') for seg in segments):
        return
    # A server may return the array unsorted; the tie rule needs time order.
    for w in sorted(words, key=lambda x: (x.get('start') or 0, x.get('end') or 0)):
        start, end = w.get('start'), w.get('end')
        if start is None or end is None:
            continue
        mid = (start + end) / 2
        covering = [s for s in segments if s['start'] <= mid <= s['end']]
        target = covering[0] if covering else None
        if len(covering) > 1 and words_spell_text(target.get('words') or [], target.get('text') or ''):
            target = next(
                (s for s in covering if s['start'] <= start < s['end']), target)
        if target is None:
            target = min(segments, key=lambda s: min(
                abs(s['start'] - mid), abs(s['end'] - mid)))
        target.setdefault('words', []).append(
            {'word': w.get('word') if isinstance(w.get('word'), str) else '', 'start': start, 'end': end})


def _warn_if_word_timestamps_missing(segments, whisper_settings) -> None:
    """Warn once when a transcription that asked for word timestamps got none.
    A 4xx on the word granularity is already reported; a 200 that simply omits the
    words silently disabled boundary refinement."""
    if not segments or any(seg.get('words') for seg in segments):
        return
    logger.warning(
        "Whisper API returned no word timestamps (provider=%s model=%s); "
        "boundary refinement will be skipped for this transcription",
        safe_url_for_log(whisper_settings.get('api_base_url') or ''),
        whisper_settings.get('api_model'),
    )


def calculate_optimal_chunk_duration(
    model_name: str,
    device: str = "cuda",
) -> tuple[int, str]:
    """Chunk duration for the model and available memory, as (chunk_duration_seconds, reasoning_message).

    Local backend only; the API backend branches to _transcribe_chunked_parallel_api first.
    device is "cuda" or "cpu".
    """
    # Get model memory profile
    profile = WHISPER_MEMORY_PROFILES.get(model_name, WHISPER_DEFAULT_PROFILE)
    base_memory_gb, memory_per_minute_gb = profile

    # Get available memory
    available_gb, memory_type = get_available_memory_gb(device)

    if available_gb is None:
        logger.warning("Could not determine available memory, using default chunk size")
        return CHUNK_DEFAULT_DURATION_SECONDS, "memory detection failed, using default"

    # A resident model's weights are already out of the free figure.
    if local.WhisperModelSingleton.is_loaded():
        base_memory_gb = 0.0

    # Apply safety margin
    usable_gb = available_gb * MEMORY_SAFETY_MARGIN

    # Calculate how much memory is available for audio processing
    # (total usable minus base model memory)
    available_for_audio_gb = usable_gb - base_memory_gb

    if available_for_audio_gb <= 0:
        # Not enough memory even for base model - use minimum chunk size
        logger.warning(
            f"Available memory ({available_gb:.1f}GB) barely covers model base "
            f"({base_memory_gb:.1f}GB), using minimum chunk size"
        )
        return CHUNK_MIN_DURATION_SECONDS, f"low memory ({available_gb:.1f}GB {memory_type})"

    # Calculate max duration that fits in available memory
    # available_for_audio = duration_minutes * memory_per_minute
    # duration_minutes = available_for_audio / memory_per_minute
    max_duration_minutes = available_for_audio_gb / memory_per_minute_gb
    max_duration_seconds = int(max_duration_minutes * 60)

    # Clamp to configured min/max
    chunk_duration = max(
        CHUNK_MIN_DURATION_SECONDS,
        min(max_duration_seconds, CHUNK_MAX_DURATION_SECONDS)
    )

    reason = (
        f"{available_gb:.1f}GB {memory_type} available, "
        f"model '{model_name}' ({base_memory_gb:.1f}GB base + {memory_per_minute_gb*1000:.0f}MB/min)"
    )

    logger.info(
        f"Calculated chunk duration: {chunk_duration/60:.0f} min "
        f"(max safe: {max_duration_minutes:.0f} min) - {reason}"
    )

    return chunk_duration, reason


# Within this many seconds a gap matches a recorded hole.
_HOLE_MATCH_S = 0.05


def _hole_recorded(hole, records) -> bool:
    """Whether a hole matches a recorded {start, end} within _HOLE_MATCH_S."""
    return any(abs(hole[0] - (rec.get('start') or 0.0)) <= _HOLE_MATCH_S
               and abs(hole[1] - (rec.get('end') or 0.0)) <= _HOLE_MATCH_S
               for rec in records if isinstance(rec, dict))


def _full_span_clips(duration: float | None) -> list[dict] | None:
    """Cover the whole file with 30s clips for a VAD-off transcription.

    BatchedInferencePipeline chunks from VAD timestamps and raises without clip_timestamps
    when VAD is off. None when the duration is unknown or too short.
    """
    if not duration or duration <= 0:
        return None
    clips = [
        {'start': i * WHISPER_CHUNK_SECONDS,
         'end': min((i + 1) * WHISPER_CHUNK_SECONDS, duration)}
        for i in range(math.ceil(duration / WHISPER_CHUNK_SECONDS))
    ]
    # A trailing clip under MIN_CLIP_SECONDS is dropped: too short for a word,
    # and a boundary-straddling sliver reaches the pipeline as an empty
    # feature array and raises.
    return [c for c in clips
            if c['end'] - c['start'] >= MIN_CLIP_SECONDS] or None
