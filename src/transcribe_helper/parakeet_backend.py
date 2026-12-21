"""Parakeet backend for the transcription helper: loads onnx-asr and decodes WAV windows."""
import fcntl
import importlib
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from config import PARAKEET_MODEL_NAME, PARAKEET_OVERLAP_S, PARAKEET_WINDOW_S
from parakeet_transcriber import (
    _ENGLISH, _decode_window, _decode_workers, _flock, _merge_windows, _model_file_error,
    drop_non_latin_words, group_segments, plan_windows, read_wav_float32,
)
from transcribe_helper import protocol

logger = logging.getLogger('podcast.parakeet')


def _warn_on_cpu_fallback(model, device):
    """Warn when a cuda load runs on the CPU provider; severity 3 hides ORT's own fallback warning."""
    if device != 'cuda':
        return
    try:
        providers = model.asr._encoder.get_providers()
        if 'CUDAExecutionProvider' not in providers:
            logger.warning("Parakeet is running on %s, not CUDAExecutionProvider; transcription will be slow",
                           ", ".join(providers))
    except Exception as e:
        logger.debug("Could not read the Parakeet execution providers: %s", e)


def _encoder_providers(model):
    try:
        providers = model.asr._encoder.get_providers()
    except Exception:
        return None
    if isinstance(providers, list) and all(isinstance(p, str) for p in providers):
        return providers
    return None


def decode_windows(model, wav_path, language, workers, device, cancelled, on_window):
    """Transcribe a preprocessed WAV into segments; workers is the CPU window concurrency."""
    samples, rate = read_wav_float32(wav_path)
    total_s = len(samples) / rate
    plan = plan_windows(total_s, PARAKEET_WINDOW_S, PARAKEET_OVERLAP_S)
    workers = min(_decode_workers(workers, device), len(plan))
    done_s = 0.0
    report_lock = threading.Lock()

    def decode_one(window):
        nonlocal done_s
        if cancelled():
            raise protocol.Cancelled()
        result = _decode_window(model, samples, rate, window)
        with report_lock:
            done_s = max(done_s, window[1])
            on_window(done_s, total_s)
        return result

    if workers > 1:
        # Threads share one ONNX model (encoder and decoder sessions); map keeps window order for the merge.
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='parakeet-window') as pool:
            decoded = list(pool.map(decode_one, plan))
    else:
        decoded = [decode_one(window) for window in plan]
    words = _merge_windows(decoded)
    if language in _ENGLISH:
        words, dropped = drop_non_latin_words(words)
        if dropped:
            logger.info("Parakeet dropped %d non-Latin words", dropped)
    return group_segments(words)


class ParakeetBackend:
    def __init__(self, onnx_asr=None, onnxruntime=None):
        self._onnx_asr = onnx_asr
        self._onnxruntime = onnxruntime
        self._model = None

    def load(self, req):
        device, model_dir, quantization = req['device'], req['model_dir'], req['quantization']
        try:
            onnx_asr = self._onnx_asr or importlib.import_module('onnx_asr')
            onnxruntime = self._onnxruntime or importlib.import_module('onnxruntime')
            if device == 'cuda':
                if hasattr(onnxruntime, 'preload_dlls'):
                    onnxruntime.preload_dlls()
                providers = ['CUDAExecutionProvider', 'CPUExecutionProvider']
            else:
                providers = ['CPUExecutionProvider']
            # ERROR keeps real failures, drops session warnings; the import-time discovery line stays.
            if hasattr(onnxruntime, 'set_default_logger_severity'):
                onnxruntime.set_default_logger_severity(3)
        except Exception as e:
            raise protocol.BackendError('load', str(e), exc_type=type(e).__name__) from e
        try:
            # Shared lock: an update swaps the directory only while no process is reading it.
            with _flock(model_dir, '.lock', fcntl.LOCK_SH):
                model = onnx_asr.load_model(
                    PARAKEET_MODEL_NAME, path=model_dir, quantization=quantization,
                    providers=providers).with_timestamps()
            _warn_on_cpu_fallback(model, device)
        except Exception as e:
            # Only a failure of the model load itself says the recorded files are bad.
            raise protocol.BackendError(
                'load', str(e), exc_type=type(e).__name__, model_file_error=_model_file_error(e)) from e
        logger.info("Loaded Parakeet %s on %s (quantization=%s, providers=%s)",
                    PARAKEET_MODEL_NAME, device, quantization or 'fp32', providers)
        self._model = model
        return {'device': device, 'compute_type': quantization, 'fallback': None,
                'providers': _encoder_providers(model)}

    def decode(self, req, emit, cancelled):
        options = req['options']

        def on_window(done_s, total_s):
            emit({'ev': 'progress', 'done_s': float(done_s), 'total_s': float(total_s)})

        segments = decode_windows(self._model, req['audio_path'], req.get('language'),
                                  options['workers'], options['device'], cancelled, on_window)
        emit({'ev': 'result', 'segments': segments})

    def close(self):
        self._model = None
