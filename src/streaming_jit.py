"""On-demand streaming JIT: a play of an unprocessed episode is served from a preview cut chunk by chunk.

The preview is never published; when the stream ends the episode goes to the normal queue, which publishes the real audio.
"""
import concurrent.futures
import errno
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

import episode_gate
import run_context
from cancel import STOP_EXCEPTIONS, ProcessingCancelled, _check_cancel
from transcriber import common, open_audio_stream
from transcriber.settings import _max_download_mb
from config import (ALLOWED_AUDIO_BITRATES, DEFAULT_AUDIO_BITRATE, FFPROBE_TIMEOUT, LANE_STREAM,
                    PROCESSING_MODE_PASSTHROUGH,
                    episode_matches_feed_filters,
                    STREAM_BITRATES, STREAM_CHUNK_SECONDS_DEFAULT,
                    resolve_env_backed_default, resolve_processing_mode,
                    resolve_stream_holds_per_worker, resolve_stream_slots)
from database.podcasts import has_upstream_audio, is_youtube_feed
from processing_queue import ProcessingQueue, is_processing_paused
from utils.safe_http import stream_to_file_capped
from utils.subprocess_registry import tracked_popen, tracked_run
from database.queue import compute_queue_priority
from database.stream_listeners import LISTENER_LIVE_SECONDS
from database.stream_runs import FINISHED_STATES, PARKED_STATES, RESUMABLE_STATES, UNFINISHED_STATES
from utils.time import parse_iso_utc, utc_now_iso
from utils.constants import REPROCESS_SOURCE_JIT, EpisodeStatus
from utils.episode_paths import published_episode_version

logger = logging.getLogger('podcast.streaming')

LOOKAHEAD_SECONDS = 60
# The run processes at most this much audio ahead of the furthest listener.
LISTENER_AHEAD_SECONDS = 600
# No listener for this long: the run stops and the episode goes to the queue.
LISTENER_ABANDON_SECONDS = 120
# A connected client that reads nothing for this long has its response closed.
LISTENER_STALL_SECONDS = 900
# A response refreshes its listener row this often (LISTENER_LIVE_SECONDS holds three beats); the run reads the aggregate every LISTENER_POLL_SECONDS.
LISTENER_HEARTBEAT_SECONDS = 10.0
LISTENER_POLL_SECONDS = 1.0
# A download that adds no bytes for this long ends the stream as an error.
SOURCE_WAIT_SECONDS = 300
# Before the first chunk exists the limit is this short, so a held request answers with a 503 instead of hanging.
SOURCE_START_SECONDS = 30
# A held response re-checks that the episode can still stream this often.
STREAMABLE_CHECK_SECONDS = 2.0
# The Queue page lists at most this many streams, newest first.
STREAM_LIST_LIMIT = 100
# A connection asks for a resume at most this often.
RESUME_ASK_SECONDS = 5.0
# A reader on a waiting stream asks once it is this close to the end of the audio that exists.
RESUME_LEAD_SECONDS = 300
STREAM_SAMPLE_RATE = 24000
# Sample rates libmp3lame accepts; other sources encode at 44.1 kHz.
MP3_SAMPLE_RATES = (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000)
MIN_CUT_SECONDS = 2.0
MIN_KEEP_SECONDS = 1.0
DECLARED_MARGIN_BYTES = 256 * 1024
DECLARED_DURATION_HEADROOM = 1.05
DECLARED_SIZE_HARD_CAP_BYTES = 2 * 1024 * 1024 * 1024
DECLARED_SIZE_MIN_CAP_BYTES = 64 * 1024 * 1024
ZERO_BLOCK = bytes(1024 * 1024)
MIN_TAG_BYTES = 32
TAG_RESERVE_BYTES = 1024
APE_SIGNATURE = b'APETAGEX'
APE_VERSION = 2000
APE_ITEM_KEY = b'Comment\0'
APE_ITEM_VALUE = b'MinusPod JIT padding'
APE_TAG_MIN_BYTES = (2 * MIN_TAG_BYTES + 8
                     + len(APE_ITEM_KEY) + len(APE_ITEM_VALUE) + 1)
_ENCODE_BITRATES = (
    (320000, '320k'), (256000, '256k'), (224000, '224k'), (192000, '192k'),
    (160000, '160k'), (128000, '128k'), (112000, '112k'), (96000, '96k'),
    (80000, '80k'), (64000, '64k'), (56000, '56k'), (48000, '48k'),
    (40000, '40k'), (32000, '32k'), (24000, '24k'), (16000, '16k'),
    (8000, '8k'),
)


class RangeNotSatisfiable(ValueError):
    pass

_OPEN_RANGE = re.compile(r'bytes=(\d+)-(\d*)$')


def streaming_enabled(db, podcast=None) -> bool:
    """Whether streaming is on: the feed's override when ``podcast`` has one, else the global switch (default off)."""
    return db.resolve_feed_bool((podcast or {}).get('slug'), 'stream_jit_override',
                                'stream_jit_enabled', podcast or {})


def stream_followup_enabled(db, podcast=None) -> bool:
    """Whether a finished stream is followed by the full normal run: the feed's override, else the global switch (default on)."""
    return db.resolve_feed_bool((podcast or {}).get('slug'), 'stream_followup_override',
                                'stream_followup_enabled', podcast or {}, default=True)


def stream_eligible(db, podcast, episode, *, relay) -> bool:
    """Whether this episode may be streamed, the one check every serving path uses (feed-filtered upstream episodes are not)."""
    return (not relay
            and resolve_stream_slots(db) > 0
            and streaming_enabled(db, podcast)
            and not is_youtube_feed(podcast)
            and resolve_processing_mode(podcast, episode) != PROCESSING_MODE_PASSTHROUGH
            and not (episode is not None and has_upstream_audio(podcast)
                     and episode_matches_feed_filters(episode, podcast)))


def _published_exists(storage, slug, episode_id, episode):
    version = published_episode_version(episode)
    return (version is not None
            and storage.get_episode_path(slug, episode_id, version=version).exists())


def episode_may_stream(db, storage, slug, episode_id, episode=None):
    """False once the episode is gone or has moved on: published, awaiting approval or permanently failed."""
    episode = episode or db.get_episode_stream_state(slug, episode_id)
    if not episode:
        return False
    published = (episode.get('status') == EpisodeStatus.PROCESSED
                 and _published_exists(storage, slug, episode_id, episode))
    return episode_gate.start_refusal(episode, published_exists=published) is None


def _preview_file_exists(storage, slug, episode_id):
    try:
        out_path, _ = stream_paths(storage, slug, episode_id)
        return out_path.stat().st_size > 0
    except Exception:
        return False


def _preview_servable(episode, run, preview_exists):
    """An unpublished episode's non-empty preview that did not end in error or cancellation (a paused one is served and resumes)."""
    return (preview_exists and run is not None and not (episode or {}).get('processed_file')
            and run['state'] not in UNFINISHED_STATES)


def servable_stream_run(storage, db, slug, episode_id, episode):
    """The stream row when the episode has a servable preview, else None."""
    run = db.get_stream_run(slug, episode_id)
    return run if _preview_servable(episode, run, _preview_file_exists(storage, slug, episode_id)) else None


def keeps_preview(storage, db, slug, episode_id):
    """Whether an unpublished episode whose run ended without publishing goes back to 'streamed'."""
    episode = db.get_episode_stream_state(slug, episode_id)
    return servable_stream_run(storage, db, slug, episode_id, episode) is not None


# What the serve decision tells the route to do with a request.
SERVE_HOLD = 'hold'      # serve the preview, or join the stream in flight, holding the connection
SERVE_START = 'start'    # a stream may be requested once the route's later gates pass
SERVE_NONE = 'none'      # not a stream request


def _always() -> bool:
    return True


@dataclass(frozen=True)
class ServeFacts:
    eligible: bool
    running: bool = False
    queued: bool = False
    preview_exists: bool = False
    may_start: Callable[[], bool] = _always  # called only when the decision depends on it


def decide_serve(db, storage, slug, episode_id, podcast, episode, *, relay, head, may_start) -> str:
    """The one streaming decision of a request, gathering only the facts it needs; a HEAD never holds a response."""
    if not stream_eligible(db, podcast, episode, relay=relay):
        return SERVE_NONE
    # With the hold cap full only a streamed preview still holds: admit_hold answers it 503, and no run starts.
    capped = not (head or holds_available(db))
    status = (episode or {}).get('status')
    if capped and status != EpisodeStatus.STREAMED:
        return SERVE_NONE
    running = stream_running(slug, episode_id)
    queued = not running and db.has_open_queue_row(slug, episode_id, lane=LANE_STREAM)
    wants_preview = status == EpisodeStatus.STREAMED or (status == EpisodeStatus.PROCESSING and not (running or queued))
    facts = ServeFacts(True, running=running, queued=queued, may_start=may_start,
                       preview_exists=wants_preview and _preview_file_exists(storage, slug, episode_id))
    decision = serve_decision(episode, db.get_stream_run(slug, episode_id), facts)
    return SERVE_NONE if capped and decision != SERVE_HOLD else decision


def serve_decision(episode, run, facts: ServeFacts) -> str:
    """What a request does with streaming, from the episode row, its stream row and the request facts.

    A streamed episode's preview is served until its normal run publishes; a processing one is held while its stream
    is in flight or its preview is servable and not retired. Elsewhere a stream starts unless one is in flight to
    join; a request that may not start processing joins only a stream that is running or finished.
    """
    if not facts.eligible:
        return SERVE_NONE
    status = (episode or {}).get('status')
    state = (run or {}).get('state')
    in_flight = facts.running or facts.queued or (state == 'waiting' and not run['retired'])
    previewable = _preview_servable(episode, run, facts.preview_exists)
    if status == EpisodeStatus.STREAMED:
        return SERVE_HOLD if previewable else SERVE_START
    if status == EpisodeStatus.PROCESSING:
        return SERVE_HOLD if in_flight or (previewable and not run['retired']) else SERVE_NONE
    if status == EpisodeStatus.PERMANENTLY_FAILED:
        return SERVE_NONE
    # A failed episode answers to its retry ladder before any stream starts or is joined.
    if in_flight and status != EpisodeStatus.FAILED:
        return SERVE_HOLD if facts.may_start() else SERVE_NONE
    return SERVE_START


def preview_summary(storage, db, slug, episode_id, episode):
    """The episode detail's streamPreview: None unless a stream row exists and the episode is unpublished."""
    if (episode or {}).get('status') in (EpisodeStatus.PROCESSED, EpisodeStatus.COMPLETED):
        return None
    run = db.get_stream_run(slug, episode_id)
    if run is None:
        return None
    layout = _read_manifest(stream_paths(storage, slug, episode_id)[1])
    markers = layout.get('ad_markers')
    if markers is None:
        markers = _merge_ads([m for chunk in layout.get('chunks') or []
                              for m in _chunk_markers(chunk)])
    return {
        'state': run['state'],
        'adMarkers': [{k: m[k] for k in ('start', 'end', 'confidence', 'reason') if k in m}
                      for m in markers],
        'adsRemoved': run['ads_removed'],
        'adsSeconds': run['ads_seconds'],
        'endedAt': run['ended_at'],
    }


def progress_summary(db, slug, episode_id):
    """The episode progress route's stream object: None without a stream row or once it is retired."""
    run = db.get_stream_run(slug, episode_id)
    if run is None or run['retired']:
        return None
    return {
        'state': run['state'],
        'readySeconds': run['output_seconds'],
        'adsRemoved': run['ads_removed'],
        'lane': LANE_STREAM,
    }


def retire_stream(db, slug, episode_id, *, published):
    """A normal run ended: a waiting or paused stream can no longer be resumed, and a new one may start."""
    try:
        db.retire_stream_run(slug, episode_id, published=published)
    except Exception as e:
        logger.warning(f"[{slug}:{episode_id}] Could not retire the stream: {e}")


def stream_admission_block(db) -> str | None:
    """Why a new stream cannot start now ('paused' or 'no_slot'); None when a stream slot is free."""
    if is_processing_paused(db):
        return 'paused'
    if ProcessingQueue().slot_count(LANE_STREAM) >= resolve_stream_slots(db):
        return 'no_slot'
    return None


def _tunable(db, key):
    """DB value for an env-backed key, falling back to env/default."""
    value = db.get_setting(key)
    if value is not None and str(value).strip() != '':
        return value
    return resolve_env_backed_default(key)


def resolved_stream_bitrate(db):
    """Numeric stream bitrate: 'auto' follows the normal audio_bitrate setting."""
    value = str(_tunable(db, 'stream_bitrate') or '').strip()
    if value in STREAM_BITRATES and value != 'auto':
        return value
    configured = db.get_setting('audio_bitrate')
    return configured if configured in ALLOWED_AUDIO_BITRATES else DEFAULT_AUDIO_BITRATE


def stream_paths(storage, slug, episode_id):
    """(output mp3, layout json) paths for an episode's streamed cut."""
    out_path = storage._validated_episode_leaf(
        slug, episode_id, f'{episode_id}-stream.mp3')
    manifest_path = storage._validated_episode_leaf(
        slug, episode_id, f'{episode_id}-stream.json')
    return out_path, manifest_path


# Downloads still running, by episode, so a resumed run follows them instead of starting another.
_DOWNLOADS: dict = {}
_DOWNLOADS_LOCK = threading.Lock()


class StreamTruncated(ConnectionResetError):
    """A bounded hold ended before its last promised byte: the server must drop the connection, not keep it alive.

    A reset OSError is what gunicorn closes quietly (debug log) after headers went out, without a terminating chunk.
    """

    def __init__(self, message=''):
        super().__init__(errno.ECONNRESET, message)


class _DownloadAbandoned(Exception):
    """The run gave up on a download thread; the thread unwinds without touching files."""


class RunAbandoned(Exception):
    """No one listened for LISTENER_ABANDON_SECONDS; the run stopped itself."""


class RunHandoff(Exception):
    """The rest of the audio cannot fit the declared size; the run stops cleanly and the normal run takes over."""


class RunWaiting(Exception):
    """The run is LISTENER_AHEAD_SECONDS ahead of every listener; it stops and frees its slot."""


def _merge_spans(spans):
    """Merge overlapping or adjacent absolute [start, end) spans."""
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1] + 0.5:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [(start, end) for start, end in merged]


def _merge_ads(ads):
    """One marker per merged span: lookahead windows re-detect an ad, so keep the more confident marker over the union span."""
    kept = []
    for ad in sorted(ads, key=lambda a: float(a.get('start', 0.0))):
        if kept:
            last = kept[-1]
            last_end = float(last.get('end', 0.0))
            if float(ad.get('start', 0.0)) <= last_end + 0.5:
                if float(ad.get('confidence', 0.0)) > float(last.get('confidence', 0.0)):
                    last['confidence'] = ad.get('confidence')
                    if 'reason' in ad:
                        last['reason'] = ad['reason']
                last['end'] = max(last_end, float(ad.get('end', 0.0)))
                continue
        kept.append(dict(ad))
    return kept


def _bitrate_bps(bitrate):
    try:
        value = str(bitrate or DEFAULT_AUDIO_BITRATE).strip().lower()
        if value.endswith('k'):
            value = value[:-1]
        return max(8000, int(float(value) * 1000))
    except (TypeError, ValueError):
        return 64000


def _fit_bitrate(configured, max_bps):
    configured_bps = _bitrate_bps(configured)
    if configured_bps <= max_bps:
        return configured
    for bps, label in _ENCODE_BITRATES:
        if bps <= configured_bps and bps <= max_bps:
            return label
    return '8k'


def _file_size(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _min_bitrate_bps(sample_rate):
    """The lowest MP3 rate libmp3lame accepts: MPEG-1 sample rates start at 32 kbit/s."""
    return 32000 if sample_rate >= 32000 else 8000


def fit_remaining_bitrate(declared_size, emitted_bytes, remaining_seconds, bitrate, sample_rate):
    """The bitrate (never above ``bitrate``) at which the rest of the audio fits ``declared_size``; None when even the lowest rate overflows."""
    if remaining_seconds <= 0:
        return bitrate
    max_bps = (declared_size - emitted_bytes - TAG_RESERVE_BYTES) * 8 / remaining_seconds * 0.98
    if _bitrate_bps(bitrate) <= max_bps:
        return bitrate
    if max_bps < _min_bitrate_bps(sample_rate):
        return None
    return _fit_bitrate(bitrate, max_bps)


def canonical_etag(slug, episode_id, declared_size):
    raw = f'{slug}\0{episode_id}\0{declared_size}'.encode('utf-8')
    return '"' + hashlib.sha256(raw).hexdigest()[:32] + '"'


def stream_ends_early(db, slug, episode_id, run):
    """Whether the stream will not grow again: finished, retired, or paused with no resume possible (no_resume, or the normal run owns the episode)."""
    if run.get('state') in FINISHED_STATES or run.get('retired'):
        return True
    return run.get('state') == 'paused' and bool(
        run.get('no_resume') or ProcessingQueue().is_processing(slug, episode_id))


def canonical_identity(storage, db, slug, episode_id, duration_hint=None, source_length=None,
                       persist=True):
    """The preview's declared size and the ETag derived from it; a new size is stored on the stream row."""
    out_path, _ = stream_paths(storage, slug, episode_id)
    run = db.get_stream_run(slug, episode_id) or {}
    if stream_ends_early(db, slug, episode_id, run):
        # A preview that will not grow again is its file's actual size, so a body never falls short of its header.
        actual = _file_size(out_path)
        if actual:
            return {'declared_size': actual, 'etag': canonical_etag(slug, episode_id, actual)}
    cap = declared_size_cap_bytes()
    declared_size = run.get('declared_size')
    if not (isinstance(declared_size, int) and declared_size > 0):
        declared_size = declared_size_from_hints(
            duration_hint if duration_hint is not None else run.get('duration_seconds'),
            source_length if source_length is not None else run.get('source_length'),
            resolved_stream_bitrate(db), max_bytes=cap)
    elif declared_size > cap:
        declared_size = cap
    if declared_size and declared_size != run.get('declared_size') and persist and run:
        # The stored size wins a race between workers, so every response shares one size.
        declared_size = db.set_stream_declared_size(slug, episode_id, declared_size, cap)
    valid = isinstance(declared_size, int)
    return {'declared_size': declared_size if valid else None,
            'etag': canonical_etag(slug, episode_id, declared_size) if valid else None}


def parse_range_header(range_header, total):
    if not range_header or not isinstance(total, int) or total <= 0:
        return None
    header = range_header.strip()
    if not header.lower().startswith('bytes='):
        return None
    spec = header[6:].strip()
    if not spec or ',' in spec:
        return None
    try:
        if spec.startswith('-'):
            length = int(spec[1:])
            if length <= 0:
                return None
            start = max(0, total - length)
            return start, total - 1
        start_text, end_text = spec.split('-', 1)
        start = int(start_text)
        if start < 0 or start >= total:
            raise RangeNotSatisfiable()
        end = int(end_text) if end_text else total - 1
        if end < start:
            raise RangeNotSatisfiable()
        return start, min(end, total - 1)
    except ValueError as exc:
        if isinstance(exc, RangeNotSatisfiable):
            raise
        raise RangeNotSatisfiable() from exc


def parse_open_range(range_header, partial_from_zero=True):
    """(start, end, status, headers) for a response of unknown total length; end < start is not satisfiable."""
    match = _OPEN_RANGE.match((range_header or '').strip())
    if not match:
        return 0, None, 200, {}
    start = int(match.group(1))
    end = int(match.group(2)) if match.group(2) else None
    if end is not None and end < start:
        raise RangeNotSatisfiable()
    if end is None and start == 0 and not partial_from_zero:
        return start, end, 200, {}
    headers = {'Content-Range': f'bytes {start}-{end if end is not None else "*"}/*'}
    if end is not None:
        headers['Content-Length'] = str(end - start + 1)
    return start, end, 206, headers


def _read_manifest(manifest_path):
    """The per-chunk layout and provisional markers file; {} when missing or unreadable."""
    try:
        with open(manifest_path) as f:
            return json.load(f)
    except (OSError, ValueError, TypeError):
        return {}


def _write_manifest(manifest_path, payload):
    tmp = os.fspath(manifest_path) + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(payload, f)
    os.replace(tmp, manifest_path)


def _ape_block(tag_size, item_count, flags):
    return (APE_SIGNATURE + APE_VERSION.to_bytes(4, 'little')
            + int(tag_size).to_bytes(4, 'little')
            + int(item_count).to_bytes(4, 'little')
            + int(flags).to_bytes(4, 'little') + bytes(8))


def _write_zeros(f, count):
    while count > 0:
        chunk = min(count, len(ZERO_BLOCK))
        f.write(ZERO_BLOCK[:chunk])
        count -= chunk


def _ape_tag_parts(remaining):
    item = ((len(APE_ITEM_VALUE)).to_bytes(4, 'little') + (0).to_bytes(4, 'little')
            + APE_ITEM_KEY + APE_ITEM_VALUE + b'\0')
    body_size = remaining - MIN_TAG_BYTES
    header = _ape_block(body_size, 1, 0xA0000000)
    footer = _ape_block(body_size, 1, 0x80000000)
    padding = body_size - MIN_TAG_BYTES - len(item)
    return header, item, padding, footer


def pad_stream_file(path, declared_size):
    size = os.path.getsize(path)
    if declared_size is None:
        return size
    if size > declared_size:
        raise ValueError(f'stream is {size} bytes, declared {declared_size}')
    if size == declared_size:
        return size
    remaining = declared_size - size
    with open(path, 'ab') as f:
        if remaining >= APE_TAG_MIN_BYTES:
            header, item, padding, footer = _ape_tag_parts(remaining)
            f.write(header)
            f.write(item)
            _write_zeros(f, padding)
            f.write(footer)
        else:
            _write_zeros(f, remaining)
    return os.path.getsize(path)


def _ffmpeg(*args):
    tracked_run(['ffmpeg', '-y', '-v', 'error', *args], check=True)


def _ffprobe_duration(path):
    # Not utils.audio's cached probe: the file grows while it downloads.
    try:
        out = tracked_run(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
             '-of', 'csv=p=0', path], capture_output=True, text=True, timeout=FFPROBE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return None
    try:
        return float(out.stdout.strip())
    except (ValueError, TypeError):
        return None


def declared_size_cap_bytes():
    try:
        configured = int(_max_download_mb()) * 1024 * 1024 * 2
    except Exception:
        configured = 1024 * 1024 * 1024
    return min(DECLARED_SIZE_HARD_CAP_BYTES,
               max(DECLARED_SIZE_MIN_CAP_BYTES, configured))


def declared_size_from_hints(duration, source_length, bitrate, max_bytes=None):
    expected = 0
    try:
        seconds = float(duration or 0)
    except (TypeError, ValueError):
        seconds = 0.0
    if not math.isfinite(seconds) or seconds <= 0:
        seconds = 0.0
    if seconds:
        try:
            raw_expected = (seconds * _bitrate_bps(bitrate) / 8.0
                            * DECLARED_DURATION_HEADROOM)
            expected = (int(math.ceil(raw_expected))
                        if math.isfinite(raw_expected) else 0)
        except (OverflowError, ValueError):
            expected = 0
    try:
        source = int(source_length or 0)
    except (TypeError, ValueError):
        source = 0
    if source > 0 and expected > 0:
        base = max(source, expected)
    elif source > 0:
        base = int(math.ceil(source * 1.5))
    else:
        base = expected
    if base <= 0:
        return None
    total = base + DECLARED_MARGIN_BYTES
    cap = (max_bytes if isinstance(max_bytes, int) and max_bytes > 0
           else DECLARED_SIZE_HARD_CAP_BYTES)
    return min(total, cap)


def _part_path(original_path):
    return original_path.with_suffix('.part.mp3')


def _source_audio(original_path):
    """The completed original if it exists now, else the partial download."""
    return original_path if original_path.exists() else _part_path(original_path)


def _probe_audio_layout(path):
    """(channels, sample_rate) the stream encodes with, from the source's first audio stream."""
    out = tracked_run(
        ['ffprobe', '-v', 'error', '-select_streams', 'a:0',
         '-show_entries', 'stream=channels,sample_rate', '-of', 'json',
         os.fspath(path)], capture_output=True, text=True)
    try:
        info = json.loads(out.stdout)['streams'][0]
        channels = min(2, int(info['channels']))
        rate = int(info['sample_rate'])
    except (ValueError, TypeError, KeyError, IndexError):
        return None
    if channels < 1:
        return None
    return channels, (rate if rate in MP3_SAMPLE_RATES else 44100)


def _encode_piece(original_path, start, end, dest, bitrate, channels, sample_rate):
    """Encode one kept range; every piece of a run shares bitrate, channels and rate."""
    _ffmpeg('-ss', str(start), '-to', str(end), '-i', original_path,
            '-vn', '-map_metadata', '-1', '-ac', str(channels), '-ar', str(sample_rate),
            '-b:a', bitrate, '-write_xing', '0', '-write_id3v1', '0',
            '-id3v2_version', '0', dest)


def _chunk_markers(chunk):
    """A layout chunk's markers; a chunk without them holds bare cut pairs."""
    markers = chunk.get('markers')
    if markers is None:
        markers = [{'start': a, 'end': b} for a, b in chunk.get('cuts', [])]
    return [dict(m) for m in markers]


def _marker_fields(ad):
    """The detector fields kept per marker: span, confidence and reason."""
    marker = {'start': float(ad.get('start', 0.0)), 'end': float(ad.get('end', 0.0))}
    try:
        marker['confidence'] = float(ad['confidence'])
    except (KeyError, TypeError, ValueError):
        pass
    if ad.get('reason'):
        marker['reason'] = str(ad['reason'])
    return marker


def plan_keeps(cuts, chunk_len, min_cut=MIN_CUT_SECONDS, min_keep=MIN_KEEP_SECONDS):
    """Keep ranges for one chunk from chunk-local cuts (clamped, merged, short cuts and short keeps dropped); empty means the whole chunk is an ad."""
    clamped = sorted((max(0.0, a), min(chunk_len, b))
                     for a, b in cuts if (b - a) >= min_cut)
    merged = []
    for a, b in clamped:
        if merged and a <= merged[-1][1] + 0.5:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    keeps, cur = [], 0.0
    for a, b in merged:
        if a - cur >= min_keep:
            keeps.append((cur, a))
        cur = max(cur, b)
    if chunk_len - cur >= min_keep:
        keeps.append((cur, chunk_len))
    return keeps


def _download_progressive(slug, episode_id, episode_url, part_path, final_path, db,
                          done, error_holder, abandoned=None):
    """Stream the enclosure to ``part_path``, renaming to ``final_path`` only on success; a failure removes the partial file.

    Once ``abandoned`` is set the run has given up on this thread: it writes, renames and records nothing more.
    """
    abandoned = abandoned if abandoned is not None else threading.Event()

    def check_abandoned(_total=None):
        if abandoned.is_set():
            raise _DownloadAbandoned()

    response = None
    opened = None
    try:
        response = open_audio_stream(episode_url)
        check_abandoned()
        # The host's byte size feeds the declared stream size long before the download ends.
        declared = response.headers.get('Content-Length', '')
        if declared.isdigit() and int(declared) > 0:
            db.update_stream_run(slug, episode_id, source_length=int(declared))
        started = time.monotonic()
        with _DOWNLOADS_LOCK:
            check_abandoned()
            f = open(part_path, 'wb')
        opened = os.fstat(f.fileno())
        with f:
            total = stream_to_file_capped(
                response, f, _max_download_mb() * 1024 * 1024, chunk_size=65536, on_chunk=check_abandoned)
        with _DOWNLOADS_LOCK:
            check_abandoned()
            os.replace(part_path, final_path)
        logger.info(f"[{slug}:{episode_id}] Progressive download complete: "
                    f"{total / (1024 * 1024):.1f}MB in {time.monotonic() - started:.0f}s")
    except _DownloadAbandoned:
        logger.info(f"[{slug}:{episode_id}] Progressive download abandoned")
        _unlink_if_mine(part_path, opened)
    except Exception as e:
        logger.warning(f"[{slug}:{episode_id}] Progressive download failed: {e}")
        if not abandoned.is_set():
            common.unlink_quiet(os.fspath(part_path))
        error_holder.append(e)
    finally:
        if response is not None and hasattr(response, 'close'):
            try:
                response.close()
            except Exception:
                pass
        done.set()


def _unlink_if_mine(path, opened):
    """Remove ``path`` only when it is still the file this thread opened, never a newer download's."""
    try:
        if opened is not None and os.path.samestat(opened, os.stat(path)):
            os.unlink(path)
    except OSError:
        pass


def _abandon_download(slug, episode_id, original_path):
    """Give up on the live download: its thread ends on its own timeout and writes nothing more; its partial file goes."""
    with _DOWNLOADS_LOCK:
        live = _DOWNLOADS.pop((slug, episode_id), None)
        if live is not None:
            live[2].set()
            common.unlink_quiet(os.fspath(_part_path(original_path)))


class _ParallelTranscriber:
    """Slices spans of the source audio and transcribes them concurrently."""

    def __init__(self, transcriber, slug, episode_id, original_path, workers=2):
        self._transcriber = transcriber
        self._slug = slug
        self._episode_id = episode_id
        self._original_path = original_path
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers)

    def _slice(self, pos, span_end):
        chunk_path = self._original_path.parent / f'{self._episode_id}-stream-chunk-{int(pos)}.mp3'
        _ffmpeg('-ss', str(pos), '-t', str(span_end - pos),
                '-i', _source_audio(self._original_path),
                '-vn', '-ac', '1', '-ar', str(STREAM_SAMPLE_RATE),
                '-b:a', '96k', str(chunk_path))
        return chunk_path

    def _run(self, pos, span_end):
        chunk_path = self._slice(pos, span_end)
        try:
            segments = self._transcriber.transcribe(str(chunk_path)) or []
        finally:
            try:
                os.remove(str(chunk_path))
            except OSError:
                pass
        for seg in segments:
            seg['start'] = seg.get('start', 0.0) + pos
            seg['end'] = seg.get('end', 0.0) + pos
        return pos, segments

    def submit_transcription(self, pos, span_end):
        """Queue one span: slice + transcribe, inside the submitting run's context."""
        return self._pool.submit(run_context.run_in_worker_thread(self._run), pos, span_end)

    def close(self):
        self._pool.shutdown(wait=False, cancel_futures=True)


STREAM_ARTIFACT_GRACE_HOURS = 48
# A file with no row may belong to a start that has not inserted its row yet.
ORPHAN_FILE_GRACE_SECONDS = 600


def _drop_stream_files(storage, slug, episode_id):
    """Remove the preview, layout file and sidecars of a stream that will never be served; returns bytes freed."""
    try:
        return storage.delete_stream_files(slug, episode_id)
    except Exception as e:
        logger.warning(f"[{slug}:{episode_id}] Could not remove the stream files: {e}")
        return 0


def _sweep_failed_stream_files(storage, db, now):
    """Remove the files of error and cancelled streams, and of files no row names (old enough not to be a start in progress)."""
    removed = 0
    freed_bytes = 0
    keys = [(r['slug'], r['episode_id']) for r in db.list_unfinished_stream_runs()]
    known = db.list_stream_run_keys()
    keys += [key for key, mtime in storage.list_stream_file_episodes().items()
             if key not in known and now - mtime > ORPHAN_FILE_GRACE_SECONDS]
    for slug, episode_id in keys:
        if stream_in_flight(db, slug, episode_id):
            continue
        freed = _drop_stream_files(storage, slug, episode_id)
        if freed:
            freed_bytes += freed
            removed += 1
    return removed, freed_bytes


def sweep_published_stream_files(storage, db, grace_hours=STREAM_ARTIFACT_GRACE_HOURS,
                                 now=None):
    """Delete the preview, layout file and sidecars of processed episodes past the grace period with no live listener, and the files of failed, cancelled and unowned streams.

    Files go first and the row after: a crash between leaves a row the next sweep removes, never files no row names.
    """
    now = now if now is not None else time.time()
    cutoff = now - grace_hours * 3600
    removed, freed_bytes = _sweep_failed_stream_files(storage, db, now)
    for run in db.list_published_stream_runs():
        slug, episode_id = run['slug'], run['episode_id']
        if (parse_iso_utc(run['processed_at']).timestamp() > cutoff
                or db.stream_listener_summary(slug, episode_id, now=now)['count'] > 0):
            continue
        try:
            freed = storage.delete_stream_files(slug, episode_id)
            db.delete_stream_runs(slug, [episode_id])
        except Exception:
            continue
        freed_bytes += freed
        removed += 1
    return removed, freed_bytes


def _partial_audio_ready(path, needed, not_ready=None):
    """Whether the partial download holds ``needed`` seconds; ``not_ready`` memoizes the size at a negative probe."""
    key = (os.fspath(path), needed)
    try:
        size = os.path.getsize(path)
    except OSError:
        size = None
    if not_ready is not None and size is not None and not_ready.get(key) == size:
        return False
    ready = _probe_packets_reach(path, needed)
    if not_ready is not None and size is not None and not ready:
        not_ready[key] = size
    return ready


def _probe_packets_reach(path, needed):
    """Whether ffprobe finds an audio packet at or past ``needed`` seconds; killed after FFPROBE_TIMEOUT."""
    try:
        with tracked_popen(
                ['ffprobe', '-v', 'error', '-select_streams', 'a:0',
                 '-show_entries', 'packet=pts_time', '-of', 'csv=p=0', os.fspath(path)],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) as proc:
            timer = threading.Timer(FFPROBE_TIMEOUT, proc.kill)
            timer.start()
            try:
                for line in proc.stdout:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        if float(line) >= needed:
                            return True
                    except ValueError:
                        continue
                return False
            finally:
                timer.cancel()
                try:
                    proc.kill()
                except OSError:
                    pass
                proc.wait()
    except OSError:
        return False


def _detect_chunk(slug, episode_id, detector, podcast_name, episode_title,
                  episode_description, pos, chunk_end, tfut):
    """Detect ads in one chunk's transcript; a status 'failed' result raises, since streaming it would leave its ads in."""
    _, segments = tfut.result()
    if not segments:
        # Silence or music: nothing to judge, and detect_ads would only report 'no_segments'.
        return {'ads': [], 'finished_at': time.monotonic()}
    result = detector.detect_ads(
        segments, podcast_name=podcast_name, episode_title=episode_title,
        slug=slug, episode_id=episode_id,
        episode_description=episode_description)
    if (result or {}).get('status') == 'failed':
        raise RuntimeError(
            f"Ad detection failed: {result.get('error') or 'unknown error'}")
    return {'ads': (result or {}).get('ads') or [], 'finished_at': time.monotonic()}


def _record_stream_history(db, slug, episode_id, podcast_title, episode_title,
                           audio_seconds, wall_seconds, busy_seconds, ads_detected,
                           outcome, error_message=None):
    """A history row per stream run (mode 'stream'); only a real failure is 'failed'. Speed is audio seconds per busy second."""
    podcast = db.get_podcast_row(slug)
    if podcast is None:
        return
    speed = (round(audio_seconds / busy_seconds, 2)
             if busy_seconds > 0 and audio_seconds else None)
    tokens = {'input_tokens': 0, 'output_tokens': 0, 'cost': 0.0}
    ctx = run_context.current()
    run_id = ctx.run_id if (ctx is not None and ctx.slug == slug
                            and ctx.episode_id == str(episode_id)) else None
    try:
        if run_id:
            ledger = db.get_run_usage_totals(run_id)
            tokens = {'input_tokens': ledger['input_tokens'],
                      'output_tokens': ledger['output_tokens'],
                      'cost': float(ledger['cost_usd'])}
        db.record_processing_history(
            podcast['id'], slug, podcast_title, episode_id, episode_title,
            status='failed' if outcome == 'failed' else 'completed',
            processing_duration_seconds=round(max(0.0, wall_seconds), 1),
            ads_detected=ads_detected,
            error_message=error_message,
            input_tokens=tokens['input_tokens'],
            output_tokens=tokens['output_tokens'],
            llm_cost=tokens['cost'],
            processing_stats={'mode': 'stream', 'stream_seconds': round(audio_seconds, 1)},
            run_id=run_id, is_stream=True, stream_outcome=outcome, stream_speed=speed)
    except Exception as e:
        logger.warning(f"[{slug}:{episode_id}] Could not record stream history: {e}")


def _status_before_stream(episode):
    """The status to restore when a stream produced nothing: never a stream-owned one."""
    status = (episode or {}).get('status')
    return status if status in (EpisodeStatus.DISCOVERED.value, EpisodeStatus.FAILED.value,
                                EpisodeStatus.DEFERRED.value) else EpisodeStatus.PENDING.value


def _normal_run_priority(db, slug, episode_id, podcast=None):
    podcast = podcast or db.get_podcast_row(slug) or {}
    episode = db.get_episode_stream_state(slug, episode_id) or {}
    return compute_queue_priority(
        podcast.get('queue_priority'), episode.get('published_at'), manual=False,
        apply_fresh_boost=db.get_setting_bool('process_new_episodes_first', True))


def _queue_unresumable_preview(db, storage, slug, episode_id, allowed):
    """A reader ran out of bytes on a kept paused preview it cannot resume: queue the normal run, unless a busy slot or paused queue only needs time."""
    if not allowed or stream_admission_block(db) is not None or not episode_may_stream(db, storage, slug, episode_id):
        return
    if db.queue_kept_preview_run(slug, episode_id, _normal_run_priority(db, slug, episode_id)):
        logger.info(f"[{slug}:{episode_id}] Kept preview cannot resume; normal run queued")


def _conclude_stream(db, slug, episode_id, out_path, state, *, error=None, no_resume=False,
                     ads_removed=None, ads_seconds=None):
    """The stream ended: mark the episode streamed (or restore it when nothing was served) and queue a normal run.

    With the follow-up off, a finished or listener-abandoned stream that produced audio keeps its preview instead.
    """
    podcast = db.get_podcast_row(slug) or {}
    priority = _normal_run_priority(db, slug, episode_id, podcast)
    produced = _file_size(out_path) > 0
    keep_preview = (produced and state in ('done', 'paused') and not no_resume
                    and not stream_followup_enabled(db, podcast))
    db.conclude_stream_run(
        slug, episode_id, state, produced=produced, priority=priority, queue_normal=not keep_preview,
        error=error, no_resume=no_resume, ads_removed=ads_removed, ads_seconds=ads_seconds)
    if keep_preview:
        logger.info(f"[{slug}:{episode_id}] Preview kept; no normal run queued")


def _begin_stream(db, slug, episode_id, out_path, manifest_path, episode_row):
    """Resume from the layout file or start fresh, then mark the row 'fetching'; files first, so a crash leaves the row behind them.

    Returns (run, resuming, chunks, emitted_bytes, stream_format).
    """
    run = db.get_stream_run(slug, episode_id) or {}
    chunks = _read_manifest(manifest_path).get('chunks')
    emitted_bytes = chunks[-1].get('emitted_bytes') if isinstance(chunks, list) and chunks else None
    resuming = (run.get('state') in RESUMABLE_STATES and not run.get('error')
                and isinstance(emitted_bytes, int) and emitted_bytes > 0)
    done_chunks = list(chunks) if resuming else []
    if resuming:
        with open(out_path, 'r+b') as f:
            f.truncate(emitted_bytes)
    else:
        emitted_bytes = 0
        _write_manifest(manifest_path, {'chunks': []})
        if os.path.exists(out_path):
            os.remove(out_path)
    db.begin_stream_run(slug, episode_id, resuming=resuming,
                        prior_status=_status_before_stream(episode_row))
    run = db.get_stream_run(slug, episode_id)
    return run, resuming, done_chunks, emitted_bytes, run['stream_format']


def _download_failure(error, download_error):
    """A step that died because its download failed is reported as that download failure."""
    if download_error and not str(error).startswith('audio download'):
        return RuntimeError(f'audio download failed: {download_error[0]}')
    return error


def _start_or_follow_download(storage, db, slug, episode_id, episode_url, original_path):
    """(done event, error list, started) for the original: follow a live download, start one, or copy local audio."""
    download_done = threading.Event()
    download_error = []
    abandoned = threading.Event()
    if not (episode_url and not original_path.exists()):
        episode_audio = storage.get_episode_path(slug, episode_id)
        if not original_path.exists():
            if not episode_audio.exists():
                raise RuntimeError('audio download failed and no local episode audio exists')
            shutil.copyfile(episode_audio, original_path)
        download_done.set()
        return download_done, download_error, False
    with _DOWNLOADS_LOCK:
        live = _DOWNLOADS.get((slug, episode_id))
        if live is not None and not live[0].is_set():
            # A run that went waiting left its download going: follow it, never start a second writer.
            return live[0], live[1], False
        part_path = _part_path(original_path)
        if part_path.exists():
            part_path.unlink()
        _DOWNLOADS[(slug, episode_id)] = (download_done, download_error, abandoned)
        threading.Thread(
            target=_download_progressive,
            args=(slug, episode_id, episode_url, part_path, original_path, db,
                  download_done, download_error, abandoned),
            daemon=True,
        ).start()
    return download_done, download_error, True


def run_streaming_episode(db, storage, transcriber, detector,
                          slug, episode_id, episode_url, episode_title,
                          podcast_name, episode_description,
                          episode_artwork_url=None, cancel_event=None):
    """Run the chunked streaming pipeline for one claimed episode: LLM detection only, never published."""
    out_path, manifest_path = stream_paths(storage, slug, episode_id)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    episode_row = db.get_episode_stream_state(slug, episode_id) or {}
    run, resuming, done_chunks, emitted_bytes, stream_format = _begin_stream(
        db, slug, episode_id, out_path, manifest_path, episode_row)

    def check_cancel():
        _check_cancel(cancel_event, slug, episode_id)

    from main_app import status_service  # deferred: importing main_app builds the app

    pipeline = None
    detect_pool = None
    duration = None
    declared_size = None
    original_path = None
    download_error = []
    spans = []
    run_started = time.monotonic()
    # Speed rule: a chunk's busy time is its transcribe-plus-detect span (submit to
    # detection result, counted once) plus its encode time; waits are excluded.
    run_audio, run_busy = 0.0, 0.0
    bitrate = resolved_stream_bitrate(db)

    def end_run(outcome, state=None, ads=0, error_message=None, **conclude):
        """History row, stream conclusion (when ``state``) and status-service completion for a finished run."""
        if state:
            _conclude_stream(db, slug, episode_id, out_path, state, error=error_message, **conclude)
            if state in UNFINISHED_STATES:
                # After the row: a reader mid-response keeps its open handle and ends on its next poll.
                _drop_stream_files(storage, slug, episode_id)
        _record_stream_history(db, slug, episode_id, podcast_name, episode_title,
                               run_audio, time.monotonic() - run_started, run_busy,
                               ads, outcome, error_message=error_message)
        status_service.complete_job(slug, episode_id)

    try:
        # The download writes to a temporary name and renames at the end: a
        # killed run must not leave a partial file that reads as complete.
        original_path = storage.get_original_path(slug, episode_id)
        original_path.parent.mkdir(parents=True, exist_ok=True)
        chunk_len = max(30.0, float(_tunable(db, 'stream_chunk_seconds')
                                    or STREAM_CHUNK_SECONDS_DEFAULT))
        first_seconds = float(_tunable(db, 'stream_first_chunk_seconds') or 0)
        first_len = min(max(10.0, first_seconds), chunk_len) if first_seconds > 0 else chunk_len
        lookahead = min(LOOKAHEAD_SECONDS, max(0.0, chunk_len / 3.0))

        download_done, download_error, started_download = _start_or_follow_download(
            storage, db, slug, episode_id, episode_url, original_path)
        if started_download:
            status_service.update_job_stage(slug, episode_id, 'downloading', 0)

        duration_hint = episode_row.get('rss_duration')
        duration_hint = float(duration_hint) if duration_hint else None

        if not resuming:
            # A local original can be probed right away; a growing download
            # only has the RSS hint until enough bytes exist.
            if original_path.exists():
                probed = _ffprobe_duration(original_path)
                if probed and probed > 1.0:
                    duration_hint = duration_hint or probed
            identity = canonical_identity(
                storage, db, slug, episode_id, duration_hint=duration_hint,
                source_length=(original_path.stat().st_size
                               if original_path.exists() else None))
            declared_size = identity.get('declared_size')
        else:
            declared_size = run.get('declared_size')
        if declared_size and duration_hint:
            max_bps = max(8000, int(
                (declared_size - TAG_RESERVE_BYTES) * 8 / duration_hint * 0.98))
            bitrate = _fit_bitrate(bitrate, max_bps)
        if stream_format:
            # A resumed run keeps the layout its earlier pieces were encoded with.
            bitrate = stream_format['bitrate']

        logger.info(f"[{slug}:{episode_id}] Streaming JIT: "
                    f"{'resuming' if resuming else 'starting'} "
                    f"({len(done_chunks)} chunk(s) done), "
                    f"{chunk_len:.0f}s chunks + {lookahead:.0f}s lookahead, {bitrate}, "
                    f"declared {declared_size or 'streamed length'}")

        pipeline = _ParallelTranscriber(transcriber, slug, episode_id, original_path)
        detect_pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
        probe_memo = {}

        bps = _bitrate_bps(bitrate)

        listener_cache = {'at': None, 'summary': None, 'swept_at': None}
        last_live = [run_started]

        def _listener_summary():
            """Listeners of every worker for this episode, read at most once per LISTENER_POLL_SECONDS."""
            now = time.monotonic()
            if listener_cache['at'] is None or now - listener_cache['at'] >= LISTENER_POLL_SECONDS:
                wall = time.time()
                summary = db.stream_listener_summary(slug, episode_id, now=wall)
                if (listener_cache['swept_at'] is None
                        or now - listener_cache['swept_at'] >= LISTENER_LIVE_SECONDS):
                    listener_cache['swept_at'] = now
                    db.delete_stale_stream_listeners(now=wall)
                listener_cache.update(at=now, summary=summary)
                if summary['count'] > 0:
                    last_live[0] = now
            return listener_cache['summary']

        def _listeners_ok(next_start):
            """Whether ``next_start`` is within the listener cap; with none live it runs on until LISTENER_ABANDON_SECONDS."""
            check_cancel()
            summary = _listener_summary()
            if summary['count'] == 0:
                if time.monotonic() - last_live[0] > LISTENER_ABANDON_SECONDS:
                    raise RunAbandoned()
                return True
            wanted_s = summary['wanted_offset'] * 8.0 / max(bps, 1)
            return next_start - wanted_s <= LISTENER_AHEAD_SECONDS

        def _wait_for_listeners(next_start):
            if not _listeners_ok(next_start):
                raise RunWaiting()

        def _watch_source(watch):
            """Raise once the download adds no bytes for too long: SOURCE_START_SECONDS before any chunk exists, else SOURCE_WAIT_SECONDS."""
            size, now = _file_size(_source_audio(original_path)), time.monotonic()
            if size != watch[0]:
                watch[:] = [size, now]
                return
            limit = SOURCE_START_SECONDS if _file_size(out_path) == 0 else SOURCE_WAIT_SECONDS
            if now - watch[1] > limit:
                # The thread may sit in its own connect or read timeout: leave it to end there and write nothing.
                _abandon_download(slug, episode_id, original_path)
                raise RuntimeError('audio download timed out')

        def _wait_for_audio(needed):
            """Block until the growing download holds ``needed`` seconds."""
            watch = [None, time.monotonic()]
            while (not download_done.is_set()
                   and not _partial_audio_ready(_source_audio(original_path), needed, probe_memo)):
                if download_error:
                    raise RuntimeError(f'audio download failed: {download_error[0]}')
                check_cancel()
                _watch_source(watch)
                time.sleep(0.5)
            if download_error:
                raise RuntimeError(f'audio download failed: {download_error[0]}')

        # Spans are planned against the duration known so far (RSS hint or probe), which grows with the download.
        duration = duration_hint
        spans = []

        def _extend_spans_to(count):
            """Plan spans until ``count`` exist; False when none more can be planned (covered or no audio)."""
            nonlocal duration
            source = _source_audio(original_path)
            if not source.exists():
                return False
            probed = _ffprobe_duration(source)
            if probed and (duration is None or probed > duration):
                duration = probed
            if not duration or duration <= 1.0:
                return False
            while len(spans) < count and (not spans or spans[-1][2] < duration - 1.0):
                pos = spans[-1][2] if spans else 0.0
                if pos >= duration - 1.0:
                    break
                span = first_len if pos == 0 else chunk_len
                spans.append([pos, min(pos + span + lookahead, duration),
                              min(pos + span, duration)])
            return len(spans) >= count

        def _next_span_ready(i):
            """True once span ``i`` is planned; False when the audio ended. Waits while a running download can still supply it."""
            watch = [None, time.monotonic()]
            while True:
                finished = download_done.is_set()
                if download_error:
                    raise RuntimeError(f'audio download failed: {download_error[0]}')
                if _extend_spans_to(i + 1):
                    return True
                source = _source_audio(original_path)
                if finished:
                    if not source.exists():
                        raise RuntimeError('audio download produced no file')
                    return False
                if spans and duration_hint:
                    return False
                check_cancel()
                _watch_source(watch)
                time.sleep(0.5)

        trans_futs = {}
        detect_futs = {}
        launched_at = {}
        carry = []
        ads_removed, ad_seconds = 0, 0.0
        part_index = len(done_chunks)

        def _launch(i, chunk_end_i, span_end_i):
            pos_i = spans[i][0]
            if pos_i not in trans_futs:
                trans_futs[pos_i] = pipeline.submit_transcription(pos_i, span_end_i)
                launched_at[pos_i] = time.monotonic()
                detect_futs[pos_i] = detect_pool.submit(
                    run_context.run_in_worker_thread(_detect_chunk),
                    slug, episode_id, detector, podcast_name,
                    episode_title, episode_description,
                    pos_i, chunk_end_i, trans_futs[pos_i])

        index = 0
        while True:
            check_cancel()
            if index < len(done_chunks):
                # Resumed run: this chunk's detection already ran; its bytes
                # are already in the file.
                chunk = done_chunks[index]
                ads_removed += chunk.get('ads_removed', 0)
                ad_seconds += chunk.get('ads_seconds', 0.0)
                carry = [m for m in _chunk_markers(chunk)
                         if m['end'] > chunk['chunk_end']]
                index += 1
                continue
            if not _next_span_ready(index):
                break

            _wait_for_listeners(spans[index][0])
            pos, span_end, chunk_end = spans[index]
            _wait_for_audio(span_end)
            if stream_format is None:
                layout = _probe_audio_layout(_source_audio(original_path))
                if layout is None:
                    raise RuntimeError('could not read the source audio format')
                stream_format = {'bitrate': bitrate, 'channels': layout[0],
                                 'sample_rate': layout[1]}
                db.update_stream_run(slug, episode_id, stream_format=stream_format)
            if declared_size:
                # The source can outrun its declared duration; bytes already promised cannot grow, so lower the rate or hand off.
                fitted = fit_remaining_bitrate(
                    declared_size, emitted_bytes, (duration or span_end) - pos,
                    stream_format['bitrate'], stream_format['sample_rate'])
                if fitted is None:
                    raise RunHandoff()
                if fitted != stream_format['bitrate']:
                    logger.warning(f"[{slug}:{episode_id}] Source outruns its declared length: "
                                   f"encoding the rest at {fitted} instead of {stream_format['bitrate']}")
                    stream_format['bitrate'] = fitted
                    bps = _bitrate_bps(fitted)
                    db.update_stream_run(slug, episode_id, stream_format=stream_format)
            if download_done.is_set() and index == len(spans) - 1:
                # The probed duration is final: clamp the last chunk.
                real = _ffprobe_duration(original_path)
                if real and real > 1.0:
                    duration = real
                    chunk_end = min(chunk_end, duration)
                    span_end = min(span_end, duration)

            _launch(index, chunk_end, span_end)
            # Start the next chunk early when its audio is ready and listeners
            # allow; nothing here waits on it.
            _extend_spans_to(index + 2)
            if index + 1 < len(spans):
                next_pos, next_span_end, next_chunk_end = spans[index + 1]
                if (next_pos not in trans_futs and not download_error
                        and _listeners_ok(next_pos)
                        and (download_done.is_set() or _partial_audio_ready(
                            _source_audio(original_path), next_span_end, probe_memo))):
                    _launch(index + 1, next_chunk_end, next_span_end)

            detection = detect_futs[pos].result()
            busy = max(0.0, detection['finished_at'] - launched_at[pos])

            # The detection window already reaches past chunk_end, so the chunk
            # emits on its own result; a cut running past it is carried forward.
            ads_in = [_marker_fields(a) for a in detection['ads']] + carry
            markers = _merge_ads(ads_in)
            rel_cuts = [(m['start'], m['end']) for m in markers]
            counted_before = [(m['start'], m['end']) for m in carry
                              if m['start'] < pos and (m['end'] - m['start']) >= MIN_CUT_SECONDS]
            carry = [m for m in markers if m['end'] > chunk_end]
            # Long cuts that touch this chunk only: a boundary-clipped tail may be shorter than MIN_CUT_SECONDS.
            applied = [(a, b) for a, b in rel_cuts
                       if b > pos and a < chunk_end and (b - a) >= MIN_CUT_SECONDS]
            keeps = plan_keeps(
                [(max(0.0, a - pos), min(b, chunk_end) - pos) for a, b in applied],
                chunk_end - pos, min_cut=0.0)

            # An ad counts in the chunk where it starts, not where it is carried; lookahead-only ads wait for their chunk.
            chunk_ads = sum(
                1 for a, b in applied
                if not any(ca < b and cb > a for ca, cb in counted_before))
            emitted = 0.0
            encode_started = time.monotonic()
            for a, b in keeps:
                part_path = original_path.parent / f'{episode_id}-stream-part-{part_index}.mp3'
                part_index += 1
                _encode_piece(_source_audio(original_path), pos + a, pos + b,
                              str(part_path), stream_format['bitrate'],
                              stream_format['channels'], stream_format['sample_rate'])
                with open(out_path, 'ab') as f, open(part_path, 'rb') as part:
                    shutil.copyfileobj(part, f, 65536)
                os.remove(str(part_path))
                emitted += b - a
            run_busy += busy + (time.monotonic() - encode_started)
            run_audio += chunk_end - pos
            ads_removed += chunk_ads
            ad_seconds += (chunk_end - pos) - emitted
            # A chunk that is entirely ad emits nothing: the file may not
            # exist until the first piece is written.
            emitted_bytes = _file_size(out_path)
            done_chunks.append({
                'pos': pos, 'chunk_end': chunk_end,
                'cuts': [[a, b] for a, b in rel_cuts],
                'markers': markers,
                'ads_removed': chunk_ads, 'ads_seconds': round((chunk_end - pos) - emitted, 1),
                'emitted_bytes': emitted_bytes,
            })
            # Layout first: a crash before the row update leaves the row one chunk behind, and a resume follows the layout.
            _write_manifest(manifest_path, {'chunks': done_chunks})
            db.record_stream_chunk(slug, episode_id, output_seconds=round(chunk_end, 1),
                                   ads_removed=ads_removed, ads_seconds=round(ad_seconds, 1))
            if duration:
                status_service.update_job_stage(
                    slug, episode_id, 'transcribing', round(chunk_end / duration * 100, 1))
            logger.info(f"[{slug}:{episode_id}] Streaming JIT chunk "
                        f"{pos:.0f}s-{chunk_end:.0f}s: "
                        f"{chunk_ads} ad segment(s), {emitted:.0f}s audio emitted")
            index += 1

        detect_pool.shutdown(wait=False, cancel_futures=True)
        detect_pool = None

        if _file_size(out_path) == 0:
            raise RuntimeError('the source audio has no usable length')
        merged_ads = _merge_ads([m for chunk in done_chunks
                                 for m in _chunk_markers(chunk)])
        if declared_size:
            if os.path.getsize(out_path) > declared_size:
                raise RunHandoff()
            pad_stream_file(out_path, declared_size)
        _write_manifest(manifest_path, {'chunks': done_chunks, 'ad_markers': merged_ads})
        end_run('completed', 'done', len(merged_ads),
                ads_removed=ads_removed, ads_seconds=round(ad_seconds, 1))
        logger.info(f"[{slug}:{episode_id}] Streaming JIT complete: "
                    f"{len(merged_ads)} ad marker(s)")
    except RunWaiting:
        logger.info(f"[{slug}:{episode_id}] Streaming JIT waiting: "
                    f"{LISTENER_AHEAD_SECONDS}s ahead of the listeners; slot released")
        # The queue row closes so the end-of-run path does not requeue it; a resume opens a fresh row.
        db.enter_stream_waiting(slug, episode_id)
        end_run('waiting')
    except RunAbandoned:
        logger.info(f"[{slug}:{episode_id}] Streaming JIT abandoned: "
                    f"no listener for {LISTENER_ABANDON_SECONDS}s")
        end_run('abandoned', 'paused')
    except RunHandoff:
        logger.info(f"[{slug}:{episode_id}] Streaming JIT handed off: the audio does not fit the "
                    f"declared size; the normal run takes over")
        # no_resume keeps a reader from restarting a run that would overflow again.
        end_run('abandoned', 'paused', no_resume=True)
    except STOP_EXCEPTIONS as e:
        logger.info(f"[{slug}:{episode_id}] Streaming JIT stopped: {type(e).__name__}")
        cancelled = isinstance(e, ProcessingCancelled)
        db.stop_stream_run(slug, episode_id, 'cancelled' if cancelled else 'error',
                           'cancelled' if cancelled else str(e)[:300])
        _drop_stream_files(storage, slug, episode_id)
        raise
    except Exception as e:
        # Never serve or publish uncut audio: a failed stream ends here and the
        # episode goes to the normal queue, whose run cuts it or reports the failure.
        failure = _download_failure(e, download_error)
        logger.error(f"[{slug}:{episode_id}] Streaming JIT failed: {failure}")
        end_run('failed', 'error', error_message=str(failure)[:300])
    finally:
        if detect_pool is not None:
            detect_pool.shutdown(wait=False, cancel_futures=True)
        if pipeline is not None:
            pipeline.close()


def stream_running(slug, episode_id) -> bool:
    """Whether a stream-lane lease for the episode exists in the shared processing_runs table."""
    return (slug, episode_id) in ProcessingQueue().get_current(LANE_STREAM)


def stream_in_flight(db, slug, episode_id) -> bool:
    """Whether a stream run is running or admitted (an open queue row bound to the stream lane)."""
    return stream_running(slug, episode_id) or db.has_open_queue_row(slug, episode_id, lane=LANE_STREAM)


def _start_source(db, slug, episode):
    """Start arguments from the stored rows, for a resume with no feed lookup at hand."""
    podcast = db.get_podcast_by_slug(slug) or {}
    return {
        'original_url': episode.get('original_url'),
        'title': episode.get('title') or 'Unknown',
        'podcast_name': podcast.get('title') or slug,
        'description': episode.get('description'),
        'artwork_url': episode.get('artwork_url'),
        'published': episode.get('published_at'),
        'rss_duration': episode.get('rss_duration'),
        'enclosure_length': None,
    }


def request_stream_start(db, storage, slug, episode_id, *, relay, source=None, allow_start=True):
    """Admit and start a stream run: 'started', 'queued' (the leader picks it up), 'running', or None when refused.

    The episode row is re-read, so a hold that outlived an approval, publish or failure cannot start a run.
    """
    from main_app import status_service  # deferred: importing main_app builds the app
    from main_app.processing import start_background_processing

    podcast = db.get_podcast_by_slug(slug)
    episode = db.get_episode_stream_state(slug, episode_id)
    if (episode is None or not allow_start
            or not stream_eligible(db, podcast, episode, relay=relay)
            or not episode_may_stream(db, storage, slug, episode_id, episode)):
        return None
    run = db.get_stream_run(slug, episode_id) or {}
    run_state = run.get('state')
    # A finished or failed stream stays closed until its normal run has ended and retired it.
    if run_state in ('error', 'done') and not run.get('retired'):
        return None
    if run.get('no_resume'):
        return None
    # A reprocess in flight owns the episode.
    if episode.get('reprocess_mode'):
        return None
    # A streamed episode keeps its preview: only a waiting or paused stream resumes.
    if episode.get('status') == EpisodeStatus.STREAMED and run_state not in PARKED_STATES:
        return None
    if stream_running(slug, episode_id):
        return 'running'
    if ProcessingQueue().is_processing(slug, episode_id):
        return None
    if stream_admission_block(db) is not None:
        return None
    source = source or _start_source(db, slug, episode)
    created = db.request_stream_run(slug, episode_id, requested_at=utc_now_iso(),
                                    source=REPROCESS_SOURCE_JIT)
    canonical_identity(
        storage, db, slug, episode_id,
        duration_hint=source.get('rss_duration') or episode.get('rss_duration'),
        source_length=source.get('enclosure_length'))
    started, reason = start_background_processing(
        slug, episode_id, source['original_url'], source['title'], source['podcast_name'],
        source['description'], source['artwork_url'], published_at=source['published'],
        lane=LANE_STREAM)
    if reason == 'queue_only':
        # A follower worker cannot run it: the leader's dispatcher claims the stream-lane row.
        priority = compute_queue_priority(
            db.get_podcast_queue_priority(slug), source['published'], manual=True)
        db.upsert_episode_for_processing(
            slug, episode_id, source['original_url'], source['title'], source['published'],
            source['description'], priority=priority, lane=LANE_STREAM)
        status_service.queue_episode(slug, episode_id, source['title'], source['podcast_name'])
        return 'queued'
    if started:
        return 'started'
    if stream_running(slug, episode_id):
        return 'running'
    db.withdraw_stream_request(slug, episode_id, created=created)
    return None


def settle_waiting_streams(db, storage):
    """Hand waiting streams nobody listens to over to the normal queue; returns how many."""
    settled = 0
    for run in db.list_waiting_stream_runs():
        slug, episode_id = run['slug'], run['episode_id']
        if stream_running(slug, episode_id):
            continue
        now = time.time()
        if db.stream_listener_summary(slug, episode_id, now=now)['count'] > 0:
            if run['idle_since'] is not None:
                db.update_stream_run(slug, episode_id, idle_since=None)
            continue
        if run['idle_since'] is None:
            db.update_stream_run(slug, episode_id, idle_since=now)
        elif now - run['idle_since'] >= LISTENER_ABANDON_SECONDS:
            out_path, _ = stream_paths(storage, slug, episode_id)
            _conclude_stream(db, slug, episode_id, out_path, 'paused')
            settled += 1
    return settled


def _reader_can_wait(db, storage, slug, episode_id, relay, run):
    """Whether a reader out of bytes can still get more: the episode streams, and a run exists or can be resumed."""
    episode = db.get_episode_stream_state(slug, episode_id)
    if not episode_may_stream(db, storage, slug, episode_id, episode):
        return False
    if stream_running(slug, episode_id):
        return True
    if not stream_eligible(db, db.get_podcast_by_slug(slug), episode, relay=relay):
        return False
    return run.get('state') in PARKED_STATES or stream_in_flight(db, slug, episode_id)


def _resume_wanted(run, size, off):
    """Whether this reader needs a stream run: a paused stream out of bytes, or a waiting one nearly out."""
    state = run.get('state')
    if off >= size:
        return state in PARKED_STATES
    if state != 'waiting':
        return False
    fmt = run.get('stream_format') or {}
    byte_rate = _bitrate_bps(fmt.get('bitrate')) / 8.0
    return size - off <= RESUME_LEAD_SECONDS * byte_rate


_HOLDS = 0
_HOLDS_LOCK = threading.Lock()


def holds_available(db) -> bool:
    """Whether this worker process can take another held response (a cheap pre-check; admission is reserve_hold)."""
    cap = resolve_stream_holds_per_worker(db)
    with _HOLDS_LOCK:
        return _HOLDS < cap


def active_holds() -> int:
    with _HOLDS_LOCK:
        return _HOLDS


def reserve_hold(cap) -> bool:
    """Take a hold slot if fewer than ``cap`` are taken; the check and the increment are one step."""
    global _HOLDS
    with _HOLDS_LOCK:
        if _HOLDS >= cap:
            return False
        _HOLDS += 1
        return True


def release_hold() -> None:
    global _HOLDS
    with _HOLDS_LOCK:
        _HOLDS = max(0, _HOLDS - 1)


def admit_hold(db, make_response):
    """Reserve a slot, then build the response with ``make_response(release)``; None when the per-worker cap is full.

    ``release`` is idempotent and runs when the generator ends or the response closes, iterated or not.
    """
    if not reserve_hold(resolve_stream_holds_per_worker(db)):
        return None
    released = threading.Event()

    def release():
        if not released.is_set():
            released.set()
            release_hold()

    try:
        response = make_response(release)
    except BaseException:
        release()
        raise
    response.call_on_close(release)
    return response


def stream_hold_generator(storage, db, slug, episode_id, start=0, end=None,
                          relay=False, start_source=None, may_start=None, release=None):
    """Tail the streamed cut from ``start`` to ``end`` inclusive. Without ``release`` (a slot from admit_hold) it counts as a hold from first iteration."""
    global _HOLDS
    if release is None:
        with _HOLDS_LOCK:
            _HOLDS += 1
        release = release_hold
    try:
        reached = yield from _hold_loop(storage, db, slug, episode_id, start, end, relay, start_source, may_start)
        if end is not None and reached <= end:
            if reached > start:
                logger.warning(f"[{slug}:{episode_id}] stream ended early, connection dropped: "
                               f"byte {reached} of {end + 1}")
            raise StreamTruncated(f'{slug}:{episode_id} ended at byte {reached} of {end + 1}')
    finally:
        release()


def _hold_loop(storage, db, slug, episode_id, start, end, relay, start_source, may_start):
    """Tail loop: paces the run via the listener row, closes stalled readers and resumes a waiting or paused stream unless ``may_start`` refuses."""
    out_path, _ = stream_paths(storage, slug, episode_id)
    off = start
    read_off = 0
    last_progress = time.monotonic()
    last_read_at = None
    listener_id = uuid.uuid4().hex
    last_beat = time.monotonic()
    last_ask = None
    last_check = None
    streamable = True
    run = {}

    def beat(force=False):
        nonlocal last_beat
        now = time.monotonic()
        if force or now - last_beat >= LISTENER_HEARTBEAT_SECONDS:
            last_beat = now
            try:
                db.upsert_stream_listener(listener_id, slug, episode_id, read_offset=read_off,
                                          wanted_offset=off, last_read_at=last_read_at,
                                          now=time.time())
            except Exception as e:
                logger.warning(f"[{slug}:{episode_id}] Could not record the listener: {e}")

    def refresh_run():
        nonlocal run
        run = db.get_stream_hold_state(slug, episode_id) or {}

    beat(force=True)
    try:
        while True:
            try:
                refresh_run()
                try:
                    size = os.path.getsize(out_path)
                except OSError:
                    size = 0
                if size > off:
                    limit = size - 1 if end is None else min(size - 1, end)
                    if limit >= off:
                        with open(out_path, 'rb') as f:
                            f.seek(off)
                            remaining = limit - off + 1
                            while remaining > 0:
                                data = f.read(min(65536, remaining))
                                if not data:
                                    break
                                off += len(data)
                                remaining -= len(data)
                                last_progress = time.monotonic()
                                last_read_at = time.time()
                                read_off = off
                                yield data
                                beat()
                done = run.get('state') == 'done'
                if (end is not None and off > end) or (done and off >= size):
                    return off
                if not done:
                    now = time.monotonic()
                    check_due = last_check is None or now - last_check >= STREAMABLE_CHECK_SECONDS
                    if check_due:
                        last_check = now
                        streamable = _reader_can_wait(db, storage, slug, episode_id, relay, run)
                    if not streamable and off >= size:
                        if run.get('state') == 'paused':
                            _queue_unresumable_preview(
                                db, storage, slug, episode_id, may_start() if may_start is not None else True)
                        return off
                    if _resume_wanted(run, size, off):
                        if last_ask is None or now - last_ask >= RESUME_ASK_SECONDS:
                            last_ask = now
                            if not stream_in_flight(db, slug, episode_id):
                                allowed = may_start() if may_start is not None else True
                                refused = request_stream_start(
                                    db, storage, slug, episode_id, relay=relay,
                                    source=start_source, allow_start=allowed) is None
                                # A reader on a paused stream gets what exists, never a dead wait.
                                if refused and (run.get('state') == 'paused'
                                                or (not allowed and off >= size)):
                                    if run.get('state') == 'paused':
                                        _queue_unresumable_preview(db, storage, slug, episode_id, allowed)
                                    return off
                    elif (check_due and run.get('error') and off >= size
                            and not stream_in_flight(db, slug, episode_id)):
                        return off
            except GeneratorExit:
                raise
            except FileNotFoundError:
                # The files of a failed stream were removed under this reader: it ends as truncated.
                return off
            except Exception:
                logger.exception("[%s:%s] Stream hold generator failed", slug, episode_id)
                return off
            if (not done
                    and time.monotonic() - last_progress > LISTENER_STALL_SECONDS):
                logger.info(f"[{slug}:{episode_id}] Stream hold closed: no bytes "
                            f"read for {LISTENER_STALL_SECONDS}s")
                return off
            beat()
            time.sleep(0.4)
    finally:
        db.delete_stream_listener(listener_id)


def release_unrunnable_streams(db) -> int:
    """Queue stream-lane rows as normal runs when no stream lane can run them: no slot, or the feed's streaming is off."""
    return db.release_unrunnable_stream_rows(
        all_feeds=resolve_stream_slots(db) == 0, global_on=streaming_enabled(db))


def streams_usable(db) -> bool:
    """Whether any stream can run: a slot is set and the switch or some feed's override is on."""
    return resolve_stream_slots(db) > 0 and (
        streaming_enabled(db) or db.any_stream_jit_override_on())


def list_streams(db, slug=None, episode_id=None):
    """Streaming runs (active and finished) for the Queue page: the newest STREAM_LIST_LIMIT, or the one named."""
    return [{
        'episodeId': run['episode_id'],
        'slug': run['slug'],
        'title': run['episode_title'] or run['episode_id'],
        'feed': run['feed_title'] or run['slug'],
        'state': run['state'],
        'duration': run['original_duration'] or run['rss_duration'],
        'outputSeconds': run['output_seconds'],
        'adsRemoved': run['ads_removed'],
        'adsSeconds': run['ads_seconds'],
        'endedAt': run['ended_at'],
        'error': run['error'],
    } for run in db.list_stream_runs(slug, episode_id, STREAM_LIST_LIMIT)]
