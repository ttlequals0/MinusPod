import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / 'src'
SCRIPT = ROOT / 'scripts' / 'check_image_runtime.py'
EXPECTED_KEYS = {'ctranslate2', 'faster_whisper', 'onnxruntime', 'onnx_asr'}
TIMEOUT_S = 120


def test_script_runs_the_helper_check():
    text = SCRIPT.read_text()
    assert "'transcribe_helper', '--check'" in text
    assert "cwd='/app/src'" in text
    assert "'transcription_helper'" in text


@pytest.mark.parametrize('cwd_kind', ['src', 'foreign'])
def test_check_command_works_from_a_foreign_cwd(tmp_path, cwd_kind):
    for lib in EXPECTED_KEYS:
        pytest.importorskip(lib)
    cwd = SRC if cwd_kind == 'src' else tmp_path
    proc = subprocess.run(
        [sys.executable, '-m', 'transcribe_helper', '--check'], check=True, text=True,
        capture_output=True, cwd=cwd, env={**os.environ, 'PYTHONPATH': str(SRC)}, timeout=TIMEOUT_S)
    assert set(json.loads(proc.stdout.strip().splitlines()[-1])) == EXPECTED_KEYS


@pytest.mark.parametrize('name', ['Dockerfile', 'Dockerfile.cpu'])
def test_dockerfile_copies_src_wholesale(name):
    assert re.search(r'^COPY src/ \./src/$', (ROOT / name).read_text(), re.MULTILINE)


def test_dockerignore_keeps_the_helper_package():
    patterns = [ln.strip() for ln in (ROOT / '.dockerignore').read_text().splitlines()
                if ln.strip() and not ln.startswith('#')]
    for path in ('src', 'src/transcribe_helper', 'src/transcribe_helper/__main__.py'):
        for pattern in patterns:
            bare = pattern.rstrip('/')
            assert bare not in (path, f'/{path}', '*', '**'), (pattern, path)
            assert not bare.startswith('src') or not path.startswith(bare), (pattern, path)
