"""The ASCII fast path in the vendored shared rules gives the same answers as the per-character rules."""
import glob
import json
import os
import random
import unicodedata

from utils import shared_rules as rules
from tests.unit.test_community_text_rules import HOSTILE_NAMES, HOSTILE_TEXTS

REPO_ROOT = os.path.join(os.path.dirname(__file__), '..', '..')


def _ref_bad_char_reason(text, i, allow_whitespace=True):
    ch = text[i]
    if ch in rules._TEXT_WHITESPACE and allow_whitespace:
        return None
    if ch == '\x00':
        return 'null byte'
    if ch in '<>':
        return 'angle bracket'
    if ch in rules._JOINERS and rules._joiner_ok(text, i):
        return None
    if unicodedata.category(ch) == 'Cc':
        return f'control character U+{ord(ch):04X}'
    if rules._is_invisible(ch):
        return f'invisible or direction character U+{ord(ch):04X}'
    return None


def _ref_first_bad(text, allow_whitespace=True):
    for i in range(len(text)):
        reason = _ref_bad_char_reason(text, i, allow_whitespace)
        if reason:
            return reason
    return None


def _ref_clean_once(text):
    text = rules._TAG_RE.sub('', rules._nfkc(text))
    text = ''.join(ch for ch in text if ch in rules._JOINERS or _ref_bad_char_reason(ch, 0) is None)
    return ''.join(ch for i, ch in enumerate(text) if _ref_bad_char_reason(text, i) is None)


def _ref_clean(text):
    while True:
        cleaned = _ref_clean_once(text)
        if cleaned == text:
            return cleaned
        text = cleaned


def _ref_validate_text(text, label='text'):
    reason = _ref_first_bad(rules._nfkc(text))
    return f'{label} contains {reason}' if reason else None


def _bundled_texts():
    texts = []
    for path in glob.glob(os.path.join(REPO_ROOT, 'patterns', 'community', '*.json')):
        with open(path, encoding='utf-8') as fh:
            data = json.load(fh)
        texts.append(data.get('text_template') or '')
        texts.extend(data.get('intro_variants') or [])
        texts.extend(data.get('outro_variants') or [])
    return texts


def _random_texts():
    rng = random.Random(7)
    alphabet = list('ab Z9.,!\t\n\r<>\x00\x07\x7f') + [
        '​', '‍', '‌', '‮', '͏', '️', '⠀', '́',
        'é', 'ا', 'क', '中', '\U000e0041', '＜']
    return [''.join(rng.choice(alphabet) for _ in range(rng.randint(0, 24))) for _ in range(2000)]


def _all_texts():
    return _bundled_texts() + list(HOSTILE_TEXTS.values()) + HOSTILE_NAMES + _random_texts()


def test_bundled_patterns_are_found():
    assert len(glob.glob(os.path.join(REPO_ROOT, 'patterns', 'community', '*.json'))) >= 197


def test_validate_text_matches_the_reference():
    for text in _all_texts():
        assert rules.validate_text(text) == _ref_validate_text(text), repr(text)


def test_first_bad_matches_the_reference_with_and_without_whitespace():
    for text in _all_texts():
        for allow in (True, False):
            assert rules._first_bad(text, allow) == _ref_first_bad(text, allow), repr(text)


def test_clean_matches_the_reference():
    for text in _all_texts():
        assert rules.clean(text) == _ref_clean(text), repr(text)

