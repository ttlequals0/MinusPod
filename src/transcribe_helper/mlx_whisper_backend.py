"""MLX Whisper backend for the transcription helper: runs mlx-whisper on the Apple GPU."""
import gc
import importlib
import logging
import os
import threading

import numpy

from transcribe_helper import protocol

logger = logging.getLogger('transcribe_helper.mlx_whisper')

# 16 kHz of silence: loads the weights and proves Metal works at load time.
_WARMUP_SAMPLES = 16000
# Values huggingface_hub reads as offline mode.
_TRUTHY = ('1', 'ON', 'YES', 'TRUE')


def convert_segments(result: dict) -> list[dict]:
    """mlx-whisper result to the segment dicts the pipeline expects (start, end, text, words)."""
    segments = []
    for seg in result.get('segments') or []:
        words = [{'word': w['word'], 'start': float(w['start']), 'end': float(w['end'])}
                 for w in seg.get('words') or []
                 if w.get('start') is not None and w.get('end') is not None]
        segments.append({'start': float(seg['start']), 'end': float(seg['end']),
                         'text': (seg.get('text') or '').strip(), 'words': words})
    return segments


def snapshot_path(hub, repo: str) -> str:
    """The cached snapshot, downloading only when it is absent; the local path skips mlx-whisper's own download."""
    try:
        return hub.snapshot_download(repo_id=repo, local_files_only=True)
    except importlib.import_module('huggingface_hub.errors').LocalEntryNotFoundError:
        if os.environ.get('HF_HUB_OFFLINE', '').upper() in _TRUTHY:
            raise
        # Progress bars on stderr reach the server log as warnings.
        importlib.import_module('huggingface_hub.utils').disable_progress_bars()
        return hub.snapshot_download(repo_id=repo)


class MlxWhisperBackend:
    def __init__(self, mlx_whisper=None, hub=None, mx=None):
        self._mlx_whisper = mlx_whisper
        self._hub = hub
        self._mx = mx
        self._path = None
        # One decode at a time: concurrent MLX graphs on one GPU only fight over memory.
        self._decode_lock = threading.Lock()

    def load(self, req):
        try:
            mlx_whisper = self._mlx_whisper or importlib.import_module('mlx_whisper')
            hub = self._hub or importlib.import_module('huggingface_hub')
            self._mx = self._mx or importlib.import_module('mlx.core')
        except (ImportError, OSError) as e:
            raise protocol.BackendError('unavailable', str(e), type(e).__name__) from e
        try:
            path = snapshot_path(hub, req['repo'])
            mlx_whisper.transcribe(numpy.zeros(_WARMUP_SAMPLES, dtype=numpy.float32),
                                   path_or_hf_repo=path, verbose=None, word_timestamps=True)
        except Exception as e:
            raise protocol.BackendError('load', str(e), exc_type=type(e).__name__) from e
        self._mlx_whisper = mlx_whisper
        self._path = path
        logger.info("Loaded MLX Whisper %s from %s", req['model'], req['repo'])
        return {'device': 'gpu', 'compute_type': None, 'fallback': None, 'providers': None}

    def decode(self, req, emit, cancelled):
        with self._decode_lock:
            if cancelled():
                raise protocol.Cancelled()
            result = self._mlx_whisper.transcribe(
                req['audio_path'], path_or_hf_repo=self._path, word_timestamps=True,
                language=req.get('language'), verbose=None)
            if cancelled():
                raise protocol.Cancelled()
        emit({'ev': 'result', 'segments': convert_segments(result), 'language': result.get('language')})

    def close(self):
        self._mlx_whisper = None
        self._path = None
        gc.collect()
        clear = getattr(self._mx, 'clear_cache', None)
        if clear is not None:
            clear()
