"""On-demand streaming JIT: start playing while the episode is still processing.

A request for an unprocessed own-audio episode normally waits for the full
pipeline (download, transcribe, detect, cut) and returns 503 until the
processed file exists. When ``stream_jit_enabled`` is on, the episode serving
path stamps the queue row with ``reprocess_mode='streaming'`` and holds the
requesting HTTP session open; the dispatcher claims the row like any other
run and this module's chunked pipeline sends cut (processed, ad-free) audio
to the waiting client as it becomes ready:

1. **Download** - the episode downloads sequentially and is retained (the
   operator's keep-original retention choice is honored at completion)
2. **Chunked processing** - 60 second chunks (``stream_chunk_seconds``,
   configurable 60-600) with 60 seconds of lookahead into the next chunk; the
   first chunk defaults to 30 seconds. Each chunk is transcribed with the
   active backend and checked for ads with the existing detection prompts,
   then encoded (``stream_bitrate``, 64 kbps mono by default) and appended to
   the file being served. The last few seconds of each chunk are held back
   until the next chunk's detection has decided whether a cut crosses the
   boundary
3. **Finish** - when the run finishes, the streamed file becomes the
   episode's processed audio; there is no second pass over the whole file.
   The run persists the word-level transcript and ad markers

Concurrency is governed by the whisper pool's ``max_episodes`` slots exactly
like classic runs; runs respect pause, schedule and rate-limit holds by
waiting for a slot (the requesting session is already held). A client
disconnect does not stop the run: the response generator only tails the
growing output file, and a reconnect attaches to the same artifacts.
"""
import hashlib
import json
import logging
import math
import os
import shutil
from utils.subprocess_registry import tracked_run
import threading
import time
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from email.utils import formatdate

try:
    import fcntl
except ImportError:
    fcntl = None

from cancel import ProcessingCancelled
from transcriber import common
from config import resolve_env_backed_default
from utils.constants import EpisodeStatus

logger = logging.getLogger('podcast.streaming')

CHUNK_SECONDS_DEFAULT = 180
LOOKAHEAD_SECONDS = 60
STREAM_BITRATE_DEFAULT = '64k'
STREAM_SAMPLE_RATE = 24000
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


def streaming_enabled(db) -> bool:
    """Whether the stream_jit_enabled setting is on (default off)."""
    return db.get_setting_bool('stream_jit_enabled', False)


def _tunable(db, key):
    """DB value for an env-backed key, falling back to env/default."""
    value = db.get_setting(key)
    if value is not None and str(value).strip() != '':
        return value
    return resolve_env_backed_default(key)


def stream_paths(storage, slug, episode_id):
    """(output mp3, manifest json) paths for an episode's streamed cut."""
    out_path = storage._validated_episode_leaf(
        slug, episode_id, f'{episode_id}-stream.mp3')
    manifest_path = storage._validated_episode_leaf(
        slug, episode_id, f'{episode_id}-stream.json')
    return out_path, manifest_path


STREAM_ARTIFACT_GRACE_HOURS = 48


def published_stream_fallback(storage, slug, episode_id, manifest):
    """(published file, declared size) when the streamed file was swept.

    The sweep deletes a finished stream file because it exactly duplicates
    the published cut; the stream URL then serves the published audio so
    players holding that URL keep working. Returns None unless the
    manifest says the run published a version that still matches the
    episode's processed audio.
    """
    if not isinstance(manifest, dict) or not manifest.get('done'):
        return None
    version = manifest.get('published_version')
    if not (isinstance(version, int) and version > 0):
        return None
    published_path = storage._validated_episode_leaf(
        slug, episode_id, f'{episode_id}-v{version}.mp3')
    if not published_path.exists():
        return None
    declared = manifest.get('declared_size')
    if (isinstance(declared, int) and declared > 0
            and published_path.stat().st_size != declared):
        return None
    return published_path, declared


def sweep_published_stream_files(storage, db, grace_hours=STREAM_ARTIFACT_GRACE_HOURS,
                                 now=None):
    """Delete streamed cut files that duplicate published audio.

    A published stream file is an exact copy of the episode's published
    cut; keeping both doubles the storage of every JIT episode.
    For each manifest whose run finished, published a version that is still
    the episode's current processed audio, and did so at least
    ``grace_hours`` ago, remove the stream file (and orphaned chunk parts of
    finished or dead runs). The manifest stays: it is tiny and the stream
    URL keeps serving via the published file.
    """
    import time as _time
    from utils.time import parse_iso_utc

    now = now if now is not None else _time.time()
    cutoff = now - grace_hours * 3600
    freed_bytes = 0
    removed = 0
    episodes_root = os.path.join(storage.data_dir, 'podcasts')
    if not os.path.isdir(episodes_root):
        return 0, 0
    for slug in os.listdir(episodes_root):
        episodes_dir = os.path.join(episodes_root, slug, 'episodes')
        if not os.path.isdir(episodes_dir):
            continue
        for name in os.listdir(episodes_dir):
            if not name.endswith('-stream.json'):
                continue
            episode_id = name[:-len('-stream.json')]
            try:
                _, manifest_path = stream_paths(storage, slug, episode_id)
            except Exception:
                continue
            manifest = _read_manifest(manifest_path)
            if not isinstance(manifest, dict):
                continue
            out_path = manifest_path.with_suffix('.mp3')
            done = bool(manifest.get('done'))
            published_version = manifest.get('published_version')
            if done and isinstance(published_version, int) and published_version > 0:
                episode = db.get_episode(slug, episode_id) or {}
                processed_at = parse_iso_utc(episode.get('processed_at') or '')

                if (episode.get('processed_version') == published_version
                        and processed_at is not None
                        and processed_at.timestamp() <= cutoff):
                    published_path = manifest_path.parent / (
                        f'{episode_id}-v{published_version}.mp3')
                    declared = manifest.get('declared_size')
                    if published_path.exists() and (
                            not isinstance(declared, int) or declared <= 0
                            or published_path.stat().st_size == declared):
                        try:
                            freed_bytes += out_path.stat().st_size
                            out_path.unlink()
                            removed += 1
                        except OSError:
                            pass
            # Chunk and part leftovers of finished or dead runs: nothing
            # reads them once the run is no longer active.
            active = done is False and not manifest.get('error')
            if active:
                continue
            for part in manifest_path.parent.glob(f'{episode_id}-stream-*'):
                if part == out_path or not part.is_file():
                    continue
                try:
                    if part.stat().st_mtime <= cutoff:
                        freed_bytes += part.stat().st_size
                        part.unlink()
                        removed += 1
                except OSError:
                    pass
    return removed, freed_bytes


def _bitrate_bps(bitrate):
    try:
        value = str(bitrate or STREAM_BITRATE_DEFAULT).strip().lower()
        if value.endswith('k'):
            value = value[:-1]
        return max(8000, int(float(value) * 1000))
    except (TypeError, ValueError):
        return 64000


def declared_size_cap_bytes():
    try:
        from transcriber.settings import _max_download_mb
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


def _episode_timestamp(episode):
    for key in ('published_at', 'created_at'):
        raw = (episode or {}).get(key)
        if not raw:
            continue
        try:
            parsed = datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
        except ValueError:
            continue
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    return None


def canonical_etag(slug, episode_id, version, declared_size):
    raw = f'{slug}\0{episode_id}\0{version}\0{declared_size}'.encode('utf-8')
    return '"' + hashlib.sha256(raw).hexdigest()[:32] + '"'


def canonical_identity(storage, db, slug, episode_id, episode=None,
                       duration_hint=None, source_length=None, persist=True):
    _, manifest_path = stream_paths(storage, slug, episode_id)
    needs_lock = persist or os.path.exists(manifest_path)
    lock = _manifest_lock(manifest_path) if needs_lock else nullcontext()
    with lock:
        manifest = _read_manifest(manifest_path)
        updates = {}
        cap = declared_size_cap_bytes()
        declared_size = manifest.get('declared_size')
        if isinstance(declared_size, int) and declared_size > cap:
            declared_size = cap
            updates['declared_size'] = cap
        if not (isinstance(declared_size, int) and declared_size > 0):
            if duration_hint is None:
                duration_hint = manifest.get('duration')
            if source_length is None:
                source_length = manifest.get('source_length')
            bitrate = _tunable(db, 'stream_bitrate') if db is not None else STREAM_BITRATE_DEFAULT
            declared_size = declared_size_from_hints(
                duration_hint, source_length, bitrate, max_bytes=cap)
            if declared_size:
                updates['declared_size'] = declared_size
        version = manifest.get('publish_version')
        if not (isinstance(version, int) and version > 0):
            if episode is None and db is not None:
                episode = db.get_episode(slug, episode_id) or {}
            current = (episode or {}).get('processed_version')
            version = (current + 1) if isinstance(current, int) and current >= 0 else 1
            updates['publish_version'] = version
        started_at = manifest.get('started_at_ts')
        if not isinstance(started_at, (int, float)):
            if episode is None and db is not None:
                episode = db.get_episode(slug, episode_id) or {}
            started_at = _episode_timestamp(episode) or 0.0
            updates['started_at_ts'] = started_at
        if updates:
            for key, value in updates.items():
                if key == 'declared_size':
                    manifest[key] = value
                else:
                    manifest.setdefault(key, value)
            if persist:
                _write_manifest(manifest_path, manifest)
        declared_size = manifest.get('declared_size')
    version = manifest.get('publish_version')
    started_at = manifest.get('started_at_ts')
    return {
        'declared_size': declared_size if isinstance(declared_size, int) else None,
        'publish_version': version if isinstance(version, int) else None,
        'started_at_ts': started_at if isinstance(started_at, (int, float)) else None,
        'etag': (canonical_etag(slug, episode_id, version, declared_size)
                 if isinstance(version, int) and isinstance(declared_size, int) else None),
        'last_modified': (formatdate(started_at, usegmt=True)
                          if isinstance(started_at, (int, float)) and started_at > 0
                          else None),
    }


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


def _fit_bitrate(configured, max_bps):
    configured_bps = _bitrate_bps(configured)
    if configured_bps <= max_bps:
        return configured
    for bps, label in _ENCODE_BITRATES:
        if bps <= configured_bps and bps <= max_bps:
            return label
    return '8k'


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


def plan_keeps(cuts, chunk_len, min_cut=MIN_CUT_SECONDS, min_keep=MIN_KEEP_SECONDS):
    """Pure planner: keep ranges for one chunk given chunk-local cuts.

    Clamps cuts to ``[0, chunk_len]``, drops cuts shorter than ``min_cut``,
    merges overlapping/adjacent ones, and returns the complementary keep
    ranges (drops keep fragments shorter than ``min_keep``). An empty result
    means the whole chunk is an ad and no audio is emitted for it.
    """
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


def _write_manifest(manifest_path, payload):
    tmp = os.fspath(manifest_path) + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(payload, f)
    os.replace(tmp, manifest_path)


@contextmanager
def _manifest_lock(manifest_path):
    lock_path = os.fspath(manifest_path) + '.lock'
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(lock_path, flags, 0o600)
    try:
        if hasattr(os, 'fchmod'):
            os.fchmod(fd, 0o600)
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _read_manifest(manifest_path):
    try:
        with open(manifest_path) as f:
            return json.load(f)
    except (OSError, ValueError, TypeError):
        return {}


def _update_manifest(manifest_path, **kw):
    with _manifest_lock(manifest_path):
        payload = _read_manifest(manifest_path)
        payload.update(kw)
        _write_manifest(manifest_path, payload)


def _ffprobe_duration(path):
    out = tracked_run(
        ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
         '-of', 'csv=p=0', path], capture_output=True, text=True)
    try:
        return float(out.stdout.strip())
    except (ValueError, TypeError):
        return None


def _ffmpeg(*args):
    tracked_run(['ffmpeg', '-y', '-v', 'error', *args], check=True)


def _manifest_path_for(original_path):
    """The episode's stream manifest path, from the retained-original path."""
    eid = original_path.name.replace('-original.mp3', '')
    return original_path.parent / f'{eid}-stream.json'


def _download_progressive(slug, episode_id, episode_url, final_path, done, error_holder):
    """Stream the enclosure to ``final_path``, flushing as it grows.

    The chunk loop starts on partial audio once enough bytes have arrived.
    Mirrors transcriber.download_audio's HTTP behaviour (SSRF tier, UA,
    redirects, size cap). A failed download removes the partial file so a
    retry starts clean.
    """
    try:
        from transcriber import download_user_agent, HTTP_MAX_REDIRECTS_FEED
        from transcriber.settings import _max_download_mb
        from utils.safe_http import safe_get, stream_to_file_capped, URLTrust

        headers = {
            'User-Agent': download_user_agent(),
            'Accept': '*/*',
            'Accept-Language': 'en-US,en;q=0.9',
        }
        response = safe_get(
            episode_url,
            trust=URLTrust.FEED_CONTENT,
            timeout=(10, 300),
            max_redirects=HTTP_MAX_REDIRECTS_FEED,
            stream=True,
            headers=headers,
        )
        response.raise_for_status()
        # The enclosure host's exact original byte size: the declared-length
        # download mode needs it within seconds, long before the stream ends.
        declared = response.headers.get('Content-Length', '')
        if declared.isdigit() and int(declared) > 0:
            _update_manifest(_manifest_path_for(final_path), source_length=int(declared))
        max_bytes = _max_download_mb() * 1024 * 1024
        started = time.monotonic()
        with open(final_path, 'wb') as f:
            total = stream_to_file_capped(response, f, max_bytes, chunk_size=65536)
            f.flush()
            os.fsync(f.fileno())
        logger.info(f"[{slug}:{episode_id}] Progressive download complete: "
                    f"{total / (1024 * 1024):.1f}MB in {time.monotonic() - started:.0f}s")
    except Exception as e:
        logger.warning(f"[{slug}:{episode_id}] Progressive download failed: {e}")
        common.unlink_quiet(os.fspath(final_path))
        error_holder.append(e)
    finally:
        done.set()


class _ParallelTranscriber:
    """All-chunk transcription against the remote Whisper API.

    Each span is sliced and transcribed concurrently (bounded by the pool
    size); the Whisper API serves 8 workers, so an episode's chunks clear in
    a couple of rounds instead of a sequential crawl.
    """

    def __init__(self, transcriber, slug, episode_id, original_path, workers=8):
        import concurrent.futures
        self._transcriber = transcriber
        self._slug = slug
        self._episode_id = episode_id
        self._original_path = original_path
        self._pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers)

    def _slice(self, pos, span_end):
        chunk_path = self._original_path.parent / f'{self._episode_id}-stream-chunk-{int(pos)}.mp3'
        _ffmpeg('-ss', str(pos), '-t', str(span_end - pos), '-i', self._original_path,
                '-vn', '-ac', '1', '-ar', str(STREAM_SAMPLE_RATE),
                '-b:a', '96k', str(chunk_path))
        return chunk_path

    def _run(self, pos, span_end):
        chunk_path = self._slice(pos, span_end)
        try:
            try:
                segments = self._transcriber.transcribe(str(chunk_path)) or []
            except Exception as e:
                # Tunnel/API outage: keep the stream alive on the local model
                # (lower accuracy beats a dead player). A short API timeout so
                # the fallback engages in minutes, not the default 20.
                from transcriber import settings as tsettings
                logger.warning(f"[{self._slug}:{self._episode_id}] Whisper API unavailable "
                               f"({e}); falling back to local transcription for this chunk")
                local_settings = dict(tsettings._get_whisper_settings())
                local_settings['backend'] = 'local'
                local_settings['api_timeout'] = 90
                try:
                    segments = self._transcriber.transcribe(
                        str(chunk_path), whisper_settings=local_settings) or []
                except Exception as e2:
                    logger.error(f"[{self._slug}:{self._episode_id}] Local fallback "
                                 f"transcription failed: {e2}")
                    segments = []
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
        """Queue one span: slice + transcribe (+ local fallback)."""
        return self._pool.submit(self._run, pos, span_end)

    def transcribe_all(self, spans, on_progress=None):
        """Slice + transcribe every (pos, span_end); returns {pos: segments}."""
        futures = {pos: self._pool.submit(self._run, pos, span_end)
                   for pos, span_end in spans}
        results = {}
        total = len(futures)
        for fut in list(futures.values()):
            pos, segments = fut.result()
            results[pos] = segments
            if on_progress:
                on_progress(len(results), total)
        return results

    def submit(self, fn):
        return self._pool.submit(fn)

    def close(self):
        self._pool.shutdown(wait=False, cancel_futures=True)


def _encode_piece(original_path, start, end, dest, bitrate):
    _ffmpeg('-ss', str(start), '-to', str(end), '-i', original_path,
            '-vn', '-map_metadata', '-1', '-ac', '1', '-ar', str(STREAM_SAMPLE_RATE),
            '-b:a', bitrate, '-write_xing', '0', '-write_id3v1', '0',
            '-id3v2_version', '0', dest)


def _clip_segments(segments, start, end):
    """Segments fully inside [start, end): drops lookahead duplicates so the
    persisted transcript covers the episode exactly once."""
    return [dict(s) for s in segments
            if s['start'] >= start - 0.5 and s['end'] <= end + 0.5]


def _publish_stream_cut(storage, db, slug, episode_id, stream_path,
                        original_duration, ad_seconds, ads_removed):
    """Publish the finished stream file as the episode's processed audio."""
    from utils.episode_paths import episode_relative_path
    from utils.time import utc_now_iso
    episode = db.get_episode(slug, episode_id) or {}
    manifest_path = stream_path.with_suffix('.json')
    manifest = _read_manifest(manifest_path)
    next_version = manifest.get('publish_version')
    if not (isinstance(next_version, int) and next_version > 0):
        current_version = episode.get('processed_version')
        next_version = (current_version + 1) if isinstance(current_version, int) \
            and current_version >= 0 else 1
    published_path = storage.get_episode_path(slug, episode_id,
                                              version=next_version)
    published_path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = published_path.with_name(f'{published_path.name}.tmp')
    try:
        with open(stream_path, 'rb') as source, open(temp_path, 'wb') as target:
            shutil.copyfileobj(source, target, 65536)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temp_path, published_path)
    finally:
        try:
            temp_path.unlink()
        except OSError:
            pass
    published_size = published_path.stat().st_size
    declared_size = manifest.get('declared_size')
    if isinstance(declared_size, int) and declared_size > 0 and published_size != declared_size:
        logger.error(f"[{slug}:{episode_id}] Published stream cut is "
                     f"{published_size} bytes, declared {declared_size}")
    else:
        # The published cut is an exact copy of the streamed file; keeping
        # both doubles the storage of every JIT episode. Stream URLs
        # keep working: the audio route serves the published file once the
        # stream file is gone, and open holds close cleanly (the player
        # reconnects with a Range request).
        try:
            freed = stream_path.stat().st_size
            stream_path.unlink()
            logger.info(f"[{slug}:{episode_id}] Streamed file removed after "
                        f"publish ({freed / 1e6:.1f} MB duplicate)")
        except OSError:
            pass
    db.upsert_episode(slug, episode_id,
                      status=EpisodeStatus.PROCESSED.value,
                      processed_at=utc_now_iso(),
                      processed_file=episode_relative_path(episode_id, next_version),
                      processed_version=next_version,
                      processed_size_bytes=published_size,
                      original_duration=round(original_duration) if original_duration else None,
                      new_duration=round((original_duration or 0) - (ad_seconds or 0)) or None,
                      ads_removed=ads_removed,
                      reprocess_mode=None,
                      reprocess_requested_at=None)
    # A manual play can satisfy the episode's pending auto-process row. Close it
    # here like finalize does, or the drainer immediately reruns the full
    # pipeline and publishes a different version under the same enclosure URL.
    try:
        closed = db.close_queue_rows_for_episode(slug, episode_id)
        if closed:
            logger.info(f"[{slug}:{episode_id}] Closed {closed} auto-process "
                        f"queue row(s) after publishing stream cut")
    except Exception as q_err:
        logger.warning(f"[{slug}:{episode_id}] Failed to close auto-process "
                       f"queue rows: {q_err}")
    _update_manifest(manifest_path, published_version=next_version)
    if not db.resolve_keep_original_audio(slug):
        retained = storage.get_original_path(slug, episode_id)
        try:
            if retained.exists():
                os.unlink(retained)
                logger.info(f"[{slug}:{episode_id}] Published stream cut: "
                            f"retained original removed (keep-original off)")
        except OSError as e:
            logger.warning(f"[{slug}:{episode_id}] Could not remove retained "
                           f"original: {e}")
    logger.info(f"[{slug}:{episode_id}] Published stream cut as "
                f"version {next_version} ({published_size} bytes)")


def run_streaming_episode(db, storage, transcriber, detector,
                          slug, episode_id, episode_url, episode_title,
                          podcast_name, episode_description,
                          episode_artwork_url=None, cancel_event=None):
    """Run the chunked streaming pipeline for one claimed episode."""
    out_path, manifest_path = stream_paths(storage, slug, episode_id)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    episode_row = db.get_episode(slug, episode_id) or {}
    with _manifest_lock(manifest_path):
        manifest = _read_manifest(manifest_path)
        published_version = manifest.get('published_version')
        current_version = episode_row.get('processed_version')
        next_publish = manifest.get('publish_version')
        if (isinstance(published_version, int)
                and isinstance(current_version, int)
                and published_version <= current_version
                and not (isinstance(next_publish, int)
                         and next_publish > current_version)):
            for key in ('declared_size', 'publish_version', 'started_at_ts',
                        'published_version', 'duration', 'source_length'):
                manifest.pop(key, None)
        manifest.update(state='fetching', slug=slug, title=episode_title,
                        feed=podcast_name, ready=False, done=False, error=None)
        _write_manifest(manifest_path, manifest)
    if os.path.exists(out_path):
        os.remove(out_path)

    def _check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise ProcessingCancelled()

    from main_app import status_service

    pipeline = None
    detect_pool = None
    duration = None
    declared_size = None
    identity = None
    original_path = None
    bitrate = _tunable(db, 'stream_bitrate') or STREAM_BITRATE_DEFAULT
    try:
        db.upsert_episode(slug, episode_id, status=EpisodeStatus.PROCESSING.value)

        original_path = storage.get_original_path(slug, episode_id)
        original_path.parent.mkdir(parents=True, exist_ok=True)
        chunk_len = max(30.0, float(_tunable(db, 'stream_chunk_seconds')
                                    or CHUNK_SECONDS_DEFAULT))
        first_len = max(10.0, float(_tunable(db, 'stream_first_chunk_seconds') or 0)) \
            if float(_tunable(db, 'stream_first_chunk_seconds') or 0) > 0 else chunk_len
        first_len = min(first_len, chunk_len)
        lookahead = min(LOOKAHEAD_SECONDS, max(0.0, chunk_len / 3.0))
        declared_mode = (_tunable(db, 'stream_download_mode') or 'declared') == 'declared'

        download_done = threading.Event()
        download_error = []
        if episode_url and not original_path.exists():
            status_service.update_job_stage(slug, episode_id, 'downloading', 0)
            threading.Thread(
                target=_download_progressive,
                args=(slug, episode_id, episode_url, original_path,
                      download_done, download_error),
                daemon=True,
            ).start()
        else:
            episode_audio = storage.get_episode_path(slug, episode_id)
            if not original_path.exists():
                if not episode_audio.exists():
                    raise RuntimeError('audio download failed and no local episode audio exists')
                shutil.copyfile(episode_audio, original_path)
            download_done.set()

        while not download_done.is_set():
            if download_error:
                raise RuntimeError(f'audio download failed: {download_error[0]}')
            _check_cancel()
            time.sleep(0.5)
        if download_error:
            raise RuntimeError(f'audio download failed: {download_error[0]}')
        duration = _ffprobe_duration(original_path)
        if not duration or duration <= 1.0:
            raise RuntimeError('episode audio has no measurable duration')

        if declared_mode:
            identity = canonical_identity(
                storage, db, slug, episode_id, episode=episode_row,
                duration_hint=(episode_row.get('rss_duration') or duration),
                source_length=(original_path.stat().st_size
                               if original_path.exists() else None))
            declared_size = identity.get('declared_size')
            if declared_size:
                max_bps = max(8000, int(
                    (declared_size - TAG_RESERVE_BYTES) * 8 / duration * 0.98))
                bitrate = _fit_bitrate(bitrate, max_bps)

        logger.info(f"[{slug}:{episode_id}] Streaming JIT: {duration / 60:.1f}min episode, "
                    f"{chunk_len:.0f}s chunks + {lookahead:.0f}s lookahead, {bitrate}, "
                    f"declared {declared_size or 'chunked'}")

        pipeline = _ParallelTranscriber(transcriber, slug, episode_id, original_path)
        import concurrent.futures
        detect_pool = concurrent.futures.ThreadPoolExecutor(max_workers=4)

        spans = []
        pos = 0.0
        while pos < duration - 1.0:
            span = first_len if pos == 0 else chunk_len
            spans.append((pos, min(pos + span + lookahead, duration),
                          min(pos + span, duration)))
            pos += span

        trans_futs = {pos: pipeline.submit_transcription(pos, span_end)
                      for pos, span_end, _ in spans}

        def _detect_chunk(p, chunk_end, tfut):
            _, segments = tfut.result()
            try:
                result = detector.detect_ads(
                    segments, podcast_name=podcast_name, episode_title=episode_title,
                    slug=slug, episode_id=episode_id,
                    episode_description=episode_description)
                ads = (result or {}).get('ads') or []
            except Exception as e:
                logger.warning(f"[{slug}:{episode_id}] Chunk detection failed: {e}")
                ads = []
            return p, chunk_end, ads, segments

        detect_futs = {}
        for pos, span_end, chunk_end in spans:
            detect_futs[pos] = detect_pool.submit(
                _detect_chunk, pos, chunk_end, trans_futs[pos])

        all_ads = []
        all_segments = []
        ads_removed, ad_seconds = 0, 0.0
        part_index = 0
        for pos, span_end, chunk_end in spans:
            _check_cancel()
            p, chunk_end, ads_in, segments = detect_futs[pos].result()
            all_ads.extend(ads_in)
            all_segments.extend(_clip_segments(segments, pos, chunk_end))

            rel = [(float(a.get('start', 0.0)) - pos, float(a.get('end', 0.0)) - pos)
                   for a in ads_in]
            keeps = plan_keeps(rel, chunk_end - pos)
            emitted = 0.0
            for a, b in keeps:
                part_path = original_path.parent / f'{episode_id}-stream-part-{part_index}.mp3'
                part_index += 1
                _encode_piece(original_path, pos + a, pos + b, str(part_path), bitrate)
                with open(out_path, 'ab') as f, open(part_path, 'rb') as part:
                    shutil.copyfileobj(part, f, 65536)
                os.remove(str(part_path))
                emitted += b - a
            chunk_ads = sum(1 for a in ads_in
                            if (a.get('end', 0.0) - a.get('start', 0.0)) >= MIN_CUT_SECONDS)
            ads_removed += chunk_ads
            ad_seconds += (chunk_end - pos) - emitted
            _update_manifest(manifest_path, state='streaming',
                             output_seconds=round(chunk_end, 1),
                             ads_removed=ads_removed, ads_seconds=round(ad_seconds, 1),
                             ready=True)
            if duration is not None:
                status_service.update_job_stage(
                    slug, episode_id, 'transcribing', round(chunk_end / duration * 100, 1))
            logger.info(f"[{slug}:{episode_id}] Streaming JIT chunk "
                        f"{pos:.0f}s-{chunk_end:.0f}s: "
                        f"{chunk_ads} ad segment(s), {emitted:.0f}s audio emitted")

        detect_pool.shutdown(wait=False, cancel_futures=True)
        detect_pool = None

        storage.save_original_segments(slug, episode_id, all_segments)
        storage.save_transcript(slug, episode_id,
                                '\n'.join(s.get('text', '') for s in all_segments))
        db.save_episode_details(slug, episode_id, ad_markers=all_ads)
        if declared_size:
            pad_stream_file(out_path, declared_size)
        _update_manifest(manifest_path, state='done', done=True,
                         ads_removed=ads_removed, ads_seconds=round(ad_seconds, 1))

        if os.environ.get('MINUSPOD_JIT_RECUT', '0') == '1':
            episode_data = db.get_episode(slug, episode_id) or {}
            podcast_row = db.get_podcast_by_slug(slug)
            from api.episodes.runs import _queue_recut
            _queue_recut(db, slug, episode_id, episode_data, podcast_row, bulk=False)
        else:
            _publish_stream_cut(storage, db, slug, episode_id, out_path,
                                duration, ad_seconds, ads_removed)
        status_service.complete_job(slug, episode_id)
        logger.info(f"[{slug}:{episode_id}] Streaming JIT complete: "
                    f"{len(all_ads)} ad marker(s)")
    except ProcessingCancelled:
        logger.info(f"[{slug}:{episode_id}] Streaming JIT cancelled")
        _update_manifest(manifest_path, state='cancelled', error='cancelled')
        raise
    except Exception as e:
        logger.error(f"[{slug}:{episode_id}] Streaming JIT failed: {e}")
        fallback_ok = False
        if (declared_size and duration and original_path is not None
                and original_path.exists()):
            try:
                fallback_path = original_path.parent / f'{episode_id}-stream-fallback.mp3'
                _encode_piece(original_path, 0, duration, str(fallback_path), bitrate)
                os.replace(fallback_path, out_path)
                pad_stream_file(out_path, declared_size)
                _update_manifest(manifest_path, state='degraded', done=True, ready=True,
                                 error=None, degraded_error=str(e)[:300],
                                 output_seconds=round(duration, 1))
                _publish_stream_cut(storage, db, slug, episode_id, out_path,
                                    duration, 0.0, 0)
                db.upsert_episode(slug, episode_id, detection_degraded=1)
                status_service.complete_job(slug, episode_id)
                fallback_ok = True
                logger.warning(f"[{slug}:{episode_id}] Streaming JIT published an "
                               f"uncut fallback after failure")
            except Exception as fallback_error:
                logger.error(f"[{slug}:{episode_id}] Streaming JIT fallback failed: "
                             f"{fallback_error}")
        if not fallback_ok:
            _update_manifest(manifest_path, state='error', error=str(e)[:300])
            raise
    finally:
        if detect_pool is not None:
            detect_pool.shutdown(wait=False, cancel_futures=True)
        if pipeline is not None:
            pipeline.close()

def stream_pending(storage, db, slug, episode_id) -> bool:
    """Whether a streaming run is active or queued for this episode.

    Gates the hold-open serving path: episodes destined for the classic
    pipeline keep the classic refusal semantics.
    """
    episode = db.get_episode(slug, episode_id) or {}
    if episode.get('reprocess_mode') == 'streaming':
        return True
    _, manifest_path = stream_paths(storage, slug, episode_id)
    manifest = _read_manifest(manifest_path)
    return bool(manifest) and not manifest.get('done') and not manifest.get('error')


def stream_hold_generator(storage, db, slug, episode_id, start=0, end=None,
                          declared_size=None):
    """Tail the streamed cut file between ``start`` and ``end`` inclusive."""
    if end is None and isinstance(declared_size, int) and declared_size > 0:
        end = declared_size - 1
    out_path, manifest_path = stream_paths(storage, slug, episode_id)
    off = start
    error_since = None
    while True:
        try:
            manifest = _read_manifest(manifest_path)
            if manifest.get('error') and not manifest.get('done'):
                try:
                    failed_size = os.path.getsize(out_path)
                except OSError:
                    failed_size = 0
                if failed_size <= off and off == start:
                    return
                if error_since is None:
                    error_since = time.monotonic()
                elif time.monotonic() - error_since > 30:
                    return
                time.sleep(1)
                continue
            error_since = None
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
                            yield data
            if end is not None and off > end:
                return
            if manifest.get('done'):
                if end is None:
                    if off >= size:
                        return
                elif size <= off:
                    return
        except GeneratorExit:
            raise
        except Exception:
            logger.exception("[%s:%s] Stream hold generator failed", slug, episode_id)
            return
        time.sleep(0.4)

def list_streams(db, storage):
    """All streaming runs (active and completed) for the Streaming tab.

    Scans episode dirs for stream manifests and merges live episode rows.
    """
    out = []
    data_root = storage.data_dir
    for manifest_path in sorted(data_root.glob('podcasts/*/episodes/*-stream.json')):
        manifest = _read_manifest(manifest_path)
        eid = manifest_path.name[:-len('-stream.json')]
        slug = manifest_path.parent.parent.name
        episode = db.get_episode(slug, eid) or {}
        out.append({
            'episodeId': eid,
            'slug': slug,
            'title': manifest.get('title') or episode.get('title') or eid,
            'feed': manifest.get('feed') or slug,
            'state': manifest.get('state', 'unknown'),
            'duration': manifest.get('duration'),
            'outputSeconds': manifest.get('output_seconds'),
            'inputPos': manifest.get('input_pos'),
            'adsRemoved': manifest.get('ads_removed'),
            'adsSeconds': manifest.get('ads_seconds'),
            'error': manifest.get('error'),
        })
    return out
