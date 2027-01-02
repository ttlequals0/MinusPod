"""Opaque paging cursors: a short JSON list in URL-safe base64."""
import base64
import binascii
import json


def encode_cursor(*parts) -> str:
    return base64.urlsafe_b64encode(json.dumps(list(parts)).encode()).decode().rstrip('=')


def decode_cursor(raw: str, size: int) -> list | None:
    """The `size` parts of a cursor this module encoded, or None for any other value."""
    try:
        parts = json.loads(base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4)))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    return parts if isinstance(parts, list) and len(parts) == size else None
