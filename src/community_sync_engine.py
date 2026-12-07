"""Cursor sync of AdSieve patterns from the pattern server; never raises."""
import hashlib
import json
import logging
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta

import community_client
import community_consent
import community_contract
import community_hold
import community_network
import community_reachability
from utils import preview_cache
from community_import_scope import (
    REASON_NO_NETWORK, REASON_NO_PLATFORM, REASON_NO_PLATFORM_SCOPE, ScopeLookups, disable_for_sync,
    reenable_for_sync,
)
from community_sync import REASON_ABSENT, ApplyContext, apply_entry, reconcile_absent
from database.error_text import redact_error
from utils.community_tags import DISABLED_LANGUAGE_FILTERED, DISABLED_TAKEDOWN, PATTERN_SOURCE_COMMUNITY
from utils.language import get_pattern_language
from utils.pattern_catalog import invalidate_pattern_catalog_scope
from utils.pattern_edit import edit_hash
from utils.pattern_merge import is_own
from utils.pattern_tiers import TIER_SHOW
from utils.time import iso_after, utc_now, utc_now_iso

logger = logging.getLogger('podcast.community_sync')

CURSOR_KEY = community_consent.CURSOR_KEY
FULL_PENDING_KEY = community_consent.FULL_PENDING_KEY
LANGUAGES_KEY = 'community_sync_languages'
RETRY_AT_KEY = community_consent.RETRY_AT_KEY
SCOPES_VERSION_KEY = 'community_ad_scopes_version'
SHOW_HASHES_KEY = 'community_show_hashes'
SHOW_STAMP_KEY = 'community_show_stamp'
FAILURES_KEY = 'community_sync_failures'
REJECTED_KEY = 'community_sync_rejected'
REJECTED_RULES_KEY = 'community_sync_rejected_rules'
REJECTION_RULES_VERSION = '2'  # bump when a rule change can accept entries an older build refused
MAX_PAGES_PER_RUN = 1000  # 100 entries per page (contract maximum) x 1000 = 100,000 entries
MAX_RUN_SECONDS = 1800
MAX_REMEMBERED_REJECTIONS = 1000
RETRY_DELAY = timedelta(hours=1)
SYNC_INTERVALS = {'daily': timedelta(days=1), 'weekly': timedelta(days=7)}
_sync_lock = threading.Lock()
PLACEMENT_REASONS = frozenset({REASON_NO_NETWORK, REASON_NO_PLATFORM, REASON_NO_PLATFORM_SCOPE})
REASON_FILTERED_LANGUAGE = 'filtered_language'
_IMPORT_FIELDS = (
    'community_id', 'text_template', 'intro_variants', 'outro_variants', 'avg_duration', 'category', 'sponsor',
    'sponsor_aliases', 'source_language', 'tier', 'network_id', 'ad_platform_id', 'last_confirmed_at',
)


class _SyncCancelled(Exception):
    pass


def _check_receiving(db, base: str) -> None:
    if not community_consent.is_receiving(db) or community_consent.server_url(db) != base:
        raise _SyncCancelled


@dataclass
class _Run:
    full: bool
    languages: set | None
    seen: set = field(default_factory=set)
    own: int = 0
    disabled: int = 0
    marker_writes: int = 0
    pages: int = 0
    touched_ids: set = field(default_factory=set)
    scopes_asked: bool = False
    scopes_failed: bool = False
    entry_errors: bool = False
    error_cursor: int | None = None
    started: float = field(default_factory=lambda: time.monotonic())
    prior_rejected: dict = field(default_factory=dict)
    rejected: dict = field(default_factory=dict)
    catalog_done: bool = False
    retry_at: str | None = None
    removed_reasons: Counter = field(default_factory=Counter)


def content_hash_of(pattern: dict) -> str:
    """sha256 of the imported fields as canonical JSON; a key the importer ignores cannot change it."""
    if isinstance(pattern, dict):
        pattern = {key: pattern[key] for key in _IMPORT_FIELDS if key in pattern}
    raw = json.dumps(pattern, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def to_import_data(pattern: dict) -> dict:
    """A PublicPattern as the data import_community_pattern takes."""
    data = {key: pattern[key] for key in _IMPORT_FIELDS if key in pattern}
    data['content_hash'] = content_hash_of(pattern)
    data['version'] = 1
    return data


def _primary(language) -> str | None:
    if not isinstance(language, str) or not language.strip():
        return None
    return language.strip().lower().replace('_', '-').split('-')[0]


def accepted_languages(db) -> set[str] | None:
    """Primary subtags of the feeds' languages; None (accept all) when a feed has none or no feed exists."""
    languages = set()
    for row in db.get_all_podcast_rows():
        language = _primary(get_pattern_language(db, row['slug']))
        if language is None:
            return None
        languages.add(language)
    return languages or None


def _language_allowed(languages: set | None, pattern: dict) -> bool:
    language = _primary(pattern.get('source_language'))
    return languages is None or language is None or language in languages


def _note_languages(db, languages: set | None) -> None:
    """Recheck unchanged patterns when the accepted languages change."""
    stored = db.get_setting(LANGUAGES_KEY)
    new = 'all' if languages is None else json.dumps(sorted(languages))
    if stored == new:
        return
    if stored is not None:
        db.set_setting(FULL_PENDING_KEY, '1', is_default=False)
    db.set_setting(LANGUAGES_KEY, new, is_default=False)


def _variant_ids(db) -> set[str]:
    rows = db.get_connection().execute(
        'SELECT community_variant_id FROM ad_patterns WHERE community_variant_id IS NOT NULL')
    return {r[0] for r in rows}


def _apply_remove(db, ctx: ApplyContext, run: _Run, row: dict | None, reason: str) -> None:
    """Delete an unprotected community row; a protected one stays with the reason, off on a takedown."""
    if row is None:
        return
    if is_own(row):
        run.own += 1
        return
    if not row.get('protected_from_sync'):
        if db.delete_community_pattern(row['id']):
            ctx.deletes += 1
            run.touched_ids.add(row['id'])
            run.removed_reasons[reason] += 1
        return
    fields = {}
    if row.get('community_removal_reason') != reason:
        fields['community_removal_reason'] = reason
    if reason == 'takedown' and row.get('is_active'):
        fields.update(is_active=0, disabled_reason=DISABLED_TAKEDOWN, disabled_at=utc_now_iso())
        run.disabled += 1
    if fields:
        db.update_community_pattern(row['id'], **fields)
        run.touched_ids.add(row['id'])


def _apply_upsert(db, ctx: ApplyContext, run: _Run, row: dict | None, cid: str, pattern: dict,
                  show_guid: str | None) -> tuple[str | None, str | None]:
    """Apply one upsert; returns the apply_entry outcome (None when set aside) and the pattern's content hash."""
    if row is not None and is_own(row):
        run.own += 1
        return None, None
    if (pattern.get('tier') == TIER_SHOW) != (show_guid is not None):
        ctx.skips += 1
        ctx.skipped_reasons['show_tier_in_log' if show_guid is None else 'not_show_tier'] += 1
        return None, None
    if not _language_allowed(run.languages, pattern):
        if row is None:
            ctx.skips += 1
            ctx.skipped_reasons[REASON_FILTERED_LANGUAGE] += 1
        elif disable_for_sync(db, row, DISABLED_LANGUAGE_FILTERED):
            run.disabled += 1
            run.touched_ids.add(row['id'])
        return None, None
    if row is not None and reenable_for_sync(db, row, DISABLED_LANGUAGE_FILTERED):
        run.touched_ids.add(row['id'])
    data = to_import_data(pattern)
    data['community_id'] = cid
    if show_guid is not None:
        data['show_guid'] = show_guid
    outcome = apply_entry(db, ctx, cid, data['content_hash'], 'public', 1, lambda _path: data, existing=row)
    if outcome in ('inserted', 'updated') and row is not None:
        run.touched_ids.add(row['id'])
    return outcome, data['content_hash']


def _write_marker(db, run: _Run, row: dict, pattern: dict) -> None:
    """Record the server's content on the row; writes only on a change so no snapshot is taken for nothing."""
    changes = {}
    synced = edit_hash(pattern)
    if row.get('community_synced_hash') != synced:
        changes['community_synced_hash'] = synced
    if row.get('community_synced_sponsor') != pattern.get('sponsor'):
        changes['community_synced_sponsor'] = pattern.get('sponsor')
    if row.get('community_synced_language') != pattern.get('source_language'):
        changes['community_synced_language'] = pattern.get('source_language')
    if row.get('community_synced_text') != pattern.get('text_template'):
        changes['community_synced_text'] = pattern.get('text_template')
    if row.get('community_removal_reason'):
        changes['community_removal_reason'] = None
    if changes and db.update_community_pattern(row['id'], **changes):
        run.marker_writes += 1


def _marker_due(row: dict, outcome: str | None, chash: str | None) -> bool:
    """A protected row always records the server's content; others only when theirs is current."""
    if outcome is None:
        return False
    if row.get('protected_from_sync'):
        return True
    return outcome in ('inserted', 'updated') or row.get('content_hash') == chash


def _remember_rejection(run: _Run, cid: str, chash: str) -> None:
    if len(run.rejected) < MAX_REMEMBERED_REJECTIONS:
        run.rejected[cid] = chash


def _apply_page(db, ctx: ApplyContext, run: _Run, changes: list[dict], variant_ids: set[str],
                show_guid: str | None = None) -> None:
    existing = db.find_patterns_by_community_ids([c['community_id'] for c in changes])
    applied: dict[str, tuple] = {}
    for change in changes:
        cid = change['community_id']
        row = existing.get(cid)
        if change['op'] == 'remove':
            run.rejected.pop(cid, None)
            _apply_remove(db, ctx, run, row, str(change.get('reason') or 'other'))
            continue
        pattern = change.get('pattern')
        run.rejected.pop(cid, None)
        if not isinstance(pattern, dict):
            ctx.rejected += 1
            _remember_rejection(run, cid, content_hash_of(pattern))
            continue
        if run.prior_rejected.get(cid) == content_hash_of(pattern):
            _remember_rejection(run, cid, run.prior_rejected[cid])
            continue
        if run.full:
            run.seen.add(cid)
        if cid in variant_ids:
            run.own += 1
            continue
        outcome, chash = _apply_upsert(db, ctx, run, row, cid, pattern, show_guid)
        if outcome == 'rejected':
            _remember_rejection(run, cid, chash)
        applied[cid] = (outcome, chash, pattern, row)
    written = [cid for cid, (outcome, *_rest) in applied.items() if outcome in ('inserted', 'updated')]
    fresh = db.find_patterns_by_community_ids(written) if written else {}
    for cid, (outcome, chash, pattern, before) in applied.items():
        row = fresh.get(cid, before)
        if row is not None and not is_own(row) and _marker_due(row, outcome, chash):
            _write_marker(db, run, row, pattern)


def _stored_scopes_version(db) -> int:
    raw = db.get_setting(SCOPES_VERSION_KEY) or '0'
    return int(raw) if raw.isdigit() else 0


def _refresh_scopes(db, client, base: str, ctx: ApplyContext, run: _Run, body: dict) -> None:
    """Fetch the server's network and platform lists once per run when a page reports a newer version."""
    version = body.get('ad_scopes_version')
    stored = _stored_scopes_version(db)
    if not isinstance(version, int) or isinstance(version, bool) or version <= stored:
        return
    if run.scopes_asked:
        run.scopes_failed = True
        return
    run.scopes_asked = True
    result = client.get_ad_scopes(base)
    _check_receiving(db, base)
    if result.status != 'ok':
        run.scopes_failed = True
        return
    db.apply_server_ad_scopes(result.body)
    received = result.body['ad_scopes_version']
    db.set_setting(SCOPES_VERSION_KEY, str(received), is_default=False)
    run.scopes_failed = received < version
    ctx.lookups = ScopeLookups(db)
    if received > stored and not run.full:
        db.set_setting(FULL_PENDING_KEY, '1', is_default=False)


def _fetch_pages(db, client, base: str, ctx: ApplyContext, run: _Run, since: int):
    """Apply pages from `since`; returns (failed Result or None, last cursor)."""
    variant_ids = _variant_ids(db)
    cursor = since
    while True:
        _check_receiving(db, base)
        if run.pages >= MAX_PAGES_PER_RUN or time.monotonic() - run.started > MAX_RUN_SECONDS:
            return community_client.Result('error', None, None, None, 'sync budget exceeded'), cursor
        result = client.get_changes(base, since)
        _check_receiving(db, base)
        if result.status != 'ok':
            return result, cursor
        body = result.body
        run.pages += 1
        _refresh_scopes(db, client, base, ctx, run, body)
        errors_before = ctx.errors
        _apply_page(db, ctx, run, body['changes'], variant_ids)
        if ctx.errors > errors_before:
            run.entry_errors = True
            if run.error_cursor is None:
                run.error_cursor = since  # a retry resumes here as a delta
        cursor = body['next']
        if run.error_cursor is None and not run.full and (ctx.inserts or ctx.updates or ctx.deletes or run.disabled or run.marker_writes):
            db.set_setting(CURSOR_KEY, str(cursor), is_default=False)
        if not body['has_more']:
            return None, cursor
        if cursor <= since:
            return community_client.Result('error', result.http_status, None, None, 'cursor did not advance'), cursor
        since = cursor


def _show_hash(guid: str) -> str:
    return hashlib.sha256(guid.encode('utf-8')).hexdigest()


def _sync_one_show(db, ctx: ApplyContext, run: _Run, guid: str, slugs: list[str], entry: dict | None,
                   variant_ids: set[str], rows_by_slug: dict[str, list[dict]]) -> None:
    """Apply a show's patterns, then drop the show's community rows the server no longer lists."""
    patterns = [p for p in (entry or {}).get('patterns') or [] if isinstance(p, dict)
                and isinstance(p.get('community_id'), str)]
    changes = [{'op': 'upsert', 'community_id': p['community_id'], 'pattern': p} for p in patterns]
    _apply_page(db, ctx, run, changes, variant_ids, show_guid=guid)
    listed = {p['community_id'] for p in patterns}
    for slug in slugs:
        for row in rows_by_slug.get(slug, ()):
            if row.get('community_id') not in listed:
                _apply_remove(db, ctx, run, row, 'other')


def _show_buckets(db, guids: list[str] | None) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """(slugs by source guid, guids grouped by hash prefix) for the feeds to look up."""
    slugs_by_guid = db.get_slugs_by_source_guid()
    buckets: dict[str, list[str]] = {}
    for guid in slugs_by_guid:
        if guids is None or guid in guids:
            buckets.setdefault(_show_hash(guid)[:4], []).append(guid)
    return slugs_by_guid, buckets


def _lookup_shows(db, client, ctx: ApplyContext, run: _Run, slugs_by_guid: dict[str, list[str]],
                  buckets: dict[str, list[str]], summary: dict, base: str) -> None:
    """Look up each hash prefix and apply what comes back; counts go into `summary`."""
    known = set(json.loads(db.get_setting(SHOW_HASHES_KEY) or '[]')) & {_show_hash(g) for g in slugs_by_guid}
    with db.community_sync_guard():
        variant_ids = _variant_ids(db)
        rows_by_slug: dict[str, list[dict]] = {}
        for row in db.get_patterns_by_source(PATTERN_SOURCE_COMMUNITY, active_only=False):
            if row.get('scope') == 'podcast':
                rows_by_slug.setdefault(row.get('podcast_id'), []).append(row)
        for prefix, bucket in buckets.items():
            _check_receiving(db, base)
            result = client.get_shows(base, prefix)
            _check_receiving(db, base)
            if result.status != 'ok':
                summary['failed'] += 1
                if result.status == 'rate_limited':
                    run.retry_at = result.retry_at
                    if result.retry_at:
                        community_hold.record_hold(db, result.retry_at)
                    break
                continue
            by_hash = {e.get('show_hash'): e for e in result.body.get('shows', []) if isinstance(e, dict)}
            for guid in bucket:
                full_hash = _show_hash(guid)
                _sync_one_show(db, ctx, run, guid, slugs_by_guid[guid], by_hash.get(full_hash), variant_ids,
                               rows_by_slug)
                known.add(full_hash)
                summary['looked_up'] += 1
        db.set_setting(SHOW_HASHES_KEY, json.dumps(sorted(known)), is_default=False)


def _sync_shows(db, client, ctx: ApplyContext, run: _Run, base: str, enabled: bool = True) -> dict:
    """Run show lookups, stopping if consent or the server changes; `enabled` False returns the empty summary."""
    summary = {'looked_up': 0, 'failed': 0}
    if not enabled:
        return summary
    try:
        db.set_setting(SHOW_STAMP_KEY, db.get_source_guid_stamp(), is_default=False)
        slugs_by_guid, buckets = _show_buckets(db, None)
        if buckets:
            _lookup_shows(db, client, ctx, run, slugs_by_guid, buckets, summary, base)
    except _SyncCancelled:
        raise
    except Exception as exc:  # noqa: BLE001 - show lookups must never break the caller
        logger.warning('community show sync crashed: %s', type(exc).__name__)
        summary['failed'] += 1
    return summary


def sync_shows(db, *, client=community_client, guids: list[str] | None = None) -> dict:
    """Look up show-tier patterns for each feed with a source guid; never raises."""
    if not community_consent.is_receiving(db):
        return {'skipped': 'no_consent'}
    summary = {'looked_up': 0, 'failed': 0}
    run = None
    try:
        slugs_by_guid, buckets = _show_buckets(db, guids)
        if not buckets:
            return summary
        ctx = ApplyContext.create(db)
        run = _Run(full=False, languages=accepted_languages(db))
        _lookup_shows(db, client, ctx, run, slugs_by_guid, buckets, summary, community_consent.server_url(db))
        if summary['failed']:
            _schedule_retry(db, run.retry_at)
        summary.update(ctx.summary(), own=run.own, disabled=run.disabled)
    except _SyncCancelled:
        return {'skipped': 'settings_changed'}
    except Exception as exc:  # noqa: BLE001 - show lookups must never break the caller
        logger.warning('community show sync crashed: %s', type(exc).__name__)
        summary['failed'] += 1
    finally:
        if run is not None:
            _drop_caches(db, run)
    return summary


def _stored_rejected(db) -> dict:
    try:
        stored = json.loads(db.get_setting(REJECTED_KEY) or '{}')
    except ValueError:
        return {}
    return stored if isinstance(stored, dict) else {}


def _schedule_retry(db, retry_at: str | None) -> str:
    """Set the next sync attempt to the server's time, or a backed-off delay of at least an hour, capped at the sync interval."""
    if retry_at is None:
        raw = db.get_setting(FAILURES_KEY) or '0'
        failures = (int(raw) if raw.isdigit() else 0) + 1
        db.set_setting(FAILURES_KEY, str(failures), is_default=False)
        cap = SYNC_INTERVALS[community_consent.sync_frequency(db)]
        retry_at = iso_after(min(max(community_hold.backoff_delay(failures), RETRY_DELAY), cap))
    at = retry_at
    db.set_setting(RETRY_AT_KEY, at, is_default=False)
    return at


def _stored_cursor(db) -> int:
    raw = db.get_setting(CURSOR_KEY) or '0'
    return int(raw) if raw.isdigit() else 0


def _fail(db, result, was_full: bool, from_server: bool = True) -> dict:
    """Record a failed run; the cursor stays where it was. A local crash says nothing about the server."""
    held = result.status == 'rate_limited' and result.retry_at
    if held:
        community_hold.record_hold(db, result.retry_at)
    if was_full:
        db.set_setting(FULL_PENDING_KEY, '1', is_default=False)
    if from_server:
        community_reachability.note_result(db, result)
    db.set_setting('community_sync_last_error', redact_error(result.detail or result.status, 200), is_default=False)
    retry_at = _schedule_retry(db, result.retry_at if held else None)
    logger.warning('community sync failed: %s', result.status)
    return {'error': result.status, 'detail': result.detail, 'retryAt': retry_at}


def _succeed(db, ctx: ApplyContext, run: _Run, shows: dict) -> dict:
    summary = ctx.summary()
    changed = ctx.inserts + ctx.updates + ctx.deletes + run.disabled
    summary['rejected'] = len(run.rejected)
    summary.update(own=run.own, disabled=run.disabled, pages=run.pages, mode='full' if run.full else 'delta',
                   removed_reasons=dict(run.removed_reasons), changed=changed, shows=shows)
    now = utc_now_iso()
    for key, value in (
        ('community_sync_last_run', now), ('community_sync_last_success_at', now),
        ('community_sync_last_changed', str(changed)), ('community_sync_last_summary', json.dumps(summary)),
    ):
        db.set_setting(key, value, is_default=False)
    community_reachability.note_reachable(db, True, now)
    for key in ('community_sync_last_error', RETRY_AT_KEY):
        db.clear_setting(key)
    if not run.full and any(ctx.skipped_reasons[r] for r in PLACEMENT_REASONS):
        db.set_setting(FULL_PENDING_KEY, '1', is_default=False)
    if run.rejected:
        db.set_setting(REJECTED_KEY, json.dumps(run.rejected), is_default=False)
        db.set_setting(REJECTED_RULES_KEY, REJECTION_RULES_VERSION, is_default=False)
    else:
        db.clear_setting(REJECTED_KEY)
        db.clear_setting(REJECTED_RULES_KEY)
    if run.entry_errors or run.scopes_failed or shows['failed']:
        _schedule_retry(db, run.retry_at)
    else:
        db.clear_setting(FAILURES_KEY)
    return summary


def _drop_caches(db, run: _Run) -> None:
    invalidate_pattern_catalog_scope()
    preview_cache.drop_cached_slices(list(run.touched_ids))


def _sync(db, client, full: bool, show_lookups: bool = True) -> dict:
    base = community_consent.server_url(db)
    languages = accepted_languages(db)
    _note_languages(db, languages)
    cursor = _stored_cursor(db)
    prior_rejected = _stored_rejected(db)
    if prior_rejected and db.get_setting(REJECTED_RULES_KEY) != REJECTION_RULES_VERSION:
        prior_rejected, full = {}, True  # refused under older rules: forget them and retry in one full sync
    full = full or cursor == 0 or db.get_setting(FULL_PENDING_KEY) == '1'
    run = _Run(full=full, languages=languages, prior_rejected=prior_rejected)
    if not full:
        run.rejected = dict(run.prior_rejected)
    if full:
        db.clear_setting(FULL_PENDING_KEY)  # a flag set during the run survives it
    completed = False
    try:
        with db.community_sync_guard():
            ctx = ApplyContext.create(db)
            failed, last = _fetch_pages(db, client, base, ctx, run, 0 if full else cursor)
            if failed is not None and failed.status == 'cursor_expired' and not run.full:
                run = _Run(full=True, languages=languages, touched_ids=run.touched_ids, started=run.started,
                           prior_rejected=run.prior_rejected)
                db.clear_setting(FULL_PENDING_KEY)
                failed, last = _fetch_pages(db, client, base, ctx, run, 0)
            if failed is not None:
                return _fail(db, failed, run.full)
            server_changed = run.full and db.get_setting(community_consent.SERVER_CHANGED_KEY) == '1'
            if run.full:
                _check_receiving(db, base)
                rows = [r for r in db.get_patterns_by_source(PATTERN_SOURCE_COMMUNITY, active_only=False)
                        if r.get('scope') != 'podcast']
                before = ctx.deletes
                reconcile_absent(db, ctx, run.seen, rows, server_changed=server_changed)
                run.removed_reasons[REASON_ABSENT] += ctx.deletes - before
            with db.settings_transaction():  # a server change cannot slip in between the check and the writes
                _check_receiving(db, base)
                if server_changed:
                    db.clear_setting(community_consent.SERVER_CHANGED_KEY)
                db.set_setting(CURSOR_KEY, str(last if run.error_cursor is None else run.error_cursor),
                               is_default=False)
            run.catalog_done = True
            # A delta-only run skips the show buckets; a full run still looks them up.
            shows = _sync_shows(db, client, ctx, run, base, enabled=show_lookups or run.full)
            summary = _succeed(db, ctx, run, shows)
            completed = True
            return summary
    except _SyncCancelled:
        if run.full and not run.catalog_done:
            db.set_setting(FULL_PENDING_KEY, '1', is_default=False)
        return {'skipped': 'settings_changed'}
    except Exception as exc:  # noqa: BLE001 - a sync must never break its caller
        logger.warning('community sync crashed: %s', type(exc).__name__)
        return _fail(db, community_client.Result('error', None, None, None, f'sync failed: {type(exc).__name__}'),
                     run.full, from_server=False)
    finally:
        _drop_caches(db, run)
        if completed:
            _refresh_network(db, client)


def _refresh_network(db, client) -> None:
    """Refresh the network sponsor list and stats once a sync completed; a failure here never touches the sync result."""
    try:
        community_network.refresh(db, client)
    except Exception as exc:  # noqa: BLE001 - the sync already succeeded
        logger.warning('community network refresh failed: %s', type(exc).__name__)


def sync_now(db, *, client=community_client, full: bool = False) -> dict:
    """Sync AdSieve patterns once; returns the run summary or an error dict, never raises."""
    return _sync_once(db, client, full, True)


def _sync_once(db, client, full: bool, show_lookups: bool) -> dict:
    if not community_consent.is_receiving(db):
        return {'skipped': 'no_consent'}
    try:
        community_contract.refresh(db, client)
        return _sync(db, client, full, show_lookups)
    except Exception as exc:  # noqa: BLE001 - the contract is never to raise
        logger.warning('community sync could not start: %s', type(exc).__name__)
        return {'error': 'error', 'detail': f'sync failed: {type(exc).__name__}'}


def sync_running() -> bool:
    return _sync_lock.locked()


def sync_inline(db, *, client=community_client) -> dict | None:
    """Run one delta-only sync (changes read, no show lookups) on the calling thread; None when another sync holds the lock."""
    if not _sync_lock.acquire(blocking=False):
        return None
    try:
        return _sync_once(db, client, False, False)
    finally:
        _sync_lock.release()


def _background_sync(db, client, full: bool, guids: list[str] | None) -> None:
    try:
        if guids is not None:
            sync_shows(db, client=client, guids=guids)
        else:
            sync_now(db, client=client, full=full)
    except Exception as exc:  # noqa: BLE001 - a background sync must never take its thread down loudly
        logger.warning('background community sync failed: %s', type(exc).__name__)
    finally:
        _sync_lock.release()


def start_sync(db, *, full: bool = False, client=community_client, guids: list[str] | None = None) -> bool:
    """Run a sync on the `adsieve-sync` thread and return at once; False when one is already running."""
    if not _sync_lock.acquire(blocking=False):
        return False
    try:
        threading.Thread(target=_background_sync, args=(db, client, full, guids), name='adsieve-sync',
                         daemon=True).start()
    except Exception:  # noqa: BLE001
        _sync_lock.release()
        logger.warning('could not start the community sync thread')
        return False
    return True


def _unlooked_guids(db) -> list[str]:
    known = set(json.loads(db.get_setting(SHOW_HASHES_KEY) or '[]'))
    return [g for g in db.get_slugs_by_source_guid() if _show_hash(g) not in known]


def community_sync_tick(db, client=community_client) -> str | None:
    """Start a sync thread when one is due; returns 'sync' or 'shows', never blocks or raises into the scheduler."""
    if not community_consent.is_receiving(db):
        return None
    now = utc_now()
    due = community_consent.sync_due(db, now)
    if due.at <= now:
        return 'sync' if start_sync(db, client=client) else None
    if due.held:
        return None
    stamp = db.get_source_guid_stamp()
    if stamp == db.get_setting(SHOW_STAMP_KEY):
        return None
    new_guids = _unlooked_guids(db)
    if new_guids and not start_sync(db, client=client, guids=new_guids):
        return None
    db.set_setting(SHOW_STAMP_KEY, stamp, is_default=False)
    return 'shows' if new_guids else None
