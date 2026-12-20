"""Thread-safe connection state of the Culvert relay client."""
import threading
from enum import Enum
from typing import NamedTuple

from utils.time import utc_now_iso

MAX_IDLE_EXPIRY_DAYS = 3650


def clamp_idle_expiry_days(value) -> int | None:
    """A positive int capped at MAX_IDLE_EXPIRY_DAYS; None for anything else, so stored or relayed junk cannot reach date math."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return min(value, MAX_IDLE_EXPIRY_DAYS)


class State(str, Enum):
    DISABLED = 'disabled'
    CONNECTING = 'connecting'
    CONNECTED = 'connected'
    RECONNECTING = 'reconnecting'
    OFFLINE = 'offline'
    LIMITED = 'limited'
    ADDRESS_LOST = 'address_lost'
    SECRET_REJECTED = 'secret_rejected'
    IN_USE_ELSEWHERE = 'in_use_elsewhere'
    VERSION_NOT_SUPPORTED = 'version_not_supported'


class Snapshot(NamedTuple):
    state: State
    last_error: str | None  # short code, never carries a secret
    last_connected_at: str | None
    idle_expiry_days: int | None  # from the last ready frame
    rotation_pending: bool = False  # a secret rotation whose outcome is not settled
    relay_contract: str | None = None  # contract version from the last ready frame


class CulvertStatus:
    """Holds the state, last error code, last connect time and the relay's idle expiry."""

    def __init__(self, state: State = State.DISABLED):
        self._lock = threading.Lock()
        self._state = state
        self._last_error = None
        self._last_connected_at = None
        self._idle_expiry_days = None
        self._rotation_pending = False
        self._relay_contract = None

    def set(self, state: State, error: str | None = None) -> None:
        with self._lock:
            self._state = state
            if error is not None:
                self._last_error = error

    def connected(self, idle_expiry_days: int | None, relay_contract: str | None = None) -> None:
        with self._lock:
            self._state = State.CONNECTED
            self._last_connected_at = utc_now_iso()
            self._idle_expiry_days = idle_expiry_days
            self._relay_contract = relay_contract

    def set_rotation_pending(self, pending: bool) -> None:
        with self._lock:
            self._rotation_pending = pending

    def restore(self, last_connected_at: str | None, idle_expiry_days: int | None,
                relay_contract: str | None = None) -> None:
        """Seed the connection history persisted by an earlier process; live values are kept."""
        with self._lock:
            if self._last_connected_at is None:
                self._last_connected_at = last_connected_at
                self._idle_expiry_days = idle_expiry_days
                self._relay_contract = relay_contract

    def forget_connection(self) -> None:
        """Drop the history of an address that no longer exists."""
        with self._lock:
            self._last_connected_at = None
            self._idle_expiry_days = None
            self._relay_contract = None
            self._last_error = None

    def snapshot(self) -> Snapshot:
        with self._lock:
            return Snapshot(self._state, self._last_error, self._last_connected_at, self._idle_expiry_days,
                            self._rotation_pending, self._relay_contract)
