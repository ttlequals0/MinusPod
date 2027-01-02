"""Publisher text and addresses as a client receives them: data only, http(s) only, with a length cap."""
from urllib.parse import urlsplit

MAX_URL_LENGTH = 2048
MAX_TEXT_LENGTH = 1000
_CONTROL = dict.fromkeys(range(32))


def clean_url(value) -> str | None:
    """The address when it is an http(s) URL with a host and within the cap, else None."""
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > MAX_URL_LENGTH or value.translate(_CONTROL) != value:
        return None
    try:
        parts = urlsplit(value)
        return value if parts.scheme in ('http', 'https') and parts.hostname else None
    except ValueError:
        return None


def clean_text(value, limit: int = MAX_TEXT_LENGTH) -> str | None:
    """The text without control characters, cut to the cap; None when empty or not text."""
    if not isinstance(value, str):
        return None
    value = value.translate(_CONTROL).strip()
    return value[:limit] or None
