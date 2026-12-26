"""Every openapi.yaml path appears in docs/api-and-webhooks.md as /api/v1<path>, placeholder names ignored."""
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
GUIDE = (ROOT / 'docs' / 'api-and-webhooks.md').read_text()
SPEC = yaml.safe_load((ROOT / 'openapi.yaml').read_text())


def _norm(text):
    return re.sub(r'\{[\w-]*\}|<[\w-]+>', '{}', text)


def test_every_spec_path_is_named_in_the_guide():
    guide = _norm(GUIDE)
    missing = [
        path for path in SPEC['paths']
        if not re.search(re.escape('/api/v1' + _norm(path).rstrip('/')) + r'(?![\w{}/-])', guide)
    ]
    assert not missing, f'{len(missing)} openapi.yaml paths not named in the guide: {missing}'
