"""Culvert contract version: the relay's version is compatible when the major matches and its minor is not older."""
from typing import NamedTuple

from utils.contract_version import version_compatible

PINNED_CONTRACT_VERSION = '0.1.0'
REASON_MISMATCH = 'contract_mismatch'


class Paused(NamedTuple):
    reason: str
    relay: str
    pinned: str


def contract_compatible(relay, pinned: str = PINNED_CONTRACT_VERSION) -> bool | None:
    """True or False for a known relay version; None when it is missing or malformed."""
    return version_compatible(relay, pinned)


def paused_reason(relay, pinned: str = PINNED_CONTRACT_VERSION) -> Paused | None:
    """The pause for a definitely incompatible relay; an unknown or malformed version never pauses."""
    if contract_compatible(relay, pinned) is False:
        return Paused(REASON_MISMATCH, relay, pinned)
    return None
