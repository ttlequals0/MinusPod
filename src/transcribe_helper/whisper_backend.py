"""faster-whisper backend that runs inside the transcription helper process."""
import gc
import importlib
import logging

from config import WHISPER_COMPUTE_TYPE_FALLBACK_CHAIN
from transcribe_helper.protocol import LOAD_OOM_MESSAGE, BackendError, Cancelled

logger = logging.getLogger('transcribe_helper.whisper')


def _raise_if_load_oom(err: Exception) -> None:
    if 'out of memory' in str(err).lower():
        # Worded without the OOM terms so string classifiers do not read it as permanent.
        raise BackendError('oom', LOAD_OOM_MESSAGE) from err


class WhisperBackend:
    def __init__(self, ctranslate2=None, whisper_model=None, pipeline_cls=None):
        self._ctranslate2 = ctranslate2
        self._whisper_model = whisper_model
        self._pipeline_cls = pipeline_cls
        self._model = None
        self._pipeline = None

    def _resolve_libraries(self) -> None:
        if self._ctranslate2 is None:
            self._ctranslate2 = importlib.import_module('ctranslate2')
        if self._whisper_model is None:
            self._whisper_model = importlib.import_module('faster_whisper').WhisperModel
        if self._pipeline_cls is None:
            self._pipeline_cls = importlib.import_module('faster_whisper').BatchedInferencePipeline

    def _create_base_model(self, model_size, device, compute_type, cpu_threads=0):
        """Load the base model, retrying float16 failures down the compute-type chain."""
        # Only CPU loads take cpu_threads; 0 leaves the engine default untouched.
        extra = {'cpu_threads': cpu_threads} if device == 'cpu' and cpu_threads > 0 else {}
        try:
            return self._whisper_model(model_size, device=device, compute_type=compute_type, **extra), compute_type
        except Exception as init_err:
            if device == 'cuda' and compute_type == 'float16':
                last_err = init_err
                for fallback in WHISPER_COMPUTE_TYPE_FALLBACK_CHAIN:
                    logger.warning(
                        f"Whisper float16 init failed on CUDA: {last_err}; retrying with {fallback}")
                    gc.collect()
                    try:
                        return self._whisper_model(model_size, device=device, compute_type=fallback), fallback
                    except Exception as retry_err:
                        last_err = retry_err
                _raise_if_load_oom(last_err)
                # Keep the original float16 failure as __cause__ so the root cause stays visible.
                raise last_err from init_err
            if device == 'cuda':
                _raise_if_load_oom(init_err)
            raise

    def load(self, req: dict) -> dict:
        try:
            self._resolve_libraries()
        except (ImportError, OSError) as exc:
            raise BackendError('unavailable', str(exc), type(exc).__name__) from exc
        try:
            return self._load(req)
        except BackendError:
            raise
        except Exception as exc:
            # Original text stays intact: callers classify errors by substring.
            raise BackendError('other', str(exc), type(exc).__name__) from exc

    def _load(self, req: dict) -> dict:
        model_size = req['model']
        device = req['device']
        configured_compute_type = req['compute_type']
        cpu_threads = req.get('cpu_threads', 0)
        device_auto = req.get('device_auto', False)
        fallback_cpu_threads = req.get('fallback_cpu_threads', 0)
        fallback = None

        if device == 'cuda':
            cuda_device_count = self._ctranslate2.get_cuda_device_count()
            if cuda_device_count > 0:
                logger.info(f"CUDA available: {cuda_device_count} device(s) detected")
                auto_compute_type = 'float16'
            else:
                logger.warning("CUDA requested but not available, falling back to CPU")
                device = 'cpu'
                cpu_threads = fallback_cpu_threads
                fallback = {'from': 'cuda', 'reason': 'no_cuda_device'}
                auto_compute_type = 'int8'
        else:
            auto_compute_type = 'int8'

        compute_type = auto_compute_type if configured_compute_type == 'auto' else configured_compute_type
        logger.info(f"Initializing Whisper model: {model_size} on {device} with {compute_type}")

        try:
            self._model, compute_type = self._create_base_model(model_size, device, compute_type, cpu_threads)
        except Exception as load_err:
            if device != 'cuda' or not device_auto:
                raise
            logger.warning(f"Device auto: the CUDA load failed ({load_err}); using the CPU")
            device = 'cpu'
            fallback = {'from': 'cuda', 'reason': 'cuda_load_failed'}
            compute_type = ('int8' if configured_compute_type in ('auto', 'float16', 'int8_float16')
                            else configured_compute_type)
            try:
                self._model, compute_type = self._create_base_model(
                    model_size, device, compute_type, fallback_cpu_threads)
            except Exception as cpu_err:
                # The parent must know the CUDA failure happened even though the CPU retry failed too.
                raise BackendError('other', str(cpu_err), type(cpu_err).__name__,
                                   auto_cuda_failed=True) from cpu_err

        self._pipeline = self._pipeline_cls(self._model)
        logger.info(f"Whisper model '{model_size}' and batched pipeline initialized "
                    f"(device={device}, compute_type={compute_type})")
        return {'device': device, 'compute_type': compute_type, 'fallback': fallback, 'providers': None}

    def decode(self, req: dict, emit, cancelled) -> None:
        target = self._pipeline if req['mode'] == 'whisper_batched' else self._model
        kwargs = dict(req.get('options') or {})
        if req.get('language') is not None:
            kwargs = {'language': req['language'], **kwargs}
        segments, info = target.transcribe(req['audio_path'], **kwargs)
        try:
            prob = info.language_probability
            # float() because faster-whisper can yield numpy scalars that json cannot encode.
            emit({'ev': 'info', 'language': info.language,
                  'language_probability': None if prob is None else float(prob)})
            for seg in segments:
                if cancelled():
                    raise Cancelled()
                words = [{'word': w.word, 'start': float(w.start), 'end': float(w.end)}
                         for w in (seg.words or [])]
                emit({'ev': 'segment', 'start': float(seg.start), 'end': float(seg.end),
                      'text': seg.text, 'words': words})
        finally:
            close = getattr(segments, 'close', None)
            if close:
                close()
        emit({'ev': 'done'})

    def close(self) -> None:
        self._pipeline = None
        self._model = None
        gc.collect()
