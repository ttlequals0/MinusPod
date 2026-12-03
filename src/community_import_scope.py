"""Maps the sharing tier of an incoming community pattern to a local scope, or refuses it."""
import re
from functools import cached_property
from typing import NamedTuple

from utils.community_tags import (  # noqa: F401
    DISABLED_CATEGORY_FILTERED, DISABLED_LANGUAGE_FILTERED, DISABLED_TIER_UNPLACEABLE,
)
from utils.pattern_tiers import TIER_ALL, TIER_AD_PLATFORM, TIER_ID_FIELDS, TIER_NETWORK, TIER_SHOW
from utils.source_guid import declared_guid
from utils.time import utc_now_iso

_ID_RE = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')

REASON_UNKNOWN_TIER = 'unknown_tier'
REASON_INVALID_ID = 'invalid_tier_id'
REASON_NO_NETWORK = 'network_not_on_instance'
REASON_NO_PLATFORM = 'platform_not_on_instance'
REASON_NO_SHOW = 'show_not_on_instance'
REASON_NO_PLATFORM_SCOPE = 'platform_scope_unavailable'


class PatternRejected(ValueError):
    """The pattern fails this instance's rules for any server copy; retrying it unchanged cannot succeed."""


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


class ScopeLookups:
    """Network ids, platform ids and show guids read once and shared by a batch of imports."""

    def __init__(self, db):
        self._db = db

    @cached_property
    def network_ids(self) -> set[str]:
        return self._db.get_ad_scope_ids('networks')

    @cached_property
    def platform_ids(self) -> set[str]:
        return self._db.get_ad_scope_ids('platforms')

    @cached_property
    def slugs_by_guid(self) -> dict[str, list[str]]:
        return self._db.get_slugs_by_source_guid()


def disable_for_sync(db, row: dict, reason: str) -> bool:
    """Turn an active community row off for a sync reason; True when it was active."""
    if not row.get('is_active'):
        return False
    db.update_community_pattern(row['id'], is_active=0, disabled_reason=reason, disabled_at=utc_now_iso())
    return True


def reenable_fields(row: dict, reason: str) -> dict:
    """The update that turns a row back on when a sync disabled it for `reason`, else nothing; a downvoted row stays off."""
    if row.get('is_active') or row.get('disabled_reason') != reason or row.get('community_vote') == 'down':
        return {}
    return {'is_active': 1, 'disabled_reason': None, 'disabled_at': None}


def reenable_for_sync(db, row: dict, reason: str) -> bool:
    """Turn a row back on when a sync disabled it for `reason`; True when it did."""
    fields = reenable_fields(row, reason)
    if fields:
        db.update_community_pattern(row['id'], **fields)
    return bool(fields)


def _valid_id(value) -> bool:
    return isinstance(value, str) and _ID_RE.fullmatch(value) is not None


def _valid_guid(value) -> bool:
    return isinstance(value, str) and declared_guid(value) == value


def resolve_import_scope(db, data: dict, lookups: ScopeLookups | None = None) -> LocalScope:
    """The local scope for a pattern's tier; a tier this instance cannot place raises PatternSkipped.

    A missing tier is the all tier; a show tier with several feeds on one guid goes to the oldest.
    `lookups` is shared across a batch, else read fresh.
    """
    lookups = lookups or ScopeLookups(db)
    tier = data.get('tier')
    tier_id = data.get('tier_id')
    if tier is None or tier == TIER_ALL:
        return LocalScope('global')
    field = TIER_ID_FIELDS.get(tier) if isinstance(tier, str) else None
    if field and field in data:
        if tier_id is not None and tier_id != data[field]:
            raise PatternSkipped(REASON_INVALID_ID)
        tier_id = data[field]
    if tier == TIER_NETWORK:
        if not _valid_id(tier_id):
            raise PatternSkipped(REASON_INVALID_ID)
        if tier_id not in lookups.network_ids:
            raise PatternSkipped(REASON_NO_NETWORK)
        return LocalScope('network', network_id=tier_id)
    if tier == TIER_AD_PLATFORM:
        if not _valid_id(tier_id):
            raise PatternSkipped(REASON_INVALID_ID)
        if tier_id not in lookups.platform_ids:
            raise PatternSkipped(REASON_NO_PLATFORM)
        if not db.platform_scope_ready():
            raise PatternSkipped(REASON_NO_PLATFORM_SCOPE)
        return LocalScope('platform', dai_platform=tier_id)
    if tier == TIER_SHOW:
        if not _valid_guid(tier_id):
            raise PatternSkipped(REASON_INVALID_ID)
        slugs = lookups.slugs_by_guid.get(tier_id)
        if not slugs:
            raise PatternSkipped(REASON_NO_SHOW)
        return LocalScope('podcast', podcast_id=slugs[0])
    raise PatternSkipped(REASON_UNKNOWN_TIER)
