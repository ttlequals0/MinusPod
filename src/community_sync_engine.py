"""Cursor sync of AdSieve patterns from the pattern server; never raises."""
import hashlib
import json
import logging
import secrets
import threading
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta

import community_client
import community_consent
import community_hold
from utils import preview_cache
from community_import_scope import (
    DISABLED_LANGUAGE_FILTERED, REASON_NO_NETWORK, REASON_NO_PLATFORM, REASON_NO_PLATFORM_SCOPE, ScopeLookups,
    disable_for_sync, reenable_for_sync,
)
from community_sync import ApplyContext, _apply_entry, _reconcile_absent
from database.error_text import redact_error
from database.settings import registry_default
from utils.community_tags import DISABLED_TAKEDOWN, PATTERN_SOURCE_COMMUNITY
from utils.language import get_pattern_language
from utils.pattern_catalog import invalidate_pattern_catalog_scope
from utils.pattern_edit import edit_hash
from utils.pattern_merge import is_own
from utils.pattern_tiers import TIER_SHOW
from utils.community_tags import SYNC_FREQUENCIES
from utils.time import ISO_FORMAT, parse_iso_utc, utc_now, utc_now_iso

logger = logging.getLogger('podcast.community_sync')

CURSOR_KEY = community_consent.CURSOR_KEY
FULL_PENDING_KEY = community_consent.FULL_PENDING_KEY
LANGUAGES_KEY = 'community_sync_languages'
RETRY_AT_KEY = 'community_sync_retry_at'
SCOPES_VERSION_KEY = 'community_ad_scopes_version'
SHOW_HASHES_KEY = 'community_show_hashes'
RETRY_DELAY = timedelta(hours=1)
_sync_lock = threading.Lock()
PLACEMENT_REASONS = frozenset({REASON_NO_NETWORK, REASON_NO_PLATFORM, REASON_NO_PLATFORM_SCOPE})
REASON_FILTERED_LANGUAGE = 'filtered_language'
_IMPORT_FIELDS = (
    'community_id', 'text_template', 'intro_variants', 'outro_variants', 'avg_duration', 'category', 'sponsor',
    'sponsor_aliases', 'sponsor_tags', 'source_language', 'tier', 'network_id', 'ad_platform_id', 'last_confirmed_at',
)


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
    scopes_failed: bool = False
    removed_reasons: Counter = field(default_factory=Counter)

    def wrote(self, ctx: ApplyContext) -> bool:
        return bool(ctx.inserts or ctx.updates or ctx.deletes or self.disabled or self.marker_writes)


def content_hash_of(pattern: dict) -> str:
    """sha256 of the public pattern as canonical JSON; changes whenever the server's copy changes."""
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
    """Primary language subtags of the subscribed feeds; None (accept all) when a feed has no fixed language or none exist."""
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
    """Store the accepted set; a language added since the last sync asks for a full sync."""
    stored = db.get_setting(LANGUAGES_KEY)
    new = 'all' if languages is None else json.dumps(sorted(languages))
    if stored == new:
        return
    if stored is not None:
        old = None if stored == 'all' else set(json.loads(stored))
        if old is not None and (languages is None or bool(languages - old)):
            db.set_setting(FULL_PENDING_KEY, '1', is_default=False)
    db.set_setting(LANGUAGES_KEY, new, is_default=False)


def server_url(db) -> str:
    return db.get_setting('community_server_url') or registry_default('community_server_url')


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
                  show_guid: str | None) -> str | None:
    """Apply one upsert; returns the _apply_entry outcome, or None when the pattern was set aside."""
    if row is not None and is_own(row):
        run.own += 1
        return None
    if (pattern.get('tier') == TIER_SHOW) != (show_guid is not None):
        ctx.skips += 1
        ctx.skipped_reasons['show_tier_in_log' if show_guid is None else 'not_show_tier'] += 1
        return None
    if not _language_allowed(run.languages, pattern):
        if row is None:
            ctx.skips += 1
            ctx.skipped_reasons[REASON_FILTERED_LANGUAGE] += 1
        elif disable_for_sync(db, row, DISABLED_LANGUAGE_FILTERED):
            run.disabled += 1
            run.touched_ids.add(row['id'])
        return None
    if row is not None and reenable_for_sync(db, row, DISABLED_LANGUAGE_FILTERED):
        run.touched_ids.add(row['id'])
    data = to_import_data(pattern)
    data['community_id'] = cid
    if show_guid is not None:
        data['show_guid'] = show_guid
    outcome = _apply_entry(db, ctx, cid, None, data['content_hash'], 'public', 1, lambda _path: data, existing=row)
    if outcome in ('inserted', 'updated') and row is not None:
        run.touched_ids.add(row['id'])
    return outcome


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


def _marker_due(row: dict, outcome: str | None, pattern: dict) -> bool:
    """A protected row keeps its own content, so it always records the server's; others only when their content is current."""
    if outcome is None:
        return False
    if row.get('protected_from_sync'):
        return True
    return outcome in ('inserted', 'updated') or row.get('content_hash') == content_hash_of(pattern)


def _apply_page(db, ctx: ApplyContext, run: _Run, changes: list[dict], variant_ids: set[str],
                show_guid: str | None = None) -> None:
    existing = db.find_patterns_by_community_ids([c['community_id'] for c in changes])
    applied: dict[str, tuple[str | None, dict]] = {}
    for change in changes:
        cid = change['community_id']
        row = existing.get(cid)
        if change['op'] == 'remove':
            _apply_remove(db, ctx, run, row, str(change.get('reason') or 'other'))
            continue
        pattern = change.get('pattern')
        if not isinstance(pattern, dict):
            ctx.errors += 1
            continue
        if run.full:
            run.seen.add(cid)
        if cid in variant_ids:
            run.own += 1
            continue
        outcome = _apply_upsert(db, ctx, run, row, cid, pattern, show_guid)
        applied[cid] = (outcome, pattern)
    if not applied:
        return
    for cid, row in db.find_patterns_by_community_ids(list(applied)).items():
        outcome, pattern = applied[cid]
        if not is_own(row) and _marker_due(row, outcome, pattern):
            _write_marker(db, run, row, pattern)


def _page_changes(body: dict) -> list[dict]:
    return [c for c in body['changes'] if isinstance(c, dict)]


def _stored_scopes_version(db) -> int:
    raw = db.get_setting(SCOPES_VERSION_KEY) or '0'
    return int(raw) if raw.isdigit() else 0


def _refresh_scopes(db, client, base: str, ctx: ApplyContext, run: _Run, body: dict) -> None:
    """Fetch the server's network and platform lists when a page reports a newer version; a failure is retried next sync."""
    version = body.get('ad_scopes_version')
    if run.scopes_failed or not isinstance(version, int) or isinstance(version, bool) \
            or version <= _stored_scopes_version(db):
        return
    result = client.get_ad_scopes(base)
    if result.status != 'ok':
        run.scopes_failed = True
        return
    db.apply_server_ad_scopes(result.body)
    db.set_setting(SCOPES_VERSION_KEY, str(max(version, result.body['ad_scopes_version'])), is_default=False)
    ctx.lookups = ScopeLookups(db)
    if not run.full:
        db.set_setting(FULL_PENDING_KEY, '1', is_default=False)


def _fetch_pages(db, client, base: str, ctx: ApplyContext, run: _Run, since: int):
    """Apply pages from `since`; returns (failed Result or None, last cursor)."""
    variant_ids = _variant_ids(db)
    cursor = since
    while True:
        result = client.get_changes(base, since)
        if result.status != 'ok':
            return result, cursor
        body = result.body
        run.pages += 1
        _refresh_scopes(db, client, base, ctx, run, body)
        _apply_page(db, ctx, run, _page_changes(body), variant_ids)
        cursor = body['next']
        if not run.full and run.wrote(ctx):
            db.set_setting(CURSOR_KEY, str(cursor), is_default=False)
        if not body['has_more']:
            return None, cursor
        if cursor <= since:
            return community_client.Result('error', result.http_status, None, None, 'cursor did not advance'), cursor
        since = cursor


def _show_hash(guid: str) -> str:
    return hashlib.sha256(guid.encode('utf-8')).hexdigest()


def _sync_one_show(db, ctx: ApplyContext, run: _Run, guid: str, slugs: list[str], entry: dict | None,
                   variant_ids: set[str]) -> None:
    """Apply a show's patterns, then drop the show's community rows the server no longer lists."""
    patterns = [p for p in (entry or {}).get('patterns') or [] if isinstance(p, dict)
                and isinstance(p.get('community_id'), str)]
    changes = [{'op': 'upsert', 'community_id': p['community_id'], 'pattern': p} for p in patterns]
    _apply_page(db, ctx, run, changes, variant_ids, show_guid=guid)
    listed = {p['community_id'] for p in patterns}
    for row in db.get_patterns_by_source(PATTERN_SOURCE_COMMUNITY, active_only=False):
        if row.get('scope') == 'podcast' and row.get('podcast_id') in slugs and row.get('community_id') not in listed:
            _apply_remove(db, ctx, run, row, 'other')


def sync_shows(db, *, client=community_client, guids: list[str] | None = None, ctx: ApplyContext | None = None,
               run: _Run | None = None) -> dict:
    """Look up show-tier patterns by hash prefix for each feed with a source guid; never raises."""
    if not community_consent.is_receiving(db):
        return {'skipped': 'no_consent'}
    summary = {'looked_up': 0, 'failed': 0}
    try:
        slugs_by_guid = db.get_slugs_by_source_guid()
        wanted = [g for g in slugs_by_guid if guids is None or g in guids]
        buckets: dict[str, list[str]] = {}
        for guid in wanted:
            buckets.setdefault(_show_hash(guid)[:4], []).append(guid)
        if not buckets:
            return summary
        base = server_url(db)
        own_ctx = ctx is None
        ctx = ctx or ApplyContext.create(db)
        run = run or _Run(full=False, languages=accepted_languages(db))
        known = set(json.loads(db.get_setting(SHOW_HASHES_KEY) or '[]')) & {_show_hash(g) for g in slugs_by_guid}
        with db.community_sync_guard():
            variant_ids = _variant_ids(db)
            for prefix, bucket in buckets.items():
                result = client.get_shows(base, prefix)
                if result.status != 'ok':
                    summary['failed'] += 1
                    if result.status == 'rate_limited' and result.retry_at:
                        community_hold.record_hold(db, result.retry_at)
                    continue
                by_hash = {e.get('show_hash'): e for e in result.body.get('shows', []) if isinstance(e, dict)}
                for guid in bucket:
                    full_hash = _show_hash(guid)
                    _sync_one_show(db, ctx, run, guid, slugs_by_guid[guid], by_hash.get(full_hash), variant_ids)
                    known.add(full_hash)
                    summary['looked_up'] += 1
            db.set_setting(SHOW_HASHES_KEY, json.dumps(sorted(known)), is_default=False)
        if own_ctx:
            if summary['failed'] and not summary['looked_up']:
                db.set_setting(RETRY_AT_KEY, (utc_now() + RETRY_DELAY).strftime(ISO_FORMAT), is_default=False)
            _drop_caches(db, run)
            summary.update(ctx.summary(), own=run.own, disabled=run.disabled)
    except Exception as exc:  # noqa: BLE001 - show lookups must never break the caller
        logger.warning('community show sync crashed: %s', type(exc).__name__)
        summary['failed'] += 1
    return summary


def _stored_cursor(db) -> int:
    raw = db.get_setting(CURSOR_KEY) or '0'
    return int(raw) if raw.isdigit() else 0


def _fail(db, result, was_full: bool) -> dict:
    """Record a failed run; the cursor stays where it was."""
    retry_at = (utc_now() + RETRY_DELAY).strftime(ISO_FORMAT)
    if result.status == 'rate_limited' and result.retry_at:
        community_hold.record_hold(db, result.retry_at)
        retry_at = result.retry_at
    if was_full:
        db.set_setting(FULL_PENDING_KEY, '1', is_default=False)
    db.set_setting('community_server_reachable', '0', is_default=False)
    db.set_setting('community_server_checked_at', utc_now_iso(), is_default=False)
    db.set_setting('community_sync_last_error', redact_error(result.detail or result.status, 200), is_default=False)
    db.set_setting(RETRY_AT_KEY, retry_at, is_default=False)
    logger.warning('community sync failed: %s', result.status)
    return {'error': result.status, 'detail': result.detail, 'retryAt': retry_at}


def _succeed(db, ctx: ApplyContext, run: _Run, shows: dict) -> dict:
    summary = ctx.summary()
    changed = ctx.inserts + ctx.updates + ctx.deletes + run.disabled
    summary.update(own=run.own, disabled=run.disabled, pages=run.pages, mode='full' if run.full else 'delta',
                   removed_reasons=dict(run.removed_reasons), changed=changed, shows=shows)
    now = utc_now_iso()
    for key, value in (
        ('community_sync_last_run', now), ('community_sync_last_success_at', now),
        ('community_sync_last_changed', str(changed)), ('community_sync_last_summary', json.dumps(summary)),
        ('community_server_reachable', '1'), ('community_server_checked_at', now),
    ):
        db.set_setting(key, value, is_default=False)
    for key in ('community_sync_last_error', RETRY_AT_KEY):
        db.clear_setting(key)
    if not run.full and any(ctx.skipped_reasons[r] for r in PLACEMENT_REASONS):
        db.set_setting(FULL_PENDING_KEY, '1', is_default=False)
    return summary


def _drop_caches(db, run: _Run) -> None:
    invalidate_pattern_catalog_scope()
    preview_cache.drop_cached_slices(list(run.touched_ids))


def _sync(db, client, full: bool) -> dict:
    base = server_url(db)
    languages = accepted_languages(db)
    _note_languages(db, languages)
    cursor = _stored_cursor(db)
    full = full or cursor == 0 or db.get_setting(FULL_PENDING_KEY) == '1'
    run = _Run(full=full, languages=languages)
    if full:
        db.clear_setting(FULL_PENDING_KEY)  # a flag set during the run survives it
    try:
        with db.community_sync_guard():
            ctx = ApplyContext.create(db)
            failed, last = _fetch_pages(db, client, base, ctx, run, 0 if full else cursor)
            if failed is not None and failed.status == 'cursor_expired' and not run.full:
                run = _Run(full=True, languages=languages, touched_ids=run.touched_ids)
                db.clear_setting(FULL_PENDING_KEY)
                failed, last = _fetch_pages(db, client, base, ctx, run, 0)
            if failed is not None:
                return _fail(db, failed, run.full)
            if run.full:
                rows = [r for r in db.get_patterns_by_source(PATTERN_SOURCE_COMMUNITY, active_only=False)
                        if r.get('scope') != 'podcast']
                before = ctx.deletes
                _reconcile_absent(db, ctx, run.seen, rows)
                run.removed_reasons['absent_from_server'] += ctx.deletes - before
            db.set_setting(CURSOR_KEY, str(last), is_default=False)
            shows = sync_shows(db, client=client, ctx=ctx, run=run)
            return _succeed(db, ctx, run, shows)
    except Exception as exc:  # noqa: BLE001 - a sync must never break its caller
        logger.warning('community sync crashed: %s', type(exc).__name__)
        return _fail(db, community_client.Result('error', None, None, None, f'sync failed: {type(exc).__name__}'),
                     run.full)
    finally:
        _drop_caches(db, run)


def sync_now(db, *, client=community_client, full: bool = False) -> dict:
    """Sync AdSieve patterns once; returns the run summary or an error dict, never raises."""
    if not community_consent.is_receiving(db):
        return {'skipped': 'no_consent'}
    try:
        return _sync(db, client, full)
    except Exception as exc:  # noqa: BLE001 - the contract is never to raise
        logger.warning('community sync could not start: %s', type(exc).__name__)
        return {'error': 'error', 'detail': f'sync failed: {type(exc).__name__}'}


def sync_running() -> bool:
    return _sync_lock.locked()


def sync_inline(db, *, client=community_client) -> dict | None:
    """Run one delta sync on the calling thread; None when another sync already holds the lock."""
    if not _sync_lock.acquire(blocking=False):
        return None
    try:
        return sync_now(db, client=client)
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


def _slot(db) -> int:
    """The instance's minute-of-week slot, created on first use."""
    raw = db.get_setting(community_consent.SLOT_KEY)
    if raw is None or not raw.isdigit():
        raw = str(secrets.randbelow(community_consent.SLOTS_PER_WEEK))
        db.set_setting(community_consent.SLOT_KEY, raw, is_default=False)
    return int(raw)


def _schedule_due(db, now) -> bool:
    frequency = db.get_setting('community_sync_frequency')
    due = community_consent.next_sync_at(frequency if frequency in SYNC_FREQUENCIES else 'daily', _slot(db),
                                         db.get_setting('community_sync_last_success_at') or None, now)
    return now >= due


def _unlooked_guids(db) -> list[str]:
    known = set(json.loads(db.get_setting(SHOW_HASHES_KEY) or '[]'))
    return [g for g in db.get_slugs_by_source_guid() if _show_hash(g) not in known]


def community_sync_tick(db, client=community_client) -> str | None:
    """Start a sync thread when one is due; returns 'sync' or 'shows', never blocks or raises into the scheduler."""
    if not community_consent.is_receiving(db):
        return None
    now = utc_now()
    retry_at = parse_iso_utc(db.get_setting(RETRY_AT_KEY))
    if retry_at is not None and now < retry_at:
        return None
    if (retry_at is not None or not db.get_setting('community_sync_last_success_at')
            or db.get_setting(FULL_PENDING_KEY) == '1' or _schedule_due(db, now)):
        return 'sync' if start_sync(db, client=client) else None
    new_guids = _unlooked_guids(db)
    if new_guids:
        return 'shows' if start_sync(db, client=client, guids=new_guids) else None
    return None
