"""The frontend build must copy every Swagger asset the /docs page loads."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = (ROOT / 'frontend/scripts/copy-swagger.mjs').read_text()
PACKAGE = (ROOT / 'frontend/package.json').read_text()
SYSTEM = (ROOT / 'src/api/system.py').read_text()


def test_copy_script_covers_swagger_assets_in_docs_page():
    referenced = set(re.findall(r'/ui/swagger/([\w.-]+)', SYSTEM))
    assert referenced
    for name in referenced:
        assert f"'{name}'" in SCRIPT, name


def test_npm_build_runs_copy_script():
    assert 'node scripts/copy-swagger.mjs' in re.search(r'"build":\s*"([^"]*)"', PACKAGE).group(1)
