"""Any src module must import first in a fresh interpreter, whatever the import order elsewhere."""
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[2] / 'src'
CLIENT_MODULES = sorted(f'client_api.{p.stem}' for p in (SRC / 'client_api').glob('*.py') if p.stem != '__init__')
MODULES = ['client_api', *CLIENT_MODULES, 'media_address', 'feed_key_state', 'main_app.routes', 'listening_rollup', 'listening_sessions', 'listening_time', 'session_archive']


@pytest.mark.parametrize('module', MODULES)
def test_module_imports_first(module):
    with tempfile.TemporaryDirectory(prefix='first_import_') as data_dir:
        env = {**os.environ, 'PYTHONPATH': str(SRC), 'SECRET_KEY': 'test-secret', 'DATA_DIR': data_dir,
               'OPENAI_MODEL': 'test-model'}
        result = subprocess.run([sys.executable, '-c', f'import {module}'], env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr[-2000:]
