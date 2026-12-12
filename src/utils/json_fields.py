"""Tolerant readers for JSON text stored in DB columns."""
import json


def load_json_list(raw: str | None) -> list:
    """Parse a JSON array column; empty, corrupt or non-list values give []."""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else []
    except (TypeError, ValueError):
        return []


def load_json_dict(raw: str | None) -> dict:
    """Parse a JSON object column; empty, corrupt or non-object values give {}."""
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def decode_json_list(value, max_decodes: int = 1) -> list | None:
    """A list from a JSON-encoded column, or None when unreadable; a string result is decoded again, up to `max_decodes` times."""
    for _ in range(max_decodes):
        if not isinstance(value, str):
            break
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, list) else None
