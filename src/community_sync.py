"""Applies synced community patterns to ad_patterns rows tagged `source='community'`, honouring
`protected_from_sync`. Nothing here downloads a pattern."""
from __future__ import annotations

import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from community_import_scope import (
    DISABLED_CATEGORY_FILTERED, DISABLED_TIER_UNPLACEABLE, PatternRejected, PatternSkipped, ScopeLookups, disable_for_sync,
    reenable_for_sync,
)
from config import normalize_segment_category, resolve_community_sync_categories
from pattern_service import PatternService
from utils.pattern_edit import edit_state

logger = logging.getLogger('podcast.community_sync')

REASON_ABSENT = 'absent_from_server'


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
    rejected: int = 0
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
            'rejected': self.rejected,
            'filtered': self.filtered,
        }


_LOOKUP = object()


def apply_entry(db, ctx: ApplyContext, community_id: str, content_hash: str | None,
                path: str | None, version, fetch_pattern, existing=_LOOKUP) -> str:
    """Apply one entry and update ctx; returns inserted, updated, skipped, filtered, rejected or error."""
    if existing is _LOOKUP:
        existing = db.find_patterns_by_community_ids([community_id]).get(community_id)
    try:
        return _apply_entry_inner(db, ctx, community_id, content_hash, path, version, fetch_pattern, existing)
    except PatternSkipped as e:
        # No row is stored, so the next sync fetches and places it again.
        ctx.skips += 1
        ctx.deactivated += e.deactivated
        ctx.skipped_reasons[e.reason] += 1
        logger.info(f"community_sync: skipped {community_id!r}: {e.reason}")
        return 'skipped'
    except PatternRejected as e:
        ctx.rejected += 1
        logger.warning(f"community_sync: not applied {community_id!r}: {e}")
        return 'rejected'
    except Exception as e:
        ctx.errors += 1
        logger.warning(f"community_sync: failed to apply {community_id!r}: {e}")
        return 'error'


def _apply_entry_inner(db, ctx: ApplyContext, community_id, content_hash, path, version, fetch_pattern,
                       existing) -> str:
    pattern_service, lookups, accepted_categories = ctx.pattern_service, ctx.lookups, ctx.accepted_categories
    # Gate on the row's own state, not the incoming entry, so a hash-unchanged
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

    # Skip protected and hash-unchanged rows without fetching.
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
    # Store the entry's content_hash so an unchanged pattern reads as unchanged next sync.
    fetched['content_hash'] = content_hash
    pattern_service.import_community_pattern(fetched, recheck=recheck, lookups=lookups)
    if existing is None:
        ctx.inserts += 1
        return 'inserted'
    ctx.updates += 1
    return 'updated'


def reconcile_absent(db, ctx: ApplyContext, incoming_ids: set, community_rows: list[dict],
                     server_changed: bool = False) -> None:
    """Delete unprotected rows absent from incoming_ids, unless that would remove over half of them.

    After a server change the half guard is off and protected or edited rows stay with a removal reason.
    """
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
    if non_protected_absent and not server_changed and (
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
        if row.get('protected_from_sync') or (server_changed and edit_state(row) == 'edited'):
            ctx.skips += 1
            if server_changed and row.get('community_removal_reason') != REASON_ABSENT:
                db.update_community_pattern(row['id'], community_removal_reason=REASON_ABSENT)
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
