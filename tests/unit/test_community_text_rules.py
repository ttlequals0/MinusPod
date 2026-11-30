"""Character and sponsor-name rules for text that crosses between instances."""
import glob
import json
import logging
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from community_export import ExportError, build_export_payload  # noqa: E402
from community_sync import apply_manifest  # noqa: E402
from community_text_rules import (  # noqa: E402
    clean,
    validate_pattern,
    validate_sponsor_name,
    validate_text,
)
from database import Database  # noqa: E402
from pattern_service import PatternService  # noqa: E402
from utils.community_tags import sponsor_seed  # noqa: E402

REPO_ROOT = os.path.join(os.path.dirname(__file__), '..', '..')
GOOD_TEXT = 'Go to Acme dot com slash show for ten percent off your first order today.'

HOSTILE_TEXTS = {
    'html tag': 'Visit <script>alert(1)</script> Acme today',
    'angle bracket': 'Acme is 5 > 3 today',
    'null byte': 'Acme\x00 today',
    'control char': 'Acme\x07 today',
    'backspace': '\x08Acme today',
    'zero width space': 'Ac​me today',
    'zero width joiner between latin': 'Ac‍me today',
    'bom': '﻿Acme today',
    'rtl override': 'Acme ‮today',
    'isolate': 'Acme ⁦today',
    'line separator': 'Acme today',
    'tag char': 'Acme\U000e0041 today',
    'fullwidth bracket': 'Acme ＜b＞ today',
}

HOSTILE_NAMES = [
    '<b>Acme</b>',
    'Acme​',
    'A‍cme',
    'Acme‮',
    'Acme\x00',
    'Acme\tCo',
    'Acme\nCo',
    'Acme; DROP TABLE',
    'Acme "quoted"',
    'Acme_Co',
    'Acme $ Co',
    'Acmeㅤ',
    'x' * 61,
    'one two three four five six seven',
    '',
    '   ',
]


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def _data(cid='11111111-1111-1111-1111-111111111111', **kw):
    d = {
        'community_id': cid, 'version': 1, 'scope': 'global', 'sponsor': 'Acme',
        'text_template': GOOD_TEXT, 'intro_variants': [], 'outro_variants': [],
    }
    d.update(kw)
    return d


@pytest.mark.parametrize('label', sorted(HOSTILE_TEXTS))
def test_validate_text_rejects_hostile(label):
    assert validate_text(HOSTILE_TEXTS[label])


def test_validate_text_accepts_ordinary_text():
    assert validate_text('Line one.\n\tLine two é 中文 $4 & more') is None


@pytest.mark.parametrize('text', ['می‌خواهم', 'क्‍ष'])
def test_validate_text_allows_joiners_inside_native_script(text):
    assert validate_text(text) is None
    assert clean(text) == text


def test_clean_strips_hostile_text():
    assert clean('Visit <b>Acme</b>​ now\x00') == 'Visit Acme now'
    assert clean('a > b') == 'a  b'
    assert clean('Ac‍me') == 'Acme'


@pytest.mark.parametrize('name', HOSTILE_NAMES)
def test_validate_name_rejects_hostile(name):
    assert validate_sponsor_name(name)


@pytest.mark.parametrize('name', [
    'Care/of', "Ben & Jerry's", 'Acme, Inc.', 'Acme (US)', 'Yahoo!', 'C++', 'Rocket-Mortgage',
    'アクメ', 'Акме', 'أكمي', 'อกมี',
    'कंपनी', '7 Eleven', 'Ａｃｍｅ',
    'می‌خواهم',
])
def test_validate_name_accepts_legitimate(name):
    assert validate_sponsor_name(name) is None


def test_validate_name_limits():
    assert validate_sponsor_name('a' * 60) is None
    assert validate_sponsor_name('a b c d e f') is None


def test_seed_sponsor_names_and_aliases_pass():
    failures = [
        (n, validate_sponsor_name(n))
        for s in sponsor_seed() for n in [s['name'], *s['aliases']]
        if validate_sponsor_name(n)
    ]
    assert failures == []


def _seed_files():
    paths = glob.glob(os.path.join(REPO_ROOT, 'patterns', 'community', '*.json'))
    return sorted(p for p in paths if not p.endswith('index.json'))


def test_seed_pattern_files_pass():
    files = _seed_files()
    assert len(files) > 150
    failures = {}
    for path in files:
        with open(path, encoding='utf-8') as fh:
            reasons = validate_pattern(json.load(fh))
        if reasons:
            failures[os.path.basename(path)] = reasons
    assert failures == {}


def test_validate_pattern_checks_every_text_field():
    assert validate_pattern(_data()) == []
    assert validate_pattern(_data(intro_variants=['ok', 'bad​']))
    assert validate_pattern(_data(outro_variants=['<i>x</i>']))
    assert validate_pattern(_data(sponsor='<b>Acme</b>'))
    assert validate_pattern(_data(sponsor_aliases=['Acme', 'bad‮']))
    assert validate_pattern(_data(sponsor_aliases=[f'Alias {i}' for i in range(11)]))
    assert validate_pattern(_data(sponsor_aliases=[f'Alias {i}' for i in range(10)])) == []
    assert validate_pattern(_data(sponsor_aliases='Acme'))
    assert validate_pattern(_data(intro_variants='x'))


@pytest.mark.parametrize('bad', [
    {'text_template': HOSTILE_TEXTS['html tag']},
    {'text_template': HOSTILE_TEXTS['zero width space']},
    {'sponsor': 'Acme‮'},
    {'sponsor': '<b>Acme</b>'},
    {'outro_variants': ['x\x00']},
])
def test_import_rejects_hostile_and_creates_nothing(db, bad, caplog):
    service = PatternService(db)
    with caplog.at_level(logging.WARNING):
        with pytest.raises(ValueError):
            service.import_community_pattern(_data(**bad))
    assert db.find_pattern_by_community_id('11111111-1111-1111-1111-111111111111') is None
    assert not db.get_known_sponsor_by_name('<b>Acme</b>')
    assert 'rejected' in caplog.text


def test_import_accepts_clean_pattern(db):
    assert PatternService(db).import_community_pattern(_data())


def test_local_operator_names_are_not_restricted(db):
    from sponsor_normalize import get_or_create_known_sponsor
    assert get_or_create_known_sponsor(db, 'Acme_Co $ really long name with many words in it') is not None


def test_sync_rejects_hostile_with_logged_reason_and_continues(db, caplog):
    entries = []
    for cid, kw in [
        ('aaaaaaaa-0000-0000-0000-000000000001', {'sponsor': '<b>Acme</b>'}),
        ('aaaaaaaa-0000-0000-0000-000000000002', {'text_template': HOSTILE_TEXTS['rtl override']}),
        ('aaaaaaaa-0000-0000-0000-000000000003', {}),
    ]:
        data = _data(cid=cid, **kw)
        entries.append({'community_id': cid, 'version': 1, 'data': data})
    manifest = {'manifest_version': 1, 'patterns': entries}
    with caplog.at_level(logging.WARNING):
        summary = apply_manifest(db, manifest)
    assert summary['inserted'] == 1
    assert summary['errors'] == 2
    assert db.find_pattern_by_community_id('aaaaaaaa-0000-0000-0000-000000000003')
    assert 'rejected' in caplog.text


def _sponsor(name='Acme', aliases=None):
    return {'id': 1, 'name': name, 'aliases': json.dumps(aliases or []),
            'tags': json.dumps(['universal']), 'is_active': 1}


def _pattern(text=GOOD_TEXT):
    return dict(id=1, text_template=text, intro_variants='[]', outro_variants='[]', scope='global',
                sponsor_id=1, confirmation_count=3, false_positive_count=0, avg_duration=20.0,
                source='local')


def test_readiness_rejects_bad_sponsor_name():
    with pytest.raises(ExportError) as e:
        build_export_payload(_pattern(), [_sponsor('Acme_Co')])
    assert any('sponsor' in r for r in e.value.reasons)


def test_readiness_rejects_bad_alias_and_override():
    with pytest.raises(ExportError):
        build_export_payload(_pattern(), [_sponsor(aliases=['Acme​'])])
    with pytest.raises(ExportError):
        build_export_payload(_pattern(), [_sponsor()], override={'sponsor': 'Acme<x>'})


def test_export_cleans_outgoing_text():
    payload = build_export_payload(_pattern(GOOD_TEXT.replace('Acme', 'Ac​me')), [_sponsor()])
    assert payload['text_template'] == GOOD_TEXT
