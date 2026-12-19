"""Culvert instance identity: route token, instance secret and slug key, kept as encrypted secrets."""
import re
import secrets
from enum import Enum
from typing import NamedTuple

from secrets_crypto import is_available as crypto_available

ROUTE_TOKEN_KEY = 'culvert_route_token'
INSTANCE_SECRET_KEY = 'culvert_instance_secret'
SLUG_KEY_KEY = 'culvert_slug_key'
IDENTITY_KEYS = (ROUTE_TOKEN_KEY, INSTANCE_SECRET_KEY, SLUG_KEY_KEY)
_HEX64 = re.compile(r'[0-9a-f]{64}')


class IdentityState(str, Enum):
    OK = 'ok'
    MISSING = 'missing'  # none of the three is stored
    PARTIAL = 'partial'  # some are stored and some are not
    UNREADABLE = 'unreadable'  # a stored value cannot be decrypted or is malformed


class Identity(NamedTuple):
    route_token: str
    instance_secret: str
    slug_key: str


class IdentityResult(NamedTuple):
    state: IdentityState
    identity: Identity | None = None


class IdentityError(Exception):
    """Base class for identity operations that cannot proceed."""


class CryptoUnavailableError(IdentityError):
    """Secret encryption is not set up, so the identity cannot be stored."""


class IdentityStateError(IdentityError):
    """The stored identity is not usable for this operation."""

    def __init__(self, state: IdentityState):
        super().__init__(f'culvert identity is {state.value}')
        self.state = state


def _new_value() -> str:
    return secrets.token_hex(32)


def load_identity(db) -> IdentityResult:
    """Read the three values; never creates or repairs anything."""
    present = [bool(db.get_setting(key)) for key in IDENTITY_KEYS]
    if not any(present):
        return IdentityResult(IdentityState.MISSING)
    if not all(present):
        return IdentityResult(IdentityState.PARTIAL)
    values = [db.get_secret(key) for key in IDENTITY_KEYS]
    if not all(isinstance(v, str) and _HEX64.fullmatch(v) for v in values):
        return IdentityResult(IdentityState.UNREADABLE)
    return IdentityResult(IdentityState.OK, Identity(*values))


def _store(db, values: dict[str, str]) -> None:
    for key, value in values.items():
        db.set_secret(key, value)


def ensure_identity(db) -> IdentityResult:
    """Create the identity only when all three values are missing; any other state is returned as found."""
    if not crypto_available():
        raise CryptoUnavailableError('secret encryption is not set up')
    with db.settings_transaction():
        result = load_identity(db)
        if result.state is not IdentityState.MISSING:
            return result
        _store(db, {key: _new_value() for key in IDENTITY_KEYS})
    return load_identity(db)


def reset_identity(db) -> IdentityResult:
    """Replace all three values, whatever state they are in."""
    if not crypto_available():
        raise CryptoUnavailableError('secret encryption is not set up')
    with db.settings_transaction():
        _store(db, {key: _new_value() for key in IDENTITY_KEYS})
    return load_identity(db)


def rotate_secret(db) -> IdentityResult:
    """Replace only the instance secret; needs a complete, readable identity."""
    if not crypto_available():
        raise CryptoUnavailableError('secret encryption is not set up')
    with db.settings_transaction():
        state = load_identity(db).state
        if state is not IdentityState.OK:
            raise IdentityStateError(state)
        _store(db, {INSTANCE_SECRET_KEY: _new_value()})
    return load_identity(db)
