"""Maps the sharing tier of an incoming community pattern to a local scope, or refuses it."""
import re
from typing import NamedTuple

from utils.pattern_tiers import TIER_ALL, TIER_AD_PLATFORM, TIER_NETWORK, TIER_SHOW
from utils.source_guid import declared_guid

_ID_RE = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')

REASON_UNKNOWN_TIER = 'unknown_tier'
REASON_INVALID_ID = 'invalid_tier_id'
REASON_NO_NETWORK = 'network_not_on_instance'
REASON_NO_PLATFORM = 'platform_not_on_instance'
REASON_NO_SHOW = 'show_not_on_instance'
REASON_NO_PLATFORM_SCOPE = 'platform_scope_unavailable'
DISABLED_TIER_UNPLACEABLE = 'tier_unplaceable'


class PatternSkipped(Exception):
    """The pattern cannot be placed on this instance; `reason` is a stable code counted by the sync."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason
        self.deactivated = False


class LocalScope(NamedTuple):
    scope: str
    podcast_id: str | None = None
    network_id: str | None = None
    dai_platform: str | None = None


def _valid_id(value) -> bool:
    return isinstance(value, str) and _ID_RE.fullmatch(value) is not None


def _valid_guid(value) -> bool:
    return isinstance(value, str) and declared_guid(value) == value


def resolve_import_scope(db, data: dict) -> LocalScope:
    """The local scope for a pattern's tier; a tier this instance cannot place raises PatternSkipped.

    A missing tier is the all tier. The id is checked for shape before any lookup. A pattern holds one show,
    so a show tier with several feeds on one guid goes to the oldest.
    """
    tier = data.get('tier')
    tier_id = data.get('tier_id')
    if tier is None or tier == TIER_ALL:
        return LocalScope('global')
    if tier == TIER_NETWORK:
        if not _valid_id(tier_id):
            raise PatternSkipped(REASON_INVALID_ID)
        if tier_id not in {i for i, _ in db.get_ad_scope_names('networks')}:
            raise PatternSkipped(REASON_NO_NETWORK)
        return LocalScope('network', network_id=tier_id)
    if tier == TIER_AD_PLATFORM:
        if not _valid_id(tier_id):
            raise PatternSkipped(REASON_INVALID_ID)
        if tier_id not in {i for i, _ in db.get_ad_scope_names('platforms')}:
            raise PatternSkipped(REASON_NO_PLATFORM)
        if not db.platform_scope_ready():
            raise PatternSkipped(REASON_NO_PLATFORM_SCOPE)
        return LocalScope('platform', dai_platform=tier_id)
    if tier == TIER_SHOW:
        if not _valid_guid(tier_id):
            raise PatternSkipped(REASON_INVALID_ID)
        slugs = db.get_podcast_slugs_by_source_guid(tier_id)
        if not slugs:
            raise PatternSkipped(REASON_NO_SHOW)
        return LocalScope('podcast', podcast_id=slugs[0])
    raise PatternSkipped(REASON_UNKNOWN_TIER)
