"""Provider credentials exported before the session are not visible to tests."""
import os
import subprocess
import sys

from tests.credential_scrub import SCRUBBED_ENV_VARS


def test_scrubbed_names_absent_from_environment():
    assert [n for n in SCRUBBED_ENV_VARS if n in os.environ] == []


def test_monkeypatch_can_still_set_a_scrubbed_name(monkeypatch):
    monkeypatch.setenv('OPENROUTER_API_KEY', 'sk-test')
    assert os.environ['OPENROUTER_API_KEY'] == 'sk-test'


def test_scrub_removes_exported_values():
    code = ('import os; os.environ["OPENROUTER_API_KEY"]="x"; '
            'from tests import credential_scrub; '
            'print("OPENROUTER_API_KEY" in os.environ)')
    out = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True,
                         env={**os.environ, 'PYTHONPATH': os.pathsep.join(sys.path)},
                         timeout=60)
    assert out.stdout.strip() == 'False'
