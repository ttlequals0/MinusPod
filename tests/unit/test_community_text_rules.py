"""Character and sponsor-name rules for text that crosses between instances."""
import json
import logging
import os
import random
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import community_export  # noqa: E402
import community_text_rules  # noqa: E402
import pattern_variants  # noqa: E402
from community_export import ExportError, build_export_payload  # noqa: E402
from tests.community_apply import apply_catalog  # noqa: E402
from community_import_scope import PatternRejected  # noqa: E402
from community_text_rules import (  # noqa: E402
    cap_received_variants,
    clean,
    validate_name_chars,
    validate_pattern,
    validate_sponsor_name,
    validate_text,
)
from database import Database  # noqa: E402
from pattern_service import PatternService  # noqa: E402
from sponsor_normalize import get_or_create_known_sponsor  # noqa: E402
from utils.community_tags import sponsor_seed  # noqa: E402

REPO_ROOT = os.path.join(os.path.dirname(__file__), '..', '..')
GOOD_TEXT = 'Go to Acme dot com slash show for ten percent off your first order today.'

HOSTILE_TEXTS = {
    'html tag': 'Visit <script>alert(1)</script> Acme today',
    'angle bracket': 'Acme is 5 > 3 today',
    'null byte': 'Acme\x00 today',
    'control char': 'Acme\x07 today',
    'backspace': '\x08Acme today',
    'zero width space': 'Ac\u200Bme today',
    'zero width joiner between latin': 'Ac\u200Dme today',
    'bom': '\uFEFFAcme today',
    'rtl override': 'Acme \u202Etoday',
    'isolate': 'Acme \u2066today',
    'line separator': 'Acme\u2028today',
    'tag char': 'Acme\U000e0041 today',
    'combining grapheme joiner': 'Ac\u034Fme today',
    'variation selector': 'Acme\uFE0F today',
    'variation selector supplement': 'Acme\U000E0100 today',
    'khmer inherent vowel': 'Ac\u17B4me today',
    'mongolian selector': 'Ac\u180Fme today',
    'khitan filler': 'Ac\U00016FE4me today',
    'fullwidth bracket': 'Acme \uFF1Cb\uFF1E today',
}

HOSTILE_NAMES = [
    '<b>Acme</b>',
    'Ac\u034Fme',
    'Acme\uFE0F',
    'Acme\U000E0100',
    'Ac\u17B5me',
    'Ac\u180Fme',
    'Ac\U00016FE4me',
    '\x1cAcme',
    '\tAcme\n',
    ' Acme',
    'Acme ',
    'A' + '\u0301' * 16,
    'Acme\u200B',
    'A\u200Dcme',
    'Acme\u202E',
    'Acme\x00',
    'Acme\tCo',
    'Acme\nCo',
    'Acme; DROP TABLE',
    'Acme "quoted"',
    'Acme_Co',
    'Acme $ Co',
    'Acme\u3164',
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


@pytest.mark.parametrize('text', ['می\u200Cخواهم', 'क्\u200Dष'])
def test_validate_text_allows_joiners_inside_native_script(text):
    assert validate_text(text) is None
    assert clean(text) == text


def test_clean_strips_hostile_text():
    assert clean('Visit <b>Acme</b>\u200B now\x00') == 'Visit Acme now'
    assert clean('a > b') == 'a  b'
    assert clean('Ac\u200Dme') == 'Acme'


@pytest.mark.parametrize('name', HOSTILE_NAMES)
def test_validate_name_rejects_hostile(name):
    assert validate_sponsor_name(name)


@pytest.mark.parametrize('name', [
    'Care/of', "Ben & Jerry's", 'Acme, Inc.', 'Acme (US)', 'Yahoo!', 'C++', 'Rocket-Mortgage',
    'アクメ', 'Акме', 'أكمي', 'อกมี',
    'कंपनी', '7 Eleven', 'Ａｃｍｅ',
    'می\u200Cخواهم',
])
def test_validate_name_accepts_legitimate(name):
    assert validate_sponsor_name(name) is None


def test_a_mark_run_is_counted_before_the_first_mark_composes():
    name = 'Acme' + '\u0301' * 5
    assert validate_sponsor_name(name) == 'sponsor has more than 4 combining marks in a row'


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


def test_validate_pattern_checks_every_text_field():
    assert validate_pattern(_data()) == []
    assert validate_pattern(_data(intro_variants=['ok', 'bad\u200B']))
    assert validate_pattern(_data(outro_variants=['<i>x</i>']))
    assert validate_pattern(_data(sponsor='<b>Acme</b>'))
    assert validate_pattern(_data(sponsor_aliases=['Acme', 'bad\u202E']))
    assert validate_pattern(_data(sponsor_aliases=[f'Alias {i}' for i in range(11)]))
    assert validate_pattern(_data(sponsor_aliases=[f'Alias {i}' for i in range(10)])) == []
    assert validate_pattern(_data(sponsor_aliases='Acme'))
    assert validate_pattern(_data(intro_variants='x'))
    assert validate_pattern(_data(community_id='x\nFAKE LOG LINE'))
    assert validate_pattern(_data(community_id='a' * 65))
    assert validate_pattern(_data(source_language='en US'))
    assert validate_pattern(_data(submitted_app_version='1.2\n'))
    assert validate_pattern(_data(last_confirmed_at='yesterday'))
    assert validate_pattern(_data(content_hash='h1'))
    assert validate_pattern(_data(category='nonsense'))
    assert validate_pattern(_data(source_language='en', submitted_app_version='2.8.15',
                                  last_confirmed_at='2026-01-01T00:00:00Z',
                                  content_hash='a' * 64, category='sponsor')) == []


@pytest.mark.parametrize('bad', [
    {'text_template': HOSTILE_TEXTS['html tag']},
    {'text_template': HOSTILE_TEXTS['zero width space']},
    {'text_template': HOSTILE_TEXTS['combining grapheme joiner']},
    {'sponsor': 'Acme\u202E'},
    {'sponsor': 'Acme\uFE0F'},
    {'sponsor': 'Ac\u034Fme'},
    {'sponsor': '\x1cAcme'},
    {'sponsor': '\tAcme\n'},
    {'sponsor': '<b>Acme</b>'},
    {'sponsor': '-'},
    {'outro_variants': ['x\x00']},
    {'community_id': 'x\nFAKE LOG LINE'},
    {'content_hash': 'not-a-hash'},
    {'category': 'nonsense'},
])
def test_import_rejects_hostile_and_creates_nothing(db, bad):
    sponsors_before = len(db.get_known_sponsors(active_only=False))
    patterns_before = len(db.get_patterns_by_source('community', active_only=False))
    with pytest.raises(ValueError):
        PatternService(db).import_community_pattern(_data(**bad))
    assert len(db.get_known_sponsors(active_only=False)) == sponsors_before
    assert len(db.get_patterns_by_source('community', active_only=False)) == patterns_before


def test_import_does_not_create_invisible_duplicate_sponsor(db):
    service = PatternService(db)
    service.import_community_pattern(_data())
    count = len(db.get_known_sponsors(active_only=False))
    with pytest.raises(ValueError):
        service.import_community_pattern(_data(cid='22222222-2222-2222-2222-222222222222',
                                               sponsor='Acme\uFE0F'))
    assert len(db.get_known_sponsors(active_only=False)) == count


def test_import_accepts_clean_pattern(db):
    assert PatternService(db).import_community_pattern(_data())


def test_local_operator_names_are_not_restricted(db):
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
        summary = apply_catalog(db, manifest)
    assert summary['inserted'] == 1
    assert summary['rejected'] == 2 and summary['errors'] == 0
    assert db.find_pattern_by_community_id('aaaaaaaa-0000-0000-0000-000000000003')
    assert caplog.text.count('rejected') == 2


def _sponsor(name='Acme', aliases=None):
    return {'id': 1, 'name': name, 'aliases': json.dumps(aliases or []),
            'tags': json.dumps(['universal']), 'is_active': 1}


def _pattern(text=GOOD_TEXT):
    return dict(id=1, text_template=text, intro_variants='[]', outro_variants='[]', scope='global',
                sponsor_id=1, confirmation_count=3, false_positive_count=0, avg_duration=20.0,
                source='local', source_language='en')


def test_readiness_rejects_bad_sponsor_name():
    with pytest.raises(ExportError) as e:
        build_export_payload(_pattern(), [_sponsor('Acme_Co')])
    assert any('sponsor' in r for r in e.value.reasons)


def test_readiness_rejects_bad_alias_and_override():
    with pytest.raises(ExportError):
        build_export_payload(_pattern(), [_sponsor(aliases=['Acme\u200B'])])
    with pytest.raises(ExportError):
        build_export_payload(_pattern(), [_sponsor()], override={'sponsor': 'Acme<x>'})


def test_export_cleans_outgoing_text():
    payload = build_export_payload(_pattern(GOOD_TEXT.replace('Acme', 'Ac\u200Bme')), [_sponsor()])
    assert payload['text_template'] == GOOD_TEXT


def test_sync_log_escapes_untrusted_community_id(db, caplog):
    cid = 'x\nFAKE LOG LINE'
    manifest = {'manifest_version': 1, 'patterns': [
        {'community_id': cid, 'version': 1, 'data': _data(cid=cid)}]}
    with caplog.at_level(logging.WARNING):
        apply_catalog(db, manifest)
    assert 'FAKE LOG LINE' in caplog.text
    assert all(not line.startswith('FAKE LOG LINE') for line in caplog.text.splitlines())


def test_clean_output_always_validates():
    rng = random.Random(1234)
    pool = list('ab Z9<>&') + [
        '\u200c', '\u200d', '\u180b', '\u034f', '\ufe0f', '\U000e0100', '\u202e', '\x00', '\x07',
        '\u0627', '\u0628', '\u0915', '\u094d', '\u0301', '\u3042', '\u00ad', '\u2800', '\n',
    ]
    for _ in range(20000):
        s = ''.join(rng.choice(pool) for _ in range(rng.randint(0, 12)))
        assert validate_text(clean(s)) is None, repr(s)


def test_a_synthetic_community_pattern_imports_with_a_sponsor(db):
    data = {
        'community_id': 'a1b2c3d4-0000-4000-8000-000000000001', 'version': 1, 'sponsor': 'Acme',
        'text_template': 'This episode is brought to you by Acme. Go to acme.example.com and use code SHOW.',
        'submitted_at': '2026-01-01T00:00:00Z',
    }
    pid = PatternService(db).import_community_pattern(data)
    row = db.get_ad_pattern_by_id(pid)
    assert row['source'] == 'community' and row['sponsor_id']


def test_name_chars_accepts_what_shape_rules_refuse():
    long_name = 'Acme #' + 'x' * 84
    assert validate_name_chars(long_name) is None
    assert validate_sponsor_name(long_name) is not None


@pytest.mark.parametrize('name', ['Ac\u200bme', 'Acme\x00', 'Acme\n', '<b>Acme', 'Acme\u202e', 'Acme\u2066'])
def test_name_chars_refuses_hostile_characters(name):
    assert validate_name_chars(name)


def test_name_chars_refuses_a_non_string():
    assert validate_name_chars(5) == 'sponsor is not a string'


@pytest.mark.parametrize('over', [
    {'text_template': 'word ' * 800},
    {'intro_variants': ['ok'] * 501},
    {'outro_variants': ['x' * 3501]},
])
def test_validate_pattern_rejects_oversized_text_and_variant_lists(over):
    assert validate_pattern(_data(**over))


def test_validate_pattern_accepts_text_and_variants_at_the_limits():
    at_limit = ('word ' * 700)[:3500]
    assert validate_pattern(_data(text_template=at_limit, intro_variants=['ok'] * 5,
                                  outro_variants=['x' * 3500])) == []


_WORDS = ['alpha', 'bravo', 'charlie', 'delta', 'echo', 'foxtrot', 'golf', 'hotel']


def _variants(count, tail='welcome back to the show'):
    return [f'{_WORDS[i % 8]} {i} {tail} number {i * 7} with {_WORDS[(i + 3) % 8]}' for i in range(count)]


def _stored(db, pid, side):
    value = db.get_ad_pattern_by_id(pid)[side]
    return json.loads(value) if isinstance(value, str) else value


@pytest.mark.parametrize('side', ['intro_variants', 'outro_variants'])
def test_import_keeps_the_first_five_distinct_variants_of_an_over_cap_side(db, side):
    variants = _variants(8)
    pid = PatternService(db).import_community_pattern(_data(**{side: variants}))
    assert _stored(db, pid, side) == variants[:5]


def test_import_collapses_near_duplicates_before_the_cap(db):
    base = _variants(3)
    variants = [base[0], base[0] + '.', base[1], base[1].upper(), base[2]] + _variants(9)[3:]
    pid = PatternService(db).import_community_pattern(_data(intro_variants=variants))
    stored = _stored(db, pid, 'intro_variants')
    assert stored[:3] == base and len(stored) == 5


def test_import_refuses_more_than_the_raw_ceiling(db):
    with pytest.raises(PatternRejected):
        PatternService(db).import_community_pattern(_data(intro_variants=_variants(501)))


def test_import_accepts_the_raw_ceiling(db):
    assert PatternService(db).import_community_pattern(_data(intro_variants=_variants(500)))


def test_a_bad_variant_among_the_kept_ones_still_rejects_the_pattern(db):
    variants = _variants(7)
    variants[1] = '<b>bold</b> variant'
    with pytest.raises(PatternRejected):
        PatternService(db).import_community_pattern(_data(intro_variants=variants))


def test_a_bad_variant_beyond_the_cap_is_dropped_with_the_rest(db):
    variants = _variants(7)
    variants[6] = '<b>bold</b> variant'
    assert PatternService(db).import_community_pattern(_data(intro_variants=variants))


def test_export_readiness_does_not_use_the_import_rules():
    assert 'validate_pattern' not in vars(community_export)
    assert cap_received_variants(_data(intro_variants=['ok'] * 5))['intro_variants'] == ['ok'] * 5


def _count_similarity(monkeypatch):
    calls = []
    real = pattern_variants.similarity
    monkeypatch.setattr(pattern_variants, 'similarity', lambda a, b: calls.append(1) or real(a, b))
    return calls


def test_raw_ceiling_of_maximum_length_variants_is_refused_without_similarity_work(monkeypatch):
    calls = _count_similarity(monkeypatch)
    data = _data(intro_variants=['x' * 3500] * 500)
    assert cap_received_variants(data) is data
    assert validate_pattern(data) and calls == []


def test_a_non_string_variant_is_refused_before_any_dedupe(monkeypatch):
    calls = _count_similarity(monkeypatch)
    data = _data(intro_variants=_variants(7) + [5])
    assert cap_received_variants(data) is data
    assert validate_pattern(data) == ['intro_variants entry is not a string'] and calls == []


def test_a_variant_over_the_character_cap_is_refused_before_any_dedupe(monkeypatch):
    calls = _count_similarity(monkeypatch)
    data = _data(outro_variants=_variants(7) + ['y' * 3501])
    assert cap_received_variants(data) is data
    assert validate_pattern(data) and calls == []


def test_the_total_character_budget_of_a_side_is_enforced(monkeypatch):
    calls = _count_similarity(monkeypatch)
    over = _data(intro_variants=['z' * 3490 + str(i) for i in range(11)])
    assert any('in total' in r for r in validate_pattern(over)) and cap_received_variants(over) is over
    at = _data(intro_variants=['z' * 3000 + str(i) for i in range(11)])
    assert not any('in total' in r for r in validate_pattern(at))
    assert calls == []


def test_dedupe_stops_canonicalizing_once_the_cap_is_kept(monkeypatch):
    calls = _count_similarity(monkeypatch)
    capped = cap_received_variants(_data(intro_variants=_variants(8) * 60))
    assert len(capped['intro_variants']) == 5
    assert len(calls) <= 10


def test_oversized_text_and_sponsor_are_refused_before_content_scans(monkeypatch):
    scans = []
    monkeypatch.setattr(community_text_rules, 'validate_text_fields', lambda *a: scans.append(1) or [])
    monkeypatch.setattr(community_text_rules, 'validate_sponsor_text', lambda *a, **k: scans.append(1))
    assert validate_pattern(_data(text_template='a' * 3501))
    assert validate_pattern(_data(sponsor='Acme' * 200))
    assert validate_pattern(_data(sponsor_aliases=['a'] * 11))
    assert scans == []
