"""Community pattern validation; the character and sponsor-name rules live in the vendored utils.shared_rules.

`clean` repairs outgoing text; `validate_*` reject incoming text.
"""
import re

from config import SEGMENT_CATEGORIES
from pattern_variants import dedupe_and_cap
from sponsor_normalize import sanitize_sponsor_name
from utils.constants import MAX_PATTERN_CHARS, VARIANT_CAP
from utils.pattern_tiers import SHOW_ONLY_CATEGORIES, TIER_SHOW
from utils.shared_rules import (  # noqa: F401
    MAX_ALIASES,
    MAX_NAME_MARK_RUN,
    MAX_SPONSOR_NAME_CHARS,
    MAX_SPONSOR_NAME_WORDS,
    NAME_PUNCTUATION,
    clean,
    validate_name_chars,
    validate_sponsor_name,
    validate_text,
    validate_text_fields,
)

MAX_DURATION_SECONDS = 300
MAX_RAW_VARIANTS = 500  # matches the server's raw maximum per side
# Characters across one side's raw variants: 5 at the per-variant cap plus as many again, so a legitimate over-cap list passes and a hostile one costs a bounded scan.
MAX_VARIANT_SIDE_CHARS = 10 * MAX_PATTERN_CHARS
_NFKC_SPREAD = 10  # raw sponsor text longer than this multiple of the name cap is refused before normalizing
_TEXT_LIST_FIELDS = ('intro_variants', 'outro_variants')

_COMMUNITY_ID_RE = re.compile(r'[A-Za-z0-9_-]{1,64}')
_LANGUAGE_RE = re.compile(r'[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,2}')
_APP_VERSION_RE = re.compile(r'unknown|\d{1,4}(\.\d{1,4}){1,3}([-+][0-9A-Za-z.]{1,16})?')
_TIMESTAMP_RE = re.compile(
    r'\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?(Z|[+-]\d{2}:\d{2})?)?')
_HASH_RE = re.compile(r'[0-9a-f]{64}')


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


def valid_language(value):
    return isinstance(value, str) and bool(_LANGUAGE_RE.fullmatch(value))


def _check_format(data, field, pattern, reasons, allow_none=True):
    value = data.get(field)
    if value is None and allow_none:
        return
    if not isinstance(value, str) or not pattern.fullmatch(value):
        reasons.append(f'{field} is not in the expected format')


def _size_reasons(data):
    """Cheap bounds on every received string, checked before any normalizing, deduping or character scan."""
    reasons = []
    template = data.get('text_template')
    if isinstance(template, str) and len(template) > MAX_PATTERN_CHARS:
        reasons.append(f'text_template is longer than {MAX_PATTERN_CHARS} characters')
    for field in _TEXT_LIST_FIELDS:
        values = data.get(field) or []
        if not isinstance(values, list):
            continue
        if len(values) > MAX_RAW_VARIANTS:
            reasons.append(f'more than {MAX_RAW_VARIANTS} {field}')
            continue
        if any(not isinstance(v, str) for v in values):
            reasons.append(f'{field} entry is not a string')
            continue
        if any(len(v) > MAX_PATTERN_CHARS for v in values):
            reasons.append(f'{field} entry is longer than {MAX_PATTERN_CHARS} characters')
        elif sum(len(v) for v in values) > MAX_VARIANT_SIDE_CHARS:
            reasons.append(f'{field} hold more than {MAX_VARIANT_SIDE_CHARS} characters in total')
    sponsor_texts = [data.get('sponsor')]
    aliases = data.get('sponsor_aliases') or []
    if isinstance(aliases, list):
        if len(aliases) > MAX_ALIASES:
            reasons.append(f'more than {MAX_ALIASES} sponsor_aliases')
        else:
            sponsor_texts.extend(aliases)
    if any(isinstance(t, str) and len(t) > MAX_SPONSOR_NAME_CHARS * _NFKC_SPREAD for t in sponsor_texts):
        reasons.append(f'a sponsor name is longer than {MAX_SPONSOR_NAME_CHARS} characters')
    return reasons


def cap_received_variants(data):
    """Copy of a received pattern with each side over VARIANT_CAP cut to its first distinct ones; a pattern that fails the size bounds is returned unchanged for validate_pattern to refuse."""
    if _size_reasons(data):
        return data  # validate_pattern refuses it; nothing is deduped first
    capped = dict(data)
    language = data.get('source_language') if valid_language(data.get('source_language')) else None
    for field in _TEXT_LIST_FIELDS:
        values = data.get(field)
        if isinstance(values, list) and VARIANT_CAP < len(values) <= MAX_RAW_VARIANTS:
            capped[field] = dedupe_and_cap(values, VARIANT_CAP, language)
    return capped


def validate_pattern(data):
    """Reasons a pattern received from another instance is refused (empty list = passes)."""
    reasons = _size_reasons(data)
    if reasons:
        return reasons
    _check_format(data, 'community_id', _COMMUNITY_ID_RE, reasons, allow_none=False)
    _check_format(data, 'source_language', _LANGUAGE_RE, reasons)
    _check_format(data, 'submitted_app_version', _APP_VERSION_RE, reasons)
    _check_format(data, 'last_confirmed_at', _TIMESTAMP_RE, reasons)
    _check_format(data, 'content_hash', _HASH_RE, reasons)
    category = data.get('category')
    if category is not None and category not in SEGMENT_CATEGORIES:
        reasons.append('category is not a known segment category')
    duration = data.get('avg_duration')
    valid = isinstance(duration, (int, float)) and not isinstance(duration, bool) and 0 < duration <= MAX_DURATION_SECONDS
    if duration is not None and not valid:
        reasons.append(f'avg_duration must be greater than 0 and at most {MAX_DURATION_SECONDS} seconds')
    reasons.extend(validate_text_fields(
        {'text_template': data.get('text_template') or ''},
        {field: data.get(field) or [] for field in _TEXT_LIST_FIELDS}))
    sponsor_optional = category in SHOW_ONLY_CATEGORIES and data.get('tier') == TIER_SHOW
    if not (sponsor_optional and data.get('sponsor') is None):
        reason = validate_sponsor_text(data.get('sponsor'), 'sponsor')
        if reason:
            reasons.append(reason)
    aliases = data.get('sponsor_aliases') or []
    if not isinstance(aliases, list):
        reasons.append('sponsor_aliases is not a list')
    else:
        for alias in aliases:
            reason = validate_sponsor_name(alias, 'sponsor alias')
            if reason:
                reasons.append(reason)
    return reasons
