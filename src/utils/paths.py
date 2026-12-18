"""Filesystem locations resolved from the environment."""
import os
import sys
from pathlib import Path

DEFAULT_DATA_DIR = '/app/data'
_MAC_APP_NAME = 'MinusPod'


def _on_macos() -> bool:
    return sys.platform == 'darwin'


def _home_library(*parts: str) -> Path:
    return Path(os.path.expanduser('~'), 'Library', *parts)


def resolve_data_dir() -> Path:
    """The data directory, read fresh on every call so a relocated MINUSPOD_DATA_DIR
    is honoured regardless of import order."""
    return Path(
        os.environ.get('DATA_DIR')
        or os.environ.get('DATA_PATH')
        or os.environ.get('MINUSPOD_DATA_DIR')
        or (str(_home_library('Application Support', _MAC_APP_NAME)) if _on_macos() else DEFAULT_DATA_DIR)
    )


def resolve_cache_dir() -> Path:
    """Model cache root: HF_HOME, else the macOS cache dir, else the Docker-era default."""
    # Linux keeps the literal even when DATA_DIR moves so an existing model cache is not orphaned.
    return Path(
        os.environ.get('HF_HOME')
        or (str(_home_library('Caches', _MAC_APP_NAME, 'huggingface')) if _on_macos()
            else os.path.join(DEFAULT_DATA_DIR, '.cache'))
    )


def resolve_log_dir() -> Path:
    """Directory for the optional log file: the macOS log dir, else <data dir>/logs."""
    return _home_library('Logs', _MAC_APP_NAME) if _on_macos() else resolve_data_dir() / 'logs'


# Repo layout: <root>/src/utils/paths.py and <root>/static/ui/logo.png; the
# container mirrors it under /app.
STATIC_UI_DIR = Path(__file__).resolve().parents[2] / 'static' / 'ui'
LOGO_PATH = STATIC_UI_DIR / 'logo.png'
# 1400px square render of the waveform mark; the wide logo crops in square frames.
RECENTS_ARTWORK_PATH = STATIC_UI_DIR / 'recents-artwork.png'
