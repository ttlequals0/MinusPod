from pathlib import Path

import pytest

from tests.conftest import references_repo_text

UNIT = Path(__file__).parent
GUARDS = [
    'test_api_guide_coverage.py',
    'test_openapi_spec.py',
    'test_openapi_route_coverage.py',
    'test_dockerfile_cuda_pins.py',
]


@pytest.mark.parametrize('source', [
    "open('docs/api-and-webhooks.md')",
    'Path("README.md")',
    "ROOT / 'CHANGELOG.md'",
    "load('openapi.yaml')",
    "ROOT / 'frontend' / 'src'  # frontend/src",
    "Path('design-guide')",
    "'admin-dashboard/app.py'",
    "read('Dockerfile.cpu')",
    "'.github/workflows/ci.yml'",
    "'entrypoint.sh'",
    "'static/ui/index.html'",
])
def test_repo_text_references_are_detected(source):
    assert references_repo_text(source)


@pytest.mark.parametrize('source', [
    'def test_add():\n    assert 1 + 1 == 2\n',
    "from database import Database\nassert db.get('x') is None\n",
])
def test_plain_modules_are_not_flagged(source):
    assert not references_repo_text(source)


@pytest.mark.parametrize('name', [n for n in GUARDS if (UNIT / n).exists()])
def test_known_guard_modules_are_selected(name):
    assert references_repo_text((UNIT / name).read_text(encoding='utf-8'))
