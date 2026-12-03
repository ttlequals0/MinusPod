# The dedupe canonical text, character rules, sponsor name rule and name matching live in
# src/utils/shared_rules.py, vendored from the server project. Do not edit it here; copy a new
# version and update the pinned hash below.
"""The vendored shared rules module: pinned bytes, standard library only, and the shared vectors."""
import ast
import hashlib
import json
import sys
import unicodedata
from pathlib import Path

import pytest

from utils import shared_rules as rules

ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / 'tests' / 'vectors' / 'shared_rules'
MODULE = Path(rules.__file__)
# Vendored from the server project; a local edit must fail here. Update only by copying a new version.
PINNED_SHA256 = '42ceabd01c7e7b64adebe03564d3a36e8252f8750d8dd0cc949a574073b7bdea'
PINNED_VERSION = '1.1.0'


def load(name):
    return json.loads((VECTORS / name).read_text(encoding='ascii'))


def cases(name):
    return [pytest.param(c, id=str(i)) for i, c in enumerate(load(name)['cases'])]


def test_vendored_file_is_unedited():
    assert hashlib.sha256(MODULE.read_bytes()).hexdigest() == PINNED_SHA256
    assert rules.SHARED_RULES_VERSION == PINNED_VERSION


def test_vendored_file_imports_only_the_standard_library():
    imported = set()
    for node in ast.walk(ast.parse(MODULE.read_text(encoding='utf-8'))):
        if isinstance(node, ast.Import):
            imported.update(a.name.split('.')[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0
            imported.add(node.module.split('.')[0])
    assert imported and imported <= set(sys.stdlib_module_names)


@pytest.mark.parametrize('name', sorted(p.name for p in VECTORS.glob('*.json')))
def test_vectors_match_module_version(name):
    assert load(name)['meta']['rules_version'] == rules.SHARED_RULES_VERSION


def test_unicode_data_is_not_older_than_vectors():
    recorded = tuple(int(p) for p in load('canonicalize.json')['meta']['unidata_version'].split('.'))
    assert tuple(int(p) for p in unicodedata.unidata_version.split('.')) >= recorded


@pytest.mark.parametrize('case', cases('canonicalize.json'))
def test_canonicalize_vectors(case):
    assert rules.canonicalize_for_dedupe(case['input'], case['language']) == case['canonical']
    assert rules.canonical_hash(case['input'], case['language']) == case['hash']


@pytest.mark.parametrize('case', cases('canonical_forms.json'))
def test_canonical_forms_vectors(case):
    forms = rules.canonical_forms(case['input'], case['language'])
    assert list(forms) == case['forms']
    assert [rules.hash_canonical(f) for f in forms] == case['hashes']


@pytest.mark.parametrize('case', cases('clean.json'))
def test_clean_vectors(case):
    assert rules.clean(case['input']) == case['expected']


@pytest.mark.parametrize('case', cases('validate_text.json'))
def test_validate_text_vectors(case):
    assert rules.validate_text(case['input']) == case['expected']


@pytest.mark.parametrize('case', cases('validate_name.json'))
def test_validate_name_vectors(case):
    label = case.get('label', 'sponsor')
    assert rules.validate_sponsor_name(case['input'], label) == case['sponsor_name']
    assert rules.validate_name_chars(case['input'], label) == case['name_chars']


@pytest.mark.parametrize('case', cases('names_in_text.json'))
def test_names_in_text_vectors(case):
    assert rules.names_in_text(case['names'], case['text']) == case['expected']


def test_seed_pattern_hashes_match_the_bundled_patterns():
    seeds = {c['id']: c for c in load('seed_patterns.json')['cases']}
    assert len(seeds) == 197
    seen = 0
    for path in (ROOT / 'patterns' / 'community').glob('*.json'):
        data = json.loads(path.read_text(encoding='utf-8'))
        seed = seeds.get(data.get('community_id'))
        if seed:
            assert rules.canonical_hash(data['text_template'], seed['language']) == seed['hash'], path.name
            seen += 1
    assert seen == 197
