"""Feed-only listener port parsing; no Flask import so gunicorn.conf.py can load it."""
import os


def parse_feed_port(raw, main_port=None):
    """Return the feed port as an int, or None when unset or empty; raise ValueError when invalid."""
    value = (raw or '').strip()
    if not value:
        return None
    port = int(value) if value.isascii() and value.lstrip('-').isdigit() else 0
    if not 1 <= port <= 65535:
        raise ValueError(f"MINUSPOD_FEED_PORT must be a port number from 1 to 65535, got {value!r}")
    if main_port is not None and port == main_port:
        raise ValueError("MINUSPOD_FEED_PORT must differ from MINUSPOD_PORT")
    return port


def configured_feed_port():
    """The feed port from the environment, or None when the feed listener is off."""
    return parse_feed_port(os.environ.get('MINUSPOD_FEED_PORT'))
