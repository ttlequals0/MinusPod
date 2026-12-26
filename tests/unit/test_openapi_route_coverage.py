"""Every /api/v1 route and method is in openapi.yaml, and every spec operation has a route."""
import re
from pathlib import Path

import yaml

from tests.app_bootstrap import bootstrap

bootstrap('openapi_routes_')

from main_app import app  # noqa: E402

SPEC = yaml.safe_load((Path(__file__).resolve().parents[2] / 'openapi.yaml').read_text())
API_PREFIX = '/api/v1'
HTTP_METHODS = {'get', 'put', 'post', 'delete', 'patch'}
# Compared with path parameter names normalized away.
# Served by an app-level route in src/main_app/routes.py, not the api blueprint.
SPEC_ONLY = {('get', '/episodes/{}/{}/chapter-images/{}')}


def _norm(path):
    return re.sub(r'\{[^}]+\}', '{}', path)


def _registered():
    ops = set()
    for rule in app.url_map.iter_rules():
        if not rule.rule.startswith(API_PREFIX + '/'):
            continue
        path = _norm(re.sub(r'<(?:[^:>]+:)?([^>]+)>', r'{\1}', rule.rule[len(API_PREFIX):]))
        for method in rule.methods - {'HEAD', 'OPTIONS'}:
            ops.add((method.lower(), path))
    return ops


def _spec_ops():
    return {(m, _norm(p)) for p, item in SPEC['paths'].items() for m in item if m in HTTP_METHODS}


def test_every_registered_route_is_in_the_spec():
    missing = sorted(_registered() - _spec_ops())
    assert not missing, f'routes missing from openapi.yaml: {missing}'


def test_every_spec_operation_has_a_route():
    missing = sorted(_spec_ops() - _registered() - SPEC_ONLY)
    assert not missing, f'openapi.yaml operations with no registered route: {missing}'


def test_every_spec_head_has_a_get_route():
    heads = {_norm(p) for p, item in SPEC['paths'].items() if 'head' in item}
    gets = {p for m, p in _registered() | SPEC_ONLY if m == 'get'}
    missing = sorted(heads - gets)
    assert not missing, f'spec HEAD operations with no GET route: {missing}'
