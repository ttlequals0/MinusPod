import glob
import json
import os
import re

import pytest

from utils.community_tags import (
    CANONICAL_DAYS,
    CANONICAL_MONTHS,
    CANONICAL_RELATIVE_TIME,
    CANONICAL_STOPWORDS,
    DATE_REGEX,
    YEAR_REGEX,
)
from utils.pattern_similarity import canonicalize_for_dedupe, similarity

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


def test_same_non_latin_text_is_a_duplicate():
    a = canonicalize_for_dedupe('この番組はスポンサーの提供です', 'ja')
    assert similarity(a, a) == 1.0
