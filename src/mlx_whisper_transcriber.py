"""MLX Whisper backend (Apple silicon GPU): availability, model mapping and the parent-side handle on the helper."""
import logging

import config
from config import MLX_WHISPER_MODEL_REPOS, MLX_WHISPER_PACKAGES, WHISPER_BACKEND_MLX
from utils import helper_model
from utils.errors import ModelLoadError
from utils.helper_model import HelperModelSingleton

logger = logging.getLogger('podcast.mlx_whisper')

BACKEND = WHISPER_BACKEND_MLX


def mlx_available() -> bool:
    """True when mlx_whisper is importable, which implies an Apple silicon install."""
    return config.packages_installed(MLX_WHISPER_PACKAGES)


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


class MlxWhisperModelSingleton(HelperModelSingleton):
    """Parent-side handle on the MLX Whisper model held by the transcription helper."""
    BACKEND = BACKEND

    @classmethod
    def get_instance(cls, model: str):
        """Load model in the helper when it is not already held; returns its LoadedInfo."""
        repo = model_repo(model)
        with helper_model.hold_cancellable(cls._lock):
            force = cls._take_reload()
            return helper_model.helper_client().ensure_loaded(BACKEND, {'model': model}, {'repo': repo}, force=force)


def decode(wav_path: str, language: str | None, model: str) -> tuple[list[dict], str | None]:
    """Transcribe a preprocessed WAV in the helper; returns (segments with word timestamps, detected language)."""
    client = helper_model.helper_client()

    def attempt():
        MlxWhisperModelSingleton.get_instance(model)
        return client.decode_mlx(wav_path, language)

    # The next attempt reloads through get_instance, so there is nothing to reload in between.
    return helper_model.retry_restarted(attempt, lambda: None)
