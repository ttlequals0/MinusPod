"""The substring prefilter in brand_mention_offsets must not change what the word-boundary regexes find."""
import random
import re
import sys

from brand_contamination import _ASCII_FOLD, brand_mention_offsets
from brand_matchers import brand_match_candidates
from utils.constants import MIN_BRAND_MATCH_CHARS
from utils.text import pattern_offsets, word_boundary_re

BRANDS = [
    {'name': 'Acme', 'aliases': '[]'},
    {'name': 'Acme Widgets', 'aliases': '["Acme Co"]'},
    {'name': 'Ab1', 'aliases': '[]'},
    {'name': 'Yahoo!', 'aliases': '[]'},
    {'name': "O'Neil-Smith", 'aliases': ['oneil smith']},
    {'name': 'Zorb.ly', 'aliases': '[]'},
    {'name': 'Café Rouge', 'aliases': '[]'},
    {'name': 'Straße Co', 'aliases': '[]'},
    {'name': 'Kilo', 'aliases': '[]'},
    {'name': 'Iris', 'aliases': '[]'},
    {'name': 'Sol', 'aliases': '["Sunsol"]'},
    {'name': 'Nope', 'aliases': '[]'},
    'Bare Brand',
]
FRAGMENTS = [
    'acme', 'ACME', 'Acme Widgets', 'acme  widgets', 'Acme Co', 'ab1', 'AB1', 'yahoo!', 'Yahoo!!', "o'neil-smith",
    'oneil smith', 'zorb.ly', 'café rouge', 'CAFÉ ROUGE', 'straße co', 'STRASSE CO', 'kilo',
    'Kilo', 'iris', 'ıris', 'İris', 'sol', 'ſol', 'sunsol', 'acmeware', 'subacme', 'cramped',
    'bare brand', 'bare', 'the', 'and', 'visit', 'today', 'code', '\u2019', '.', ',', '-', '中文',
]


def _reference(text, brands):
    """The unfiltered implementation: one regex per brand."""
    patterns = {}
    for brand in brands:
        row = {'name': brand, 'aliases': '[]'} if isinstance(brand, str) else brand
        pattern = word_boundary_re(
            v for v in brand_match_candidates(row) if len(v) >= MIN_BRAND_MATCH_CHARS)
        if pattern is not None:
            patterns[row['name']] = pattern
    return pattern_offsets(text, patterns)


def _texts(count=400):
    rng = random.Random(7)
    texts = ['acme', 'Acme', 'xacme acmex', 'ab1', 'ab', 'Brought by Acme Widgets']
    for _ in range(count):
        parts = [rng.choice(FRAGMENTS) for _ in range(rng.randint(1, 25))]
        text = ''.join(p + rng.choice([' ', ' ', ', ', '. ', '', '-']) for p in parts)
        texts.append(text if rng.random() < 0.5 else text.strip())
    return texts


def test_filtered_output_equals_unfiltered_reference():
    matched = 0
    for text in _texts():
        expected = _reference(text, BRANDS)
        assert brand_mention_offsets(text, BRANDS) == expected, text
        matched += bool(expected)
    assert matched > 100


def test_compiled_cache_path_matches_reference():
    from brand_matchers import compile_brand_matchers
    rows = [b for b in BRANDS if isinstance(b, dict)]
    compiled = compile_brand_matchers(rows)
    for text in _texts(150):
        assert brand_mention_offsets(text, rows, compiled) == _reference(text, rows), text


def test_substring_of_longer_word_does_not_match():
    assert brand_mention_offsets('acmeware and subacme', [{'name': 'Acme', 'aliases': '[]'}]) == {}


def test_brand_at_text_edges():
    found = brand_mention_offsets('Acme and more Acme', [{'name': 'Acme', 'aliases': '[]'}])
    assert found == {'Acme': [0, 14]}


def test_fold_covers_every_char_ignorecase_equates_with_an_ascii_letter():
    for cp in range(sys.maxunicode + 1):
        char = chr(cp)
        if char.isascii():
            continue
        for letter in 'abcdefghijklmnopqrstuvwxyz':
            if re.match('(?i:' + letter + ')', char):
                assert char.translate(_ASCII_FOLD).lower() == letter, hex(cp)


def test_unhashable_aliases_value_is_ignored():
    text = 'Acme and more Acme'
    plain = brand_mention_offsets(text, [{'name': 'Acme', 'aliases': None}])
    assert brand_mention_offsets(text, [{'name': 'Acme', 'aliases': {'x': 1}}]) == plain == {'Acme': [0, 14]}
