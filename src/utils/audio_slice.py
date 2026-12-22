"""Encode a span of an audio file as mp3 bytes with ffmpeg."""
import os
import tempfile

from config import FFMPEG_SHORT_TIMEOUT
from utils.ffmpeg_run import SAFE_MEDIA_INPUT_ARGS
from utils.subprocess_registry import tracked_run

PREVIEW_ENCODE_ARGS = ('-q:a', '4')


def slice_to_mp3(path, start, end, encode_args=PREVIEW_ENCODE_ARGS):
    """Encode [start, end] of an audio file as mp3 bytes; the temp file never outlives the call."""
    fd, tmp_path = tempfile.mkstemp(suffix='.mp3')
    os.close(fd)
    try:
        tracked_run(
            ['ffmpeg', *SAFE_MEDIA_INPUT_ARGS, '-y', '-v', 'error',
             '-ss', f'{start:.3f}', '-i', str(path), '-t', f'{end - start:.3f}',
             '-vn', '-c:a', 'libmp3lame', *encode_args, '-f', 'mp3', tmp_path],
            capture_output=True, timeout=FFMPEG_SHORT_TIMEOUT, check=True)
        with open(tmp_path, 'rb') as f:
            data = f.read()
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
    if not data:
        raise RuntimeError('ffmpeg produced no audio')
    return data
