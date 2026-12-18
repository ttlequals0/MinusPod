"""MLX Whisper backend (Apple silicon GPU): availability, model mapping and the parent-side handle on the helper."""
import importlib.util
import logging
import threading

from config import MLX_WHISPER_MODEL_REPOS, MLX_WHISPER_PACKAGES
from utils.errors import ModelLoadError
from utils.reload_flag import ReloadFlagMixin

logger = logging.getLogger('podcast.mlx_whisper')

BACKEND = 'mlx-whisper'


def mlx_available() -> bool:
    """True when mlx_whisper is importable, which implies an Apple silicon install."""
    try:
        return all(importlib.util.find_spec(name) is not None for name in MLX_WHISPER_PACKAGES)
    except (ImportError, ValueError):
        return False


def mlx_unavailable_message() -> str:
    return ("MLX Whisper needs the mlx-whisper package, which is not installed (Apple silicon Macs only); "
            "install it or set WHISPER_BACKEND=local, parakeet or openai-api")


def model_repo(model: str | None) -> str:
    """The mlx-community repo for a WHISPER_MODEL value; ModelLoadError naming the supported ones otherwise."""
    repo = MLX_WHISPER_MODEL_REPOS.get((model or '').strip())
    if repo is None:
        raise ModelLoadError(
            f"MLX Whisper does not support the model {model!r}; supported: {', '.join(MLX_WHISPER_MODEL_REPOS)}")
    return repo


def _helper_client():
    # A top-level import is a cycle (transcriber imports this module).
    from transcriber import helper
    return helper.get_client()


def _hold_cancellable(lock):
    # Function-level for the same reason as _helper_client.
    from transcriber import helper
    return helper.hold_cancellable(lock)


class MlxWhisperModelSingleton(ReloadFlagMixin):
    """Parent-side handle on the MLX Whisper model held by the transcription helper."""
    _lock = threading.Lock()
    _flag_lock = threading.Lock()
    _needs_reload = False
    _reload_marks = 0

    @classmethod
    def get_instance(cls, model: str):
        """Load model in the helper when it is not already held; returns its LoadedInfo."""
        repo = model_repo(model)
        with _hold_cancellable(cls._lock):
            force = cls._take_reload()
            return _helper_client().ensure_loaded(BACKEND, {'model': model}, {'repo': repo}, force=force)

    @classmethod
    def unload_model(cls) -> bool:
        """Retire the helper holding the MLX model once its decodes end; False if it could not."""
        client = _helper_client()
        marks = cls._marks_so_far()
        unloaded = False
        if client.is_loaded(BACKEND):
            if not client.terminate():
                # A load is in flight and produces a fresh model; this unload does nothing.
                return False
            unloaded = True
        cls._clear_reload_unless_marked(marks)
        return unloaded

    @classmethod
    def is_loaded(cls) -> bool:
        return _helper_client().is_loaded(BACKEND)

    @classmethod
    def mark_for_reload(cls):
        cls._mark_reload()


def decode(wav_path: str, language: str | None, model: str) -> tuple[list[dict], str | None]:
    """Transcribe a preprocessed WAV in the helper; returns (segments with word timestamps, detected language)."""
    from transcriber import helper
    client = _helper_client()

    def attempt():
        MlxWhisperModelSingleton.get_instance(model)
        return client.decode_mlx(wav_path, language)

    # The next attempt reloads through get_instance, so there is nothing to reload in between.
    return helper.retry_restarted(attempt, lambda: None)
