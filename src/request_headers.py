"""Custom HTTP request headers that belong to one provider key set.

A key set is one stored provider API key. Its header set is stored encrypted like the key and is
sent only on requests made with that key.
"""
import json
import logging
import re

import database
from secrets_crypto import REQUEST_HEADER_SETTINGS
from utils.http import merge_headers, register_secret_values
from utils.secret_writes import set_or_clear_secret

logger = logging.getLogger(__name__)

MAX_HEADERS = 10
MAX_VALUE_CHARS = 4096
_NAME_RE = re.compile(r"^[A-Za-z0-9!#$%&'*+.^_`|~-]{1,64}$")
# Framing headers: a custom value would break the request.
RESERVED_HEADER_NAMES = frozenset({'host', 'content-length', 'transfer-encoding', 'connection'})


class HeaderValidationError(ValueError):
    """A header write that the API answers with a 400."""


def header_setting_for(key_setting: str) -> str:
    return REQUEST_HEADER_SETTINGS[key_setting]


def _validate_name(name) -> str:
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise HeaderValidationError(
            'Header names must be 1 to 64 characters and use only letters, digits, and these symbols: '
            "!#$%&'*+.^_`|~-")
    lowered = name.lower()
    if lowered in RESERVED_HEADER_NAMES:
        raise HeaderValidationError(f'Header name {name} controls request framing and cannot be set.')
    return name


def _validate_value(name: str, value) -> str:
    if (not isinstance(value, str) or not 1 <= len(value) <= MAX_VALUE_CHARS
            or any(c in value for c in '\r\n\0') or value != value.strip()):
        raise HeaderValidationError(
            f'The value for header {name} must be a string of 1 to {MAX_VALUE_CHARS} characters '
            'with no line breaks, null characters, or surrounding spaces, or null to remove it.')
    return value


def apply_header_updates(current: dict, updates) -> dict:
    """Return current with updates applied: a string sets or replaces, null removes; names match ignoring case."""
    if not isinstance(updates, dict):
        raise HeaderValidationError('headers must be an object of header names to values or null.')
    merged = dict(current)
    for name, value in updates.items():
        _validate_name(name)
        if value is not None:
            _validate_value(name, value)
        for existing in [n for n in merged if n.lower() == name.lower()]:
            del merged[existing]
        if value is not None:
            merged[name] = value
    if len(merged) > MAX_HEADERS:
        raise HeaderValidationError(f'A key set can have at most {MAX_HEADERS} custom headers.')
    return merged


def validate_stored_headers(text: str) -> dict:
    """Parse a stored or imported header set and validate it as a fresh write."""
    try:
        parsed = json.loads(text)
    except ValueError:
        raise HeaderValidationError('The header set must be a JSON object.') from None
    if not isinstance(parsed, dict) or any(value is None for value in parsed.values()):
        raise HeaderValidationError('The header set must be a JSON object of names to string values.')
    return apply_header_updates({}, parsed)


def parse_header_set(raw: str) -> dict:
    """Parse a stored header set, keeping string names with non-empty string values; raises ValueError on bad JSON."""
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        return {}
    return {name: value for name, value in parsed.items()
            if isinstance(name, str) and isinstance(value, str) and value}


def _read(db, key_setting: str) -> dict:
    raw = db.get_secret(header_setting_for(key_setting))
    if not raw:
        return {}
    try:
        return parse_header_set(raw)
    except ValueError:
        logger.warning("Stored request headers for a key set are unreadable; ignoring them")
        return {}


def request_headers_for(key_setting: str, db=None) -> dict[str, str]:
    """Custom headers of one key set, decrypted, for a request made with that key."""
    headers = _read(db or database.Database(), key_setting)
    if headers:
        register_secret_values(headers.values())
        logger.debug("Loaded %d custom request headers", len(headers))
    return headers


def header_names(db, key_setting: str) -> list[str]:
    return sorted(_read(db, key_setting), key=str.lower)


def write_request_headers(db, key_setting: str, updates) -> None:
    """Apply a header write to a key set; raises HeaderValidationError or SecretWriteRejected."""
    merged = apply_header_updates(_read(db, key_setting), updates)
    register_secret_values(merged.values())
    set_or_clear_secret(db, header_setting_for(key_setting),
                        json.dumps(merged, sort_keys=True) if merged else None)


def merge_request_headers(client_headers: dict, custom: dict | None) -> dict:
    """Client headers with custom ones applied last; a custom header replaces a same-named client header."""
    return merge_headers(client_headers, custom)
