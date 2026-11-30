"""Character and sponsor-name rules for text that crosses between instances.

`clean` repairs text this instance sends; `validate_*` reject text it receives.
Both judge the NFKC form so lookalike encodings are treated alike.
"""
import re
import unicodedata

MAX_SPONSOR_NAME_CHARS = 60
MAX_SPONSOR_NAME_WORDS = 6
MAX_ALIASES = 10
NAME_PUNCTUATION = frozenset("&.'-+!/,()")

_TEXT_WHITESPACE = frozenset('\t\n\r')
_JOINERS = frozenset('\u200c\u200d')
# Scripts whose ordinary words use ZWNJ or ZWJ; elsewhere a joiner only hides characters.
_JOINER_SCRIPTS = frozenset({
    'ARABIC', 'DEVANAGARI', 'BENGALI', 'GURMUKHI', 'GUJARATI', 'ORIYA', 'TAMIL', 'TELUGU',
    'KANNADA', 'MALAYALAM', 'SINHALA', 'MYANMAR', 'KHMER',
})
# Invisible or blank-looking characters outside the Cf/Zl/Zp categories.
_EXTRA_INVISIBLE = frozenset({
    'ᅟ', 'ᅠ', 'ㅤ', 'ﾠ', '⠀', '᠋', '᠌', '᠍', '᠎',
})
_BAD_CATEGORIES = frozenset({'Cc', 'Cf', 'Cs', 'Co', 'Cn', 'Zl', 'Zp'})
_TAG_RE = re.compile(r'<[^<>]*>')
_TEXT_FIELDS = ('text_template',)
_TEXT_LIST_FIELDS = ('intro_variants', 'outro_variants')


def _nfkc(text):
    return unicodedata.normalize('NFKC', text)


def _joiner_ok(text, i):
    """A ZWNJ or ZWJ is fine between two letters or marks of a script that uses them."""
    if i == 0 or i + 1 >= len(text):
        return False
    before, after = text[i - 1], text[i + 1]
    if unicodedata.category(before)[0] not in 'LM' or unicodedata.category(after)[0] not in 'LM':
        return False
    script = unicodedata.name(before, '').split(' ', 1)[0]
    return script in _JOINER_SCRIPTS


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
    cat = unicodedata.category(ch)
    if cat == 'Cc':
        return f'control character U+{ord(ch):04X}'
    if cat in _BAD_CATEGORIES or ch in _EXTRA_INVISIBLE:
        return f'invisible or direction character U+{ord(ch):04X}'
    return None


def _first_bad(text, allow_whitespace=True):
    for i in range(len(text)):
        reason = _bad_char_reason(text, i, allow_whitespace)
        if reason:
            return reason
    return None


def clean(text):
    """Strip tags, angle brackets and invisible characters from outgoing text."""
    text = _TAG_RE.sub('', _nfkc(text))
    return ''.join(ch for i, ch in enumerate(text) if _bad_char_reason(text, i) is None)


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


def validate_sponsor_name(name, label='sponsor'):
    """Reason a sponsor name or alias from another instance is refused, or None."""
    if not isinstance(name, str):
        return f'{label} is not a string'
    s = _nfkc(name).strip()
    if not s:
        return f'{label} is empty'
    if len(s) > MAX_SPONSOR_NAME_CHARS:
        return f'{label} is longer than {MAX_SPONSOR_NAME_CHARS} characters'
    if len(s.split()) > MAX_SPONSOR_NAME_WORDS:
        return f'{label} has more than {MAX_SPONSOR_NAME_WORDS} words'
    reason = _first_bad(s, allow_whitespace=False)
    if reason:
        return f'{label} contains {reason}'
    for ch in s:
        if not _name_char_ok(ch):
            return f'{label} contains disallowed character {ch!r}'
    return None


def validate_pattern(data):
    """Reasons a pattern received from another instance is refused (empty list = passes)."""
    reasons = []
    for field in _TEXT_FIELDS:
        reason = validate_text(data.get(field) or '', field)
        if reason:
            reasons.append(reason)
    for field in _TEXT_LIST_FIELDS:
        values = data.get(field) or []
        if not isinstance(values, list):
            reasons.append(f'{field} is not a list')
            continue
        for value in values:
            reason = validate_text(value, field)
            if reason:
                reasons.append(reason)
    reason = validate_sponsor_name(data.get('sponsor'), 'sponsor')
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
