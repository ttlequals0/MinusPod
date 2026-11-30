"""Character and sponsor-name rules for text that crosses between instances.

`clean` repairs text this instance sends; `validate_*` reject text it receives.
Both judge the NFKC form so lookalike encodings are treated alike.
"""
import re
import unicodedata

from config import SEGMENT_CATEGORIES
from sponsor_normalize import sanitize_sponsor_name

MAX_SPONSOR_NAME_CHARS = 60
MAX_SPONSOR_NAME_WORDS = 6
MAX_ALIASES = 10
MAX_NAME_MARK_RUN = 4
NAME_PUNCTUATION = frozenset("&.'-+!/,()")

_TEXT_WHITESPACE = frozenset('\t\n\r')
_JOINERS = frozenset('\u200C\u200D')
# Scripts whose ordinary words use ZWNJ or ZWJ; elsewhere a joiner only hides characters.
_JOINER_SCRIPTS = frozenset({
    'ARABIC', 'DEVANAGARI', 'BENGALI', 'GURMUKHI', 'GUJARATI', 'ORIYA', 'TAMIL', 'TELUGU',
    'KANNADA', 'MALAYALAM', 'SINHALA', 'MYANMAR', 'KHMER',
})
# Default_Ignorable_Code_Point ranges, Unicode 16.0 DerivedCoreProperties, plus U+16FE4.
_DEFAULT_IGNORABLE = (
    (0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x115F, 0x1160),
    (0x17B4, 0x17B5), (0x180B, 0x180F), (0x200B, 0x200F), (0x202A, 0x202E),
    (0x2060, 0x206F), (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0x16FE4, 0x16FE4), (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A), (0xE0000, 0xE0FFF),
)
# U+2800 is a blank braille cell, not default-ignorable but invisible.
_BAD_CATEGORIES = frozenset({'Cc', 'Cf', 'Cs', 'Co', 'Cn', 'Zl', 'Zp'})
# Printable ASCII minus angle brackets (with and without tab, CR, LF) never needs a per-character check.
_PLAIN_RE = re.compile(r'[\x20-\x3b\x3d\x3f-\x7e]*')
_PLAIN_WS_RE = re.compile(r'[\t\n\r\x20-\x3b\x3d\x3f-\x7e]*')
_TAG_RE = re.compile(r'<[^<>]*>')
_TEXT_LIST_FIELDS = ('intro_variants', 'outro_variants')

_COMMUNITY_ID_RE = re.compile(r'[A-Za-z0-9_-]{1,64}')
_LANGUAGE_RE = re.compile(r'[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,2}')
_APP_VERSION_RE = re.compile(r'unknown|\d{1,4}(\.\d{1,4}){1,3}([-+][0-9A-Za-z.]{1,16})?')
_TIMESTAMP_RE = re.compile(
    r'\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?(Z|[+-]\d{2}:\d{2})?)?')
_HASH_RE = re.compile(r'[0-9a-f]{64}')


def _nfkc(text):
    return unicodedata.normalize('NFKC', text)


def _is_invisible(ch):
    cp = ord(ch)
    if ch == '\u2800' or unicodedata.category(ch) in _BAD_CATEGORIES:
        return True
    return any(lo <= cp <= hi for lo, hi in _DEFAULT_IGNORABLE)


def _joiner_ok(text, i):
    """A ZWNJ or ZWJ is fine between two letters or marks of a script that uses them."""
    if i == 0 or i + 1 >= len(text):
        return False
    before, after = text[i - 1], text[i + 1]
    if unicodedata.category(before)[0] not in 'LM' or unicodedata.category(after)[0] not in 'LM':
        return False
    return unicodedata.name(before, '').split(' ', 1)[0] in _JOINER_SCRIPTS


def _bad_char_reason(text, i, allow_whitespace=True):
    """Reason the character at text[i] is refused in any shared text, else None."""
    ch = text[i]
    if ch in _TEXT_WHITESPACE and allow_whitespace:
        return None
    if ch == '\x00':
        return 'null byte'
    if ch in '<>':
        return 'angle bracket'
    if ch in _JOINERS and _joiner_ok(text, i):
        return None
    if unicodedata.category(ch) == 'Cc':
        return f'control character U+{ord(ch):04X}'
    if _is_invisible(ch):
        return f'invisible or direction character U+{ord(ch):04X}'
    return None


def _first_bad(text, allow_whitespace=True):
    if (_PLAIN_WS_RE if allow_whitespace else _PLAIN_RE).fullmatch(text):
        return None
    for i in range(len(text)):
        reason = _bad_char_reason(text, i, allow_whitespace)
        if reason:
            return reason
    return None


def _clean_once(text):
    text = _TAG_RE.sub('', _nfkc(text))
    if _PLAIN_WS_RE.fullmatch(text):
        return text
    # Joiners are judged by their neighbors, so drop everything else first.
    text = ''.join(ch for ch in text if ch in _JOINERS or _bad_char_reason(ch, 0) is None)
    return ''.join(ch for i, ch in enumerate(text) if _bad_char_reason(text, i) is None)


def clean(text):
    """Strip tags, angle brackets and invisible characters from outgoing text."""
    # Removing characters can reorder marks on renormalizing, so repeat until stable.
    while True:
        cleaned = _clean_once(text)
        if cleaned == text:
            return cleaned
        text = cleaned


def validate_text(text, label='text'):
    """Reason the text is refused, or None when it passes."""
    if not isinstance(text, str):
        return f'{label} is not a string'
    reason = _first_bad(_nfkc(text))
    return f'{label} contains {reason}' if reason else None


def _name_char_ok(ch):
    if ch == ' ' or ch in NAME_PUNCTUATION:
        return True
    cat = unicodedata.category(ch)
    return cat[0] in 'LM' or cat == 'Nd' or ch in _JOINERS


def _longest_mark_run(s):
    run = longest = 0
    for ch in s:
        run = run + 1 if unicodedata.category(ch)[0] == 'M' else 0
        longest = max(longest, run)
    return longest


def validate_name_chars(name, label='sponsor'):
    """Reason a name carries a hostile character, or None; no length or punctuation limits."""
    if not isinstance(name, str):
        return f'{label} is not a string'
    reason = _first_bad(_nfkc(name), allow_whitespace=False)
    return f'{label} contains {reason}' if reason else None


def validate_sponsor_name(name, label='sponsor'):
    """Reason a sponsor name or alias from another instance is refused, or None."""
    if not isinstance(name, str):
        return f'{label} is not a string'
    s = _nfkc(name)
    if not s.strip():
        return f'{label} is empty'
    if s != s.strip():
        return f'{label} has leading or trailing whitespace'
    if len(s) > MAX_SPONSOR_NAME_CHARS:
        return f'{label} is longer than {MAX_SPONSOR_NAME_CHARS} characters'
    if len(s.split()) > MAX_SPONSOR_NAME_WORDS:
        return f'{label} has more than {MAX_SPONSOR_NAME_WORDS} words'
    reason = validate_name_chars(s, label)
    if reason:
        return reason
    for ch in s:
        if not _name_char_ok(ch):
            return f'{label} contains disallowed character {ch!r}'
    if _longest_mark_run(unicodedata.normalize('NFD', s)) > MAX_NAME_MARK_RUN:
        return f'{label} has more than {MAX_NAME_MARK_RUN} combining marks in a row'
    return None


def validate_sponsor_text(raw, label='sponsor', *, sanitize=False):
    """Reason a sponsor name is refused, or None.

    File import sanitizes first (sanitize=True) and refuses a non-blank name that sanitizes away; sync judges the raw name.
    """
    if not sanitize:
        return validate_sponsor_name(raw, label)
    name = sanitize_sponsor_name(raw)
    if name:
        return validate_sponsor_name(name, label)
    return f'{label} name is not usable after cleanup' if isinstance(raw, str) and raw.strip() else None


def validate_text_fields(text_fields, list_fields):
    """Reasons for hostile text in a row: scalar fields (None is skipped) then lists of strings."""
    reasons = []
    for label, value in text_fields.items():
        if value is not None:
            reason = validate_text(value, label)
            if reason:
                reasons.append(reason)
    for label, values in list_fields.items():
        if not isinstance(values, list):
            reasons.append(f'{label} is not a list')
            continue
        reasons.extend(reason for reason in (validate_text(v, label) for v in values) if reason)
    return reasons


def valid_language(value):
    return isinstance(value, str) and bool(_LANGUAGE_RE.fullmatch(value))


def _check_format(data, field, pattern, reasons, allow_none=True):
    value = data.get(field)
    if value is None and allow_none:
        return
    if not isinstance(value, str) or not pattern.fullmatch(value):
        reasons.append(f'{field} is not in the expected format')


def validate_pattern(data):
    """Reasons a pattern received from another instance is refused (empty list = passes)."""
    reasons = []
    _check_format(data, 'community_id', _COMMUNITY_ID_RE, reasons, allow_none=False)
    _check_format(data, 'source_language', _LANGUAGE_RE, reasons)
    _check_format(data, 'submitted_app_version', _APP_VERSION_RE, reasons)
    _check_format(data, 'last_confirmed_at', _TIMESTAMP_RE, reasons)
    _check_format(data, 'content_hash', _HASH_RE, reasons)
    category = data.get('category')
    if category is not None and category not in SEGMENT_CATEGORIES:
        reasons.append('category is not a known segment category')
    reasons.extend(validate_text_fields(
        {'text_template': data.get('text_template') or ''},
        {field: data.get(field) or [] for field in _TEXT_LIST_FIELDS}))
    reason = validate_sponsor_text(data.get('sponsor'), 'sponsor')
    if reason:
        reasons.append(reason)
    aliases = data.get('sponsor_aliases') or []
    if not isinstance(aliases, list):
        reasons.append('sponsor_aliases is not a list')
    else:
        if len(aliases) > MAX_ALIASES:
            reasons.append(f'more than {MAX_ALIASES} sponsor_aliases')
        for alias in aliases:
            reason = validate_sponsor_name(alias, 'sponsor alias')
            if reason:
                reasons.append(reason)
    return reasons
