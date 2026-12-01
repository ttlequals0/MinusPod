import glob
import json
import os
import re
import unicodedata

import pytest

from utils.community_tags import (
    CANONICAL_DAYS,
    CANONICAL_MONTHS,
    CANONICAL_RELATIVE_TIME,
    CANONICAL_STOPWORDS,
    DATE_REGEX,
    YEAR_REGEX,
)
from pattern_variants import dedupe_and_cap, merge_variants
from utils.pattern_similarity import (
    DUPLICATE_THRESHOLD,
    VARIANT_THRESHOLD,
    canonicalize_for_dedupe,
    similarity,
)

SEED_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'patterns', 'community')


def _old_canonicalize(text):
    if not text:
        return ''
    s = text.lower()
    s = DATE_REGEX.sub(' ', s)
    s = YEAR_REGEX.sub(' ', s)
    s = re.sub(r'[^a-z0-9\s]+', ' ', s)
    s = re.sub(r'\s+', ' ', s).strip()
    if not s:
        return ''
    drop = CANONICAL_STOPWORDS | CANONICAL_DAYS | CANONICAL_MONTHS | CANONICAL_RELATIVE_TIME
    return ' '.join(t for t in s.split(' ') if t and t not in drop)


def _seed_texts():
    texts = []
    for path in sorted(glob.glob(os.path.join(SEED_DIR, '*.json'))):
        with open(path, encoding='utf-8') as f:
            d = json.load(f)
        texts.append(d.get('text_template') or '')
        texts.extend(d.get('intro_variants') or [])
        texts.extend(d.get('outro_variants') or [])
    return texts


def test_seed_patterns_unchanged_for_english():
    texts = _seed_texts()
    assert len(texts) >= 197
    for t in texts:
        assert canonicalize_for_dedupe(t) == _old_canonicalize(t), t
        assert canonicalize_for_dedupe(t, 'en') == _old_canonicalize(t), t


@pytest.mark.parametrize('text', [
    'Bienvenue au café crème, offert par Société',
    'Этот подкаст приведён при поддержке спонсора',
    'هذا البرنامج برعاية شركة',
    'この番組はスポンサーの提供でお送りします',
])
def test_non_latin_text_is_not_empty(text):
    assert canonicalize_for_dedupe(text, 'fr') != ''
    assert canonicalize_for_dedupe(text) != ''


def test_accented_latin_keeps_letters():
    assert canonicalize_for_dedupe('Café!', 'fr') == 'café'


def test_nfkc_and_casefold():
    assert canonicalize_for_dedupe('ＡＢＣ STRAßE', 'de') == 'abc strasse'


def test_non_english_skips_english_stopwords():
    assert canonicalize_for_dedupe('the monday sale', 'en') == 'sale'
    assert canonicalize_for_dedupe('the monday sale', 'de') == 'the monday sale'
    assert canonicalize_for_dedupe('the monday sale', None) == 'sale'


def test_non_latin_similarity_separates_near_duplicates_from_unrelated():
    base = canonicalize_for_dedupe('\u3053\u306e\u756a\u7d44\u306f\u30b9\u30dd\u30f3\u30b5\u30fc\u306e\u63d0\u4f9b\u3067\u304a\u9001\u308a\u3057\u307e\u3059', 'ja')
    near = canonicalize_for_dedupe('\u3053\u306e\u756a\u7d44\u306f\u30b9\u30dd\u30f3\u30b5\u30fc\u306e\u63d0\u4f9b\u3067\u304a\u9001\u308a\u3057\u307e\u3059\u3002', 'ja')
    other = canonicalize_for_dedupe('\u4eca\u65e5\u306e\u5929\u6c17\u306f\u6674\u308c\u3067\u3059\u3001\u660e\u65e5\u306f\u96e8\u306b\u306a\u308a\u305d\u3046\u3067\u3059', 'ja')
    assert similarity(base, near) >= DUPLICATE_THRESHOLD
    assert similarity(base, other) < VARIANT_THRESHOLD


def test_casefold_output_is_nfkc():
    out = canonicalize_for_dedupe('\u0130stanbul', 'tr')
    assert out == unicodedata.normalize('NFKC', out)


def test_variants_of_english_words_dedupe_for_non_english_set():
    phrases = ['the monday', 'the monday']
    assert dedupe_and_cap(phrases, language='en') == ['the monday', 'the monday']
    assert dedupe_and_cap(phrases, language='de') == ['the monday']
    assert merge_variants([
        {'source_language': 'de', 'intro_variants': ['the monday'], 'outro_variants': ['x ende']},
        {'source_language': 'de', 'intro_variants': ['the monday'], 'outro_variants': []},
    ])[0] == ['the monday']
