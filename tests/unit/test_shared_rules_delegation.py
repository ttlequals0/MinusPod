"""MinusPod's own rule functions must give the vendored module's answers, on the shared vectors and on random text."""
import json
import random
import unicodedata
from pathlib import Path

import community_text_rules as ctr
from utils import shared_rules as rules
from utils.pattern_similarity import canonicalize_for_dedupe
from utils.text import word_boundary_re

VECTORS = Path(__file__).resolve().parents[1] / 'vectors' / 'shared_rules'
POOLS = {
    'ascii': "abcdefghijklmnopqrstuvwxyz ABCDEFGH0123456789 .,!?'-+&/()%:;",
    'latin': 'éèçüöåłšžß ',
    'cyrillic': 'примерКо ',
    'arabic': 'میخواهلع ٣',
    'cjk': '本期节目赞助。　カタカナ的',
    'thai': 'รายการนี้่้',
    'indic': 'क्षराजनीति ',
    'marks': 'ً่̣́̀̂̃̄̇',
    'joiners': '‌‍',
    'space': ' \t\n\r 　',
    'bad': '\x00\x07\x1b\x7f\x85<>​‎‮⁠﻿­⠀\ud800\U000e0041',
    'dates': '2024 1999 12/31 3-4-2020 monday may today the a ',
}


def vector_inputs():
    out = []
    for path in VECTORS.glob('*.json'):
        for case in json.loads(path.read_text(encoding='ascii'))['cases']:
            if 'input' in case:
                out.append((case['input'], case.get('language')))
    return out


def fuzz(seed, count):
    rnd = random.Random(seed)
    for _ in range(count):
        alphabet = ''.join(POOLS[p] for p in rnd.sample(sorted(POOLS), rnd.randint(1, 4)))
        text = ''.join(rnd.choice(alphabet) for _ in range(int(200 * rnd.random() ** 2)))
        yield text, rnd.choice([None, 'en', 'en-US', 'fr', 'ja', 'ar', ''])


def inputs():
    yield from vector_inputs()
    for cp in range(0x110000):
        ch = chr(cp)
        if unicodedata.category(ch) in ('Cn', 'Co') and cp % 61:
            continue
        yield ch, None
    yield from fuzz(7, 6000)


def test_dedupe_canonical_text_agrees():
    assert canonicalize_for_dedupe is rules.canonicalize_for_dedupe
    for text, language in inputs():
        if isinstance(text, str):
            assert canonicalize_for_dedupe(text, language) == rules.canonicalize_for_dedupe(text, language), (text, language)


def test_character_and_name_rules_are_the_vendored_ones():
    for name in ('clean', 'validate_text', 'validate_name_chars', 'validate_sponsor_name', 'validate_text_fields',
                 'MAX_SPONSOR_NAME_CHARS', 'MAX_SPONSOR_NAME_WORDS', 'MAX_ALIASES', 'MAX_NAME_MARK_RUN', 'NAME_PUNCTUATION'):
        assert getattr(ctr, name) is getattr(rules, name), name


def test_export_readiness_uses_the_vendored_functions():
    import community_export
    assert community_export.clean is rules.clean
    assert community_export.validate_sponsor_name is rules.validate_sponsor_name
    assert community_export.names_in_text is rules.names_in_text


def test_word_boundary_search_agrees_with_names_in_text():
    rnd = random.Random(11)
    alphabet = POOLS['ascii'] + POOLS['cjk'] + POOLS['thai'] + POOLS['cyrillic'] + '_'
    for _ in range(8000):
        names = [''.join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 6))) for _ in range(rnd.randint(0, 3))]
        text = ''.join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 60)))
        pattern = word_boundary_re(names)
        found = pattern is not None and pattern.search(text) is not None
        assert found == rules.names_in_text(names, text), (names, text)
    for case in json.loads((VECTORS / 'names_in_text.json').read_text(encoding='ascii'))['cases']:
        pattern = word_boundary_re(case['names'])
        assert (pattern is not None and pattern.search(case['text']) is not None) == case['expected']
