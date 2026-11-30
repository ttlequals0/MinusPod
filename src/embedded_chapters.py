"""Embedded (ID3v2 CHAP) chapter handling.

Two directions, one file:

- Remap onto the post-cut timeline (issue #500): ffmpeg copies chapters from the input by default,
  so a processed file kept its original timestamps although the ads between them were cut.
  remove_ads probes the input's chapters, remaps them with the applied cuts, and feeds the list
  back into the same ffmpeg invocation as an ffmetadata input.
- Embed generated chapters (issue #523): players like Castro ignore the podcast:chapters JSON and
  only read chapters embedded in the file, so generated chapters are also written into the served MP3.
"""
import json
import logging
import os
import subprocess
import tempfile

from config import FFMPEG_LONG_TIMEOUT, FFPROBE_TIMEOUT
from id3_chapters import (
    ChapterTagError, chapter_frames, chapters_from_tag, merge_chapter_frames, read_tag, remap_tag,
    set_chapters, validate_for_write, write_tag,
)
from utils.audio import get_audio_duration
from utils.subprocess_registry import tracked_run
from utils.ffmpeg_run import SAFE_MEDIA_INPUT_ARGS, SAFE_MEDIA_PROBE_ARGS
from utils.time import adjust_timestamp, span_inside_any_cut

logger = logging.getLogger(__name__)

# Remapped chapters shorter than this are artifacts of a cut collapsing two
# boundaries onto (nearly) the same instant; a sub-second chapter carries no
# usable content.
MIN_CHAPTER_SECONDS = 1.0


def probe_chapters(audio_path: str) -> list[dict] | None:
    """Read embedded chapters via ffprobe.

    Returns [] when the file definitively has no chapters and None when the probe itself failed.
    Callers must not strip chapters on None: a transient ffprobe failure would silently destroy them,
    while ffmpeg's default passthrough keeps them (stale but recoverable).
    """
    try:
        tag = source_chapter_tag(audio_path, False)
        if tag is not None:
            return chapters_from_tag(tag)
    except OSError:
        pass
    cmd = [
        'ffprobe', *SAFE_MEDIA_PROBE_ARGS, '-v', 'quiet', '-show_chapters', '-of', 'json', audio_path,
    ]
    try:
        result = tracked_run(cmd, capture_output=True, timeout=FFPROBE_TIMEOUT)
        if result.returncode != 0:
            logger.warning(
                f"ffprobe chapter read failed (exit {result.returncode}) for "
                f"{audio_path}; keeping ffmpeg chapter passthrough")
            return None
        chapters = json.loads(result.stdout.decode('utf-8', errors='replace')).get('chapters', [])
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        logger.warning(f"ffprobe chapter read failed for {audio_path}: {e}")
        return None
    parsed = parse_chapters(chapters)
    if parsed:
        try:
            tag = source_chapter_tag(audio_path, True)
            if tag is not None:
                return chapters_from_tag(tag)
        except OSError as error:
            logger.warning('Publisher chapter read failed: %s', error)
            return None
    return parsed


def source_chapter_tag(audio_path, detected):
    try:
        with open(audio_path, 'rb') as source:
            header = source.read(10)
    except FileNotFoundError:
        return None
    if not header.startswith(b'ID3'):
        return None
    if len(header) >= 4 and header[3] not in (3, 4) and not detected:
        return None
    tag = read_tag(audio_path, chapters_only=not bool(detected))
    if tag is None:
        return None
    if not chapter_frames(tag)[0]:
        return None
    validate_for_write(tag)
    return tag


# ID3 version for chapters MinusPod writes itself. ffmpeg 8 writes ID3v2.4 CHAP and CTOC sizes as plain
# 32-bit integers where the spec wants synchsafe ones, and its reader takes CHAP subframe sizes as plain
# integers (fixed in FFmpeg e828b52165). The encodings differ from 128 bytes up, so a long chapter title
# or a large table of contents breaks in one kind of reader or the other. ID3v2.3 sizes are plain
# integers throughout, which every reader agrees on.
WRITTEN_CHAPTER_TAG_VERSION = 3


def id3_version_args(source_tag, writes_chapters):
    """ffmpeg -id3v2_version arguments: the publisher tag's version when its frames are restored after
    the write, ID3v2.3 when ffmpeg writes chapters itself, and ffmpeg's default otherwise."""
    if source_tag is not None:
        return ['-id3v2_version', str(source_tag.version)]
    if writes_chapters:
        return ['-id3v2_version', str(WRITTEN_CHAPTER_TAG_VERSION)]
    return []


def restore_chapter_tag(audio_path, tag, cuts, replacement_duration, duration):
    if tag is None:
        return
    # A malformed chapter tag must not fail the episode; keep ffmpeg's chapters.
    try:
        restored = remap_tag(tag, cuts, replacement_duration, duration)
        write_tag(audio_path, merge_chapter_frames(read_tag(audio_path), restored))
    except ChapterTagError as e:
        logger.warning("Chapter tag not restored: %s", e)


def parse_chapters(chapters: list[dict]) -> list[dict]:
    """Chapters from ffprobe's chapter entries as start/end/title dicts, skipping malformed ones."""
    out = []
    for ch in chapters:
        try:
            out.append({
                'start': float(ch['start_time']),
                'end': float(ch['end_time']),
                'title': (ch.get('tags') or {}).get('title', ''),
            })
        except (KeyError, TypeError, ValueError):
            continue
    return out


def remap_chapters(chapters: list[dict], cuts: list[dict], *,
                   replacement_duration: float, new_duration: float) -> list[dict]:
    """Project chapters onto the post-cut timeline.

    Chapters entirely inside a cut are dropped. Survivors shift back by the removed time, compensated
    for the replacement audio inserted per cut. Ends are rebuilt as a chain so the result is
    contiguous, and degenerate slivers are dropped.
    """
    kept = []
    for ch in sorted(chapters, key=lambda c: c['start']):
        if span_inside_any_cut(ch['start'], ch['end'], cuts):
            continue
        kept.append({
            **ch,
            'start': adjust_timestamp(ch['start'], cuts, replacement_duration),
            'title': ch['title'],
        })

    # Drop slivers first, then chain ends over the survivors so the result
    # stays contiguous (a dropped sliver's span folds into its predecessor).
    survivors = [
        ch for i, ch in enumerate(kept)
        if (kept[i + 1]['start'] if i + 1 < len(kept) else new_duration) - ch['start'] >= MIN_CHAPTER_SECONDS
    ]
    return [
        {**ch, 'end': survivors[i + 1]['start'] if i + 1 < len(survivors) else new_duration}
        for i, ch in enumerate(survivors)
    ]


def _escape(value: str) -> str:
    """ffmetadata escaping: backslash first, then the metacharacters."""
    for char in ('\\', '=', ';', '#', '\n'):
        value = value.replace(char, '\\' + char)
    return value


def chapters_to_spans(chapters: list[dict], duration: float) -> list[dict]:
    """Podcasting 2.0 chapter list -> contiguous start/end/title spans.

    The JSON only carries start times but CHAP frames need ends, so each chapter ends where the next
    begins and the last at the file duration. Chapters at or past the duration are dropped.
    """
    starts = sorted((
        (float(ch.get('startTime', 0)), ch)
        for ch in chapters
    ), key=lambda item: item[0])
    starts = [(s, t) for s, t in starts if s < duration]
    # starts[1:] is empty both when starts has 0 and when it has 1 element,
    # so the +[duration] tail must be skipped for the empty case or ends
    # ends up with a dangling entry starts doesn't have.
    ends = ([s for s, _ in starts[1:]] + [duration]) if starts else []
    return [
        {**{key: value for key, value in ch.items() if key != 'startTime'},
         'start': s, 'end': e, 'title': ch.get('title', '')}
        for (s, ch), e in zip(starts, ends, strict=True)
    ]


def embed_chapters(audio_path: str, chapters: list[dict],
                   duration: float | None = None) -> bool:
    """Write generated chapters into an MP3 as ID3v2 CHAP/CTOC frames.

    Stream-copy remux with an ffmetadata side input (as the cut path does for remapped chapters),
    replacing any chapters already in the file so the embedded set matches the podcast:chapters JSON.
    Callers pair this with save_chapters_json; the recut path remaps the stored JSON arithmetically and
    re-embeds it, so the cut step's remapped source chapters survive only when no chapters JSON exists.

    The rewrite goes to a per-call temp file (unique name, so concurrent calls cannot corrupt each
    other) and moves into place with os.replace, so a download never sees a half-written file. The temp
    name avoids the ``-v*.mp3`` episode-version glob (src/storage.py) so a crash mid-embed cannot leave
    a stray file that cleanup mistakes for a version. On the regenerate-chapters path this rewrites the
    served MP3 in place; os.replace changes file identity so conditional clients refetch, but a ranged
    download resuming across the swap with no If-Range validator can stitch mismatched bytes
    (acceptable for a manual, infrequent action).

    duration is the file's duration in seconds if the caller knows it, else probed. An empty chapter
    list means "remove every chapter frame", so a rebuild with nothing can clear stale frames; a
    non-empty list whose entries are all unusable stays a failure.

    Returns True on success; failures leave the original file untouched.
    """
    if not duration:
        duration = get_audio_duration(audio_path)
    if not duration:
        logger.warning(f"Chapter embed skipped: no duration for {audio_path}")
        return False
    spans = chapters_to_spans(chapters, duration)
    if not spans and chapters:
        logger.warning(f"Chapter embed skipped: no usable chapters for {audio_path}")
        return False

    preserved_tag = None
    if any(ch.get('_id3_id') for ch in spans):
        preserved_tag = read_tag(audio_path)
        if preserved_tag is None:
            raise ChapterTagError('Publisher chapter metadata is unavailable')
        preserved_tag = set_chapters(preserved_tag, spans)
        validate_for_write(preserved_tag)

    audio_dir = os.path.dirname(audio_path)
    base = os.path.basename(audio_path)
    # Temp files share the audio's directory (same filesystem -> atomic
    # os.replace) but use unique, non-.mp3 suffixes so they neither collide
    # between concurrent calls nor match the episode-version glob.
    meta_fd, meta_path = tempfile.mkstemp(dir=audio_dir, prefix=f'.{base}.', suffix='.ffmeta')
    tmp_fd, tmp_path = tempfile.mkstemp(dir=audio_dir, prefix=f'.{base}.', suffix='.embedtmp')
    os.close(tmp_fd)
    try:
        with os.fdopen(meta_fd, 'w', encoding='utf-8') as f:
            f.write(render_ffmetadata(spans))
        cmd = [
            'ffmpeg', *SAFE_MEDIA_INPUT_ARGS, '-y',
            '-i', audio_path,
            '-f', 'ffmetadata', '-i', meta_path,
            # -1 drops every chapter frame: an empty set is "remove them all".
            '-map', '0', '-map_metadata', '0',
            '-map_chapters', '1' if spans else '-1',
            '-c', 'copy', '-f', 'mp3',
        ]
        cmd += id3_version_args(preserved_tag, bool(spans))
        cmd.append(tmp_path)
        result = tracked_run(cmd, capture_output=True, timeout=FFMPEG_LONG_TIMEOUT)
        if result.returncode != 0:
            stderr = result.stderr.decode('utf-8', errors='replace')[-500:]
            logger.warning(f"Chapter embed failed for {audio_path}: {stderr}")
            return False
        if preserved_tag is not None:
            write_tag(tmp_path, merge_chapter_frames(read_tag(tmp_path), preserved_tag))
        os.replace(tmp_path, audio_path)
        logger.info(f"Embedded {len(spans)} chapters into {audio_path}" if spans
                    else f"Removed all embedded chapters from {audio_path}")
        return True
    except (OSError, subprocess.SubprocessError) as e:
        logger.warning(f"Chapter embed failed for {audio_path}: {e}")
        return False
    finally:
        for path in (meta_path, tmp_path):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass


def render_ffmetadata(chapters: list[dict]) -> str:
    lines = [';FFMETADATA1']
    for ch in chapters:
        lines += [
            '[CHAPTER]',
            'TIMEBASE=1/1000',
            f"START={int(round(ch['start'] * 1000))}",
            f"END={int(round(ch['end'] * 1000))}",
            f"title={_escape(ch['title'])}",
        ]
    return '\n'.join(lines) + '\n'
