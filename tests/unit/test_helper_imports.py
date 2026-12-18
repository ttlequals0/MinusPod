import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.unit.test_helper_main import HelperProc

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / 'src'
MODEL_LIBS = ('ctranslate2', 'faster_whisper', 'onnxruntime', 'onnx_asr')
APP_MODULES = ('database', 'run_context', 'transcriber', 'failover', 'api', 'main_app', 'flask')
HELPER_FIRST_PARTY = {'transcribe_helper', 'config', 'parakeet_transcriber', 'utils'}
TIMEOUT_S = 60

PROBE = '''
import json, sys
{prelude}
{body}
mods = sorted(sys.modules)
print(json.dumps(mods))
'''


def _modules(tmp_path, body, prelude='', stdin=subprocess.DEVNULL, stream='stdout'):
    env = {'PATH': os.environ['PATH'], 'PYTHONPATH': str(SRC), 'DATA_DIR': str(tmp_path)}
    proc = subprocess.run([sys.executable, '-c', PROBE.format(prelude=prelude, body=body)],
                          cwd=ROOT, env=env, stdin=stdin, capture_output=True, text=True,
                          timeout=TIMEOUT_S)
    assert proc.returncode == 0, proc.stderr
    text = proc.stderr if stream == 'stderr' else proc.stdout
    return set(json.loads(text.strip().splitlines()[-1]))


def _top(mods):
    return {m.split('.')[0] for m in mods}


def test_parent_imports_load_no_model_library(tmp_path):
    body = ('import transcriber, transcriber.local, transcriber.helper, parakeet_transcriber\n'
            'import api.settings.provider_phases')
    mods = _modules(tmp_path, body)
    assert not _top(mods) & set(MODEL_LIBS)


@pytest.mark.parametrize('module', [
    'parakeet_transcriber', 'transcriber', 'transcriber.local', 'transcriber.helper',
    'run_context', 'utils.subprocess_registry', 'transcribe_helper.__main__'])
def test_every_module_is_importable_first(tmp_path, module):
    assert module in _modules(tmp_path, f'import {module}')


def test_helper_entry_start_imports_only_helper_first_party_modules(tmp_path):
    # runs main() to stdin EOF, as the real entry point does, with sqlite3.connect refused
    prelude = ('import sqlite3\n'
               'def _refuse(*a, **k): raise RuntimeError("no database in the helper")\n'
               'sqlite3.connect = _refuse')
    body = ('import os\n'
            'from transcribe_helper.__main__ import main\n'
            'rc = main(argv=[])\n'
            'assert rc == 0, rc\n'
            'os.write(2, (json.dumps(sorted(sys.modules)) + chr(10)).encode())\n'
            'os._exit(0)')
    mods = _modules(tmp_path, body, prelude, stream='stderr')
    first_party = {m for m in _top(mods) if (SRC / m).exists() or (SRC / f'{m}.py').exists()}
    assert first_party == HELPER_FIRST_PARTY
    assert not _top(mods) & (set(APP_MODULES) | set(MODEL_LIBS))


def test_helper_backends_import_only_helper_first_party_modules(tmp_path):
    body = ('import transcribe_helper.whisper_backend, transcribe_helper.parakeet_backend\n'
            'from transcribe_helper.__main__ import default_backends\n'
            'default_backends()')
    prelude = ('import sqlite3\n'
               'def _refuse(*a, **k): raise RuntimeError("no database in the helper")\n'
               'sqlite3.connect = _refuse')
    mods = _modules(tmp_path, body, prelude)
    first_party = {m for m in _top(mods) if (SRC / m).exists() or (SRC / f'{m}.py').exists()}
    assert first_party == HELPER_FIRST_PARTY
    assert not _top(mods) & (set(APP_MODULES) | set(MODEL_LIBS))


@pytest.mark.helper_spawn
def test_helper_decodes_with_the_database_blocked():
    h = HelperProc('--block-db')
    try:
        assert h.load()['ev'] == 'loaded'
        frames = h.decode(probe_db=True)
        assert frames[-1]['ev'] == 'done'
        probe = json.loads([f for f in frames if f['ev'] == 'segment'][0]['text'])
        assert probe == {'database': 'ModuleNotFoundError', 'sqlite': 'RuntimeError'}
        h.send('exit')
        assert h.wait_exit(30) == 0
    finally:
        h.kill()


def test_default_backend_mapping_is_the_real_backends():
    from transcribe_helper.__main__ import default_backends
    from transcribe_helper.mlx_whisper_backend import MlxWhisperBackend
    from transcribe_helper.parakeet_backend import ParakeetBackend
    from transcribe_helper.whisper_backend import WhisperBackend
    assert default_backends() == {'local': WhisperBackend, 'parakeet': ParakeetBackend,
                                  'mlx-whisper': MlxWhisperBackend}
