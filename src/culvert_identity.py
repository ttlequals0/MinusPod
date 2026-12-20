"""Culvert instance identity: route token, instance secret and slug key, kept as encrypted secrets.

A secret rotation in progress is a fourth encrypted value, the pending secret, kept until its outcome is known.
"""
import re
import secrets
from enum import Enum
from typing import NamedTuple

from secrets_crypto import is_available as crypto_available

ROUTE_TOKEN_KEY = 'culvert_route_token'
INSTANCE_SECRET_KEY = 'culvert_instance_secret'
SLUG_KEY_KEY = 'culvert_slug_key'
PENDING_SECRET_KEY = 'culvert_pending_secret'
IDENTITY_KEYS = (ROUTE_TOKEN_KEY, INSTANCE_SECRET_KEY, SLUG_KEY_KEY)
HEX64 = re.compile(r'[0-9a-f]{64}')


class IdentityState(str, Enum):
    OK = 'ok'
    MISSING = 'missing'  # none of the three is stored
    PARTIAL = 'partial'  # some are stored and some are not
    UNREADABLE = 'unreadable'  # a stored value cannot be decrypted or is malformed


class PendingState(str, Enum):
    NONE = 'none'
    PRESENT = 'present'
    UNREADABLE = 'unreadable'  # stored but cannot be decrypted or is malformed; never replaced or cleared


class Identity(NamedTuple):
    route_token: str
    instance_secret: str
    slug_key: str


class IdentityResult(NamedTuple):
    state: IdentityState
    identity: Identity | None = None
    pending: str | None = None  # the secret of a rotation whose outcome is not known yet
    pending_state: PendingState = PendingState.NONE


class IdentityError(Exception):
    """Base class for identity operations that cannot proceed."""


class CryptoUnavailableError(IdentityError):
    """Secret encryption is not set up, so the identity cannot be stored."""


class IdentityStateError(IdentityError):
    """The stored identity is not usable for this operation."""

    def __init__(self, state: IdentityState):
        super().__init__(f'culvert identity is {state.value}')
        self.state = state


class RotationPendingError(IdentityError):
    """A rotation is already pending, or its stored secret cannot be read."""

    def __init__(self, pending_state: PendingState):
        super().__init__(f'culvert rotation is {pending_state.value}')
        self.pending_state = pending_state


class RotationMismatchError(IdentityError):
    """The stored pending secret is not the one being committed."""


def _new_value() -> str:
    return secrets.token_hex(32)


def _load_pending(db, source) -> tuple[str | None, PendingState]:
    raw = source.get_setting(PENDING_SECRET_KEY)
    if not raw:
        return None, PendingState.NONE
    value = db.decode_secret(raw)
    if isinstance(value, str) and HEX64.fullmatch(value):
        return value, PendingState.PRESENT
    return None, PendingState.UNREADABLE


def identity_exists(db) -> bool:
    """True when any of the three values is stored; nothing is decrypted."""
    return any(db.get_setting(key) for key in IDENTITY_KEYS)


def load_identity(db, rows=None) -> IdentityResult:
    """Read the three values and any pending secret, each row once; never creates or repairs anything.

    rows is a SettingRows already read in one query; None reads each row from db.
    """
    source = rows or db
    pending, pending_state = _load_pending(db, source)
    raws = [source.get_setting(key) for key in IDENTITY_KEYS]
    present = [bool(raw) for raw in raws]
    if not any(present):
        return IdentityResult(IdentityState.MISSING, None, pending, pending_state)
    if not all(present):
        return IdentityResult(IdentityState.PARTIAL, None, pending, pending_state)
    values = [db.decode_secret(raw) for raw in raws]
    if not all(isinstance(v, str) and HEX64.fullmatch(v) for v in values):
        return IdentityResult(IdentityState.UNREADABLE, None, pending, pending_state)
    return IdentityResult(IdentityState.OK, Identity(*values), pending, pending_state)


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
    """Replace all three values, whatever state they are in; a pending secret belongs to the old address."""
    if not crypto_available():
        raise CryptoUnavailableError('secret encryption is not set up')
    with db.settings_transaction():
        _store(db, {key: _new_value() for key in IDENTITY_KEYS})
        db.clear_setting(PENDING_SECRET_KEY)
    return load_identity(db)


def _ready_for_rotation(db) -> IdentityResult:
    """The loaded identity, or the error that stops a rotation step; call inside a settings transaction."""
    if not crypto_available():
        raise CryptoUnavailableError('secret encryption is not set up')
    result = load_identity(db)
    if result.state is not IdentityState.OK:
        raise IdentityStateError(result.state)
    return result


def begin_rotation(db) -> str:
    """Store a new candidate secret as pending and return it; the instance secret is not touched."""
    with db.settings_transaction():
        result = _ready_for_rotation(db)
        if result.pending_state is not PendingState.NONE:
            raise RotationPendingError(result.pending_state)
        candidate = _new_value()
        db.set_secret(PENDING_SECRET_KEY, candidate)
    return candidate


def commit_rotation(db, secret: str) -> None:
    """Make the pending secret the instance secret; a repeat after a commit is a no-op."""
    with db.settings_transaction():
        result = _ready_for_rotation(db)
        if result.pending_state is PendingState.NONE and result.identity.instance_secret == secret:
            return
        if result.pending != secret:
            raise RotationMismatchError('the stored pending secret differs')
        db.set_secret(INSTANCE_SECRET_KEY, secret)
        db.clear_setting(PENDING_SECRET_KEY)


def abort_rotation(db) -> None:
    """Drop the pending secret after the relay is known to still hold the instance secret."""
    with db.settings_transaction():
        _ready_for_rotation(db)
        db.clear_setting(PENDING_SECRET_KEY)
