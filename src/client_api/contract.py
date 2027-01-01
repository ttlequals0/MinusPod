"""The client contract version, and the limits the contract fixes."""
import re

# An integer separate from the server version; it changes only with a breaking change to the client API.
CONTRACT_VERSION = 1
# True until the RFC closes.
CONTRACT_STABLE = False
# Version of the JSON in a pairing QR code.
QR_FORMAT_VERSION = 1

# A device ID is URL-safe: it appears in a path segment.
DEVICE_ID_RE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}')


def valid_device_id(value) -> bool:
    return isinstance(value, str) and DEVICE_ID_RE.fullmatch(value) is not None
