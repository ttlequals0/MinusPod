"""Every top-level module under src/ imports on its own, so no import cycle depends on load order."""
import ast
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

_SRC = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
_MODULES = sorted(
    {name[:-3] for name in os.listdir(_SRC) if name.endswith('.py')}
    | {name for name in os.listdir(_SRC) if os.path.isfile(os.path.join(_SRC, name, '__init__.py'))})


def _import_alone(module, data_dir):
    env = {**os.environ, 'PYTHONPATH': _SRC, 'DATA_DIR': data_dir, 'SECRET_KEY': 'test-secret'}
    result = subprocess.run([sys.executable, '-c', f'import {module}'], env=env, cwd=data_dir,
                            capture_output=True, text=True, timeout=300)
    return module, result.returncode, result.stderr.strip().splitlines()[-1:]


def test_every_top_level_module_imports_in_a_fresh_interpreter(tmp_path):
    assert {'secrets_crypto', 'db_backup_service', 'config_transfer', 'main_app', 'utils'} <= set(_MODULES)
    dirs = []
    for module in _MODULES:
        dirs.append(str(tmp_path / module))
        os.mkdir(dirs[-1])
    with ThreadPoolExecutor(max_workers=os.cpu_count() or 4) as pool:
        results = list(pool.map(_import_alone, _MODULES, dirs))
    failed = [(module, err) for module, code, err in results if code != 0]
    assert not failed, failed


_RAW_SPAWNS = {'run', 'Popen', 'check_output', 'check_call', 'call'}
# (file, function) -> why a raw spawn is fine there; every other child goes through subprocess_registry.
_RAW_SPAWN_ALLOWED = {
    ('audio_fingerprinter.py', '_find_fpcalc'): 'fpcalc -version probe, short and outside any run',
    (os.path.join('youtube', 'ytdlp.py'), 'binary_version'): 'yt-dlp --version probe with a 30 s timeout',
    (os.path.join('transcriber', 'helper.py'), '_spawn'): 'the helper is shared by runs and registers itself untagged',
    ('mp3_stream_copy.py', '__init__'): 'the stream-copy pipe registers its child itself',
}


def _enclosing_function(node, parents):
    while node in parents and not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        node = parents[node]
    return getattr(node, 'name', '<module>')


def _src_trees():
    for root, _, names in os.walk(_SRC):
        for name in names:
            if name.endswith('.py'):
                path = os.path.join(root, name)
                with open(path) as handle:
                    yield os.path.relpath(path, _SRC), ast.parse(handle.read())


def test_no_raw_subprocess_spawn_outside_the_registry_and_the_allowlist():
    found = []
    for rel, tree in _src_trees():
        if rel == os.path.join('utils', 'subprocess_registry.py'):
            continue
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            func = getattr(node, 'func', None)
            if (isinstance(node, ast.Call) and isinstance(func, ast.Attribute) and func.attr in _RAW_SPAWNS
                    and isinstance(func.value, ast.Name) and func.value.id == 'subprocess'):
                found.append((rel, _enclosing_function(node, parents), node.lineno))
    unexpected = [f'{rel}:{line} in {fn}' for rel, fn, line in found if (rel, fn) not in _RAW_SPAWN_ALLOWED]
    assert not unexpected, f'use utils.subprocess_registry.tracked_run/tracked_popen: {unexpected}'
    assert {(rel, fn) for rel, fn, _ in found} == set(_RAW_SPAWN_ALLOWED), 'a stale allowlist entry'


def test_a_run_slot_is_acquired_in_exactly_one_place():
    sites = []
    for rel, tree in _src_trees():
        parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
        for node in ast.walk(tree):
            func = getattr(node, 'func', None)
            receiver = getattr(func, 'value', None)
            on_queue = (isinstance(receiver, ast.Name) and receiver.id in ('queue', 'processing_queue')
                        or isinstance(receiver, ast.Call) and getattr(receiver.func, 'id', None) == 'ProcessingQueue')
            if isinstance(node, ast.Call) and isinstance(func, ast.Attribute) and func.attr == 'acquire' and on_queue:
                sites.append((rel, _enclosing_function(node, parents)))
    assert sites == [(os.path.join('main_app', 'processing.py'), 'start_background_processing')]
