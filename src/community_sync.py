"""Applies a community pattern manifest to ad_patterns rows tagged `source='community'`, honouring
`protected_from_sync`. Nothing here downloads a manifest."""
from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from community_import_scope import (
    DISABLED_CATEGORY_FILTERED, DISABLED_TIER_UNPLACEABLE, PatternSkipped, ScopeLookups, disable_for_sync,
    reenable_for_sync,
)
from config import normalize_segment_category, resolve_community_sync_categories
from pattern_service import PatternService

logger = logging.getLogger('podcast.community_sync')
DEFAULT_CRON = '0 3 * * 0'  # Sunday 3am UTC
SYNC_RETIRED_CODE = 'sync_retired'
SYNC_RETIRED_MESSAGE = 'Community pattern sync has ended. AdSieve sync comes in a later release.'


def apply_manifest(db, manifest: dict[str, Any],
                   fetch_pattern: Callable[[str], dict[str, Any]] | None = None) -> dict[str, int]:
    """Apply manifest entries with local rows fenced off at the database level."""
    with db.community_sync_guard():
        return _apply_manifest(db, manifest, fetch_pattern)


def _apply_manifest(db, manifest: dict[str, Any],
                    fetch_pattern: Callable[[str], dict[str, Any]] | None = None) -> dict[str, int]:
    """Apply manifest entries against ad_patterns. Returns summary counts.

    Handles both manifest shapes:
    - v2 thin index (#400): entries carry `content_hash` + `path`; `fetch_pattern(path)` is called only
      when the hash differs from the row's stored content_hash or the row is new (version is not the control).
    - v1 inline: entries carry `data`; kept for backward compatibility while the published manifest may
      still be v1, applied via the old version-greater-than gate.

    A thin entry without a `fetch_pattern` counts as an error.

    Reconcile: a community_id missing from the manifest is deleted unless protected_from_sync=1 or the
    anti-mass-delete guard trips.

    Tier: a pattern whose network, ad platform or show this instance lacks is skipped and counted in
    `skipped` and `skipped_reasons`; nothing is stored, so a later sync places it once the row exists.
    An existing unprotected row whose update cannot be placed is deactivated (tier_unplaceable) and counted
    in `deactivated`, so the older wider row stops matching; every later sync places it again, unchanged hash or not,
    and reactivates it once it fits.

    Category filter: entries outside community_sync_categories (default all) are skipped on insert/update
    and counted in `filtered`. An existing row outside it is deactivated (category_filtered), not deleted,
    so it reactivates once the category is allowed again.
    """
    ctx = ApplyContext.create(db)

    # Pre-collect manifest community_ids so we can batch the existence lookup
    # instead of running one SELECT per entry.
    incoming_ids: set = set()
    valid_entries = []
    for entry in manifest['patterns']:
        if not isinstance(entry, dict):
            ctx.errors += 1
            continue
        community_id = entry.get('community_id')
        data = entry.get('data')
        content_hash = entry.get('content_hash')
        path = entry.get('path')
        # A thin entry needs content_hash + path; an inline entry needs data.
        if not community_id or (not data and not (content_hash and path)):
            ctx.errors += 1
            continue
        incoming_ids.add(community_id)
        valid_entries.append((community_id, data, content_hash, path, entry.get('version', 1)))

    existing_by_cid = db.find_patterns_by_community_ids(list(incoming_ids))

    for community_id, data, content_hash, path, manifest_version in valid_entries:
        _apply_entry(db, ctx, community_id, data, content_hash, path, manifest_version, fetch_pattern,
                     existing=existing_by_cid.get(community_id))

    _reconcile_absent(db, ctx, incoming_ids, db.get_patterns_by_source('community', active_only=False))
    return ctx.summary()


@dataclass
class ApplyContext:
    """Shared state and counters for one apply run."""
    pattern_service: Any
    lookups: ScopeLookups
    accepted_categories: set
    inserts: int = 0
    updates: int = 0
    deletes: int = 0
    skips: int = 0
    errors: int = 0
    filtered: int = 0
    deactivated: int = 0
    skipped_reasons: Counter = field(default_factory=Counter)

    @classmethod
    def create(cls, db) -> ApplyContext:
        return cls(PatternService(db), ScopeLookups(db),
                   set(resolve_community_sync_categories(db.get_setting('community_sync_categories'))))

    def summary(self) -> dict[str, Any]:
        return {
            'inserted': self.inserts,
            'updated': self.updates,
            'deleted': self.deletes,
            'skipped': self.skips,
            'skipped_reasons': dict(self.skipped_reasons),
            'deactivated': self.deactivated,
            'errors': self.errors,
            'filtered': self.filtered,
        }


_LOOKUP = object()


def _apply_entry(db, ctx: ApplyContext, community_id: str, data: dict | None, content_hash: str | None,
                 path: str | None, version, fetch_pattern, existing=_LOOKUP) -> str:
    """Apply one entry and update ctx; returns inserted, updated, skipped, filtered or error."""
    if existing is _LOOKUP:
        existing = db.find_patterns_by_community_ids([community_id]).get(community_id)
    try:
        return _apply_entry_inner(db, ctx, community_id, data, content_hash, path, version, fetch_pattern, existing)
    except PatternSkipped as e:
        # No row is stored, so the next sync fetches and places it again.
        ctx.skips += 1
        ctx.deactivated += e.deactivated
        ctx.skipped_reasons[e.reason] += 1
        logger.info(f"community_sync: skipped {community_id!r}: {e.reason}")
        return 'skipped'
    except Exception as e:
        ctx.errors += 1
        logger.warning(f"community_sync: failed to apply {community_id!r}: {e}")
        return 'error'


def _apply_entry_inner(db, ctx: ApplyContext, community_id, data, content_hash, path, version, fetch_pattern,
                       existing) -> str:
    pattern_service, lookups, accepted_categories = ctx.pattern_service, ctx.lookups, ctx.accepted_categories
    # Gate on the row's own state, not the incoming manifest entry, so a hash-unchanged
    # row still gets (de)activated without a fetch. A row a sync turned off for its tier is
    # fetched again and placed again even when its hash is unchanged.
    recheck = False
    if existing is not None:
        existing_category = normalize_segment_category(existing.get('category'))
        if existing_category not in accepted_categories:
            ctx.filtered += 1
            disable_for_sync(db, existing, DISABLED_CATEGORY_FILTERED)
            return 'filtered'
        reenable_for_sync(db, existing, DISABLED_CATEGORY_FILTERED)
        recheck = (not existing.get('is_active')
                   and existing.get('disabled_reason') == DISABLED_TIER_UNPLACEABLE
                   and not existing.get('protected_from_sync'))

    if data is not None:
        # v1 inline: apply the embedded body with the version gate.
        category = normalize_segment_category(data.get('category'))
        if existing is None and category not in accepted_categories:
            ctx.filtered += 1
            return 'filtered'
        data_with_version = dict(data)
        data_with_version['community_id'] = community_id
        data_with_version['version'] = version
        if existing is None:
            pattern_service.import_community_pattern(data_with_version, lookups=lookups)
            ctx.inserts += 1
            return 'inserted'
        if not existing.get('protected_from_sync') and (
                recheck or int(version) > int(existing.get('version') or 1)):
            pattern_service.import_community_pattern(data_with_version, recheck=recheck, lookups=lookups)
            ctx.updates += 1
            return 'updated'
        ctx.skips += 1
        return 'skipped'

    # v2 thin: skip protected and hash-unchanged rows WITHOUT fetching.
    if existing is not None:
        if existing.get('protected_from_sync'):
            ctx.skips += 1
            return 'skipped'
        if existing.get('content_hash') == content_hash and not recheck:
            ctx.skips += 1
            return 'skipped'

    if fetch_pattern is None:
        ctx.errors += 1
        return 'error'
    fetched = fetch_pattern(path)
    fetched_category = normalize_segment_category(fetched.get('category'))
    if existing is None and fetched_category not in accepted_categories:
        ctx.filtered += 1
        return 'filtered'
    fetched['community_id'] = community_id
    fetched['version'] = version
    # Store the index's content_hash on the row; the equivalence test
    # pins it to content_hash_for_bytes of the published file, so an
    # unchanged file reads as unchanged next sync.
    fetched['content_hash'] = content_hash
    pattern_service.import_community_pattern(fetched, recheck=recheck, lookups=lookups)
    if existing is None:
        ctx.inserts += 1
        return 'inserted'
    ctx.updates += 1
    return 'updated'


def _reconcile_absent(db, ctx: ApplyContext, incoming_ids: set, community_rows: list[dict]) -> None:
    """Delete unprotected rows absent from incoming_ids, unless that would remove over half of them."""
    # Guard against an empty, truncated or mis-regenerated feed mass-deleting the catalog: with no
    # applicable entries, or a reconcile that would remove over half of the non-protected rows, skip it.
    non_protected_absent = [
        r for r in community_rows
        if r.get('community_id') and r['community_id'] not in incoming_ids
        and not r.get('protected_from_sync')
    ]
    non_protected_total = sum(
        1 for r in community_rows
        if r.get('community_id') and not r.get('protected_from_sync')
    )
    allow_deletes = True
    if non_protected_absent and (
        not incoming_ids
        or (non_protected_total
            and len(non_protected_absent) / non_protected_total > 0.5)
    ):
        allow_deletes = False
        logger.warning(
            "community_sync: refusing to delete %d/%d non-protected community "
            "patterns (incoming_ids=%d); manifest looks empty or truncated. "
            "Skipping delete reconciliation.",
            len(non_protected_absent), non_protected_total, len(incoming_ids),
        )

    for row in community_rows:
        cid = row.get('community_id')
        if not cid or cid in incoming_ids:
            continue
        if row.get('protected_from_sync'):
            ctx.skips += 1
            continue
        if not allow_deletes:
            ctx.skips += 1
            continue
        try:
            db.delete_community_pattern(row['id'])
            ctx.deletes += 1
        except Exception as e:
            ctx.errors += 1
            logger.warning(f"community_sync: failed to delete {cid}: {e}")
