"""Audiobookshelf sync: create a podcast per feed and hand each finished episode to Audiobookshelf.

One direction only. A pass reconciles what MinusPod publishes against the podcasts and episodes already
handed over, so nothing depends on event hooks.
"""
import logging
import re
from datetime import datetime, timezone
from email.utils import format_datetime
from urllib.parse import urlsplit

import audiobookshelf_client
from base_url import configured_base_url
from community_hold import backoff_delay
from config import episode_matches_feed_filters
from database.error_text import redact_error
from database.settings import registry_bool, registry_current_value, registry_int
from feed_build_support import active_feed_key, storage
from local_feed_builder import _channel_artwork_url
from sync_common import (
    FEED_KINDS, SettingsSnapshot, UrlReasonError, clear_if_set, enabled_feed_kinds, field_error,  # noqa: F401
    run_exclusive, set_text,
)
from utils.episode_paths import episode_public_url, published_episode_version
from utils.opml import modified_feed_url
from utils.time import iso_after, parse_iso_utc, utc_now_iso

logger = logging.getLogger(__name__)

LOCK_NAME = '.audiobookshelf_sync.lock'
# A recents feed has no episodes of its own, so it has no switch here.
KIND_SWITCHES = {kind: f'abs_sync_{kind}' for kind in FEED_KINDS if kind != 'recents'}
PUSH_BATCH = 50
DIR_NAME_MAX = 100
# Errors that end a pass for the whole account; only a settings change lifts them.
STOPPING_ERRORS = frozenset({'token_refused', 'server_redirected', 'token_unreadable', 'library_missing'})
FAILURE_ERRORS = {'auth': 'token_refused', 'redirect': 'server_redirected', 'bad_request': 'bad_request',
                  'not_found': 'not_found'}
# Matches /episodes/<slug>/<episode_id>[-v<N>].<ext>; host and query are ignored.
_EPISODE_PATH = re.compile(r'/episodes/(?P<slug>[^/]+)/(?P<episode_id>[^/]+?)(?:-v\d+)?\.[A-Za-z0-9]+$')
_UNSAFE_DIR_CHARS = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]+')


class _StopPass(Exception):
    """An error that ends the whole pass; the code is what gets recorded."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def server_url_text(value, resolve: bool = True) -> str:
    """Normalised storage text for a server URL ('' stays empty); ValueError when invalid."""
    if not isinstance(value, str):
        raise ValueError('must be a string')
    value = value.strip()
    reason = audiobookshelf_client.valid_server_url(value, resolve) if value else None
    if reason:
        raise UrlReasonError(reason)
    return audiobookshelf_client.normalize_server_url(value) if value else ''


def saved_server(db) -> str:
    server = registry_current_value(db, 'abs_server_url') or ''
    return audiobookshelf_client.normalize_server_url(server) if server else ''


def credentials(db) -> tuple[str, str] | None:
    """Saved (server, api key) when both are set and the key decrypts."""
    server = registry_current_value(db, 'abs_server_url') or ''
    token = db.get_secret('abs_api_key') or ''
    return (server, token) if server and token else None


def _blocked_reason(db) -> str | None:
    """Static blockers only; the stored key is not decrypted here."""
    server = registry_current_value(db, 'abs_server_url') or ''
    if (not server or not (registry_current_value(db, 'abs_library_id') or '')
            or not (registry_current_value(db, 'abs_folder_id') or '') or not db.get_setting('abs_api_key')):
        return 'not_configured'
    if audiobookshelf_client.valid_server_url(server, resolve=False) is not None:
        return 'invalid_server_url'
    return None if configured_base_url(db).strip() else 'base_url_unset'


def _text(db, key: str) -> str | None:
    return db.get_setting(key) or None


def status(db) -> dict:
    """State, blocked reason and run history for the settings page."""
    blocked = None
    last_error = _text(db, 'abs_last_error')
    if not registry_bool(db, 'abs_enabled'):
        state = 'off'
    else:
        blocked = _blocked_reason(db) or ('token_unreadable' if last_error == 'token_unreadable' else None)
        if blocked:
            state = 'blocked'
        elif last_error:
            state = 'error'
        elif not _text(db, 'abs_last_success_at'):
            state = 'pending'
        else:
            state = 'idle'
    return {
        'state': state,
        'blockedReason': blocked,
        'enabledAt': _text(db, 'abs_enabled_at'),
        'lastSuccessAt': _text(db, 'abs_last_success_at'),
        'lastError': last_error,
        'nextAttemptAt': _text(db, 'abs_next_attempt_at'),
        'counts': db.abs_counts(),
    }


def episode_key(url: str) -> tuple[str, str] | None:
    """(slug, episode id) of a MinusPod enclosure URL, ignoring host, query and the -vN suffix."""
    try:
        match = _EPISODE_PATH.search(urlsplit(url).path)
    except ValueError:
        return None
    return (match.group('slug'), match.group('episode_id')) if match else None


def directory_name(title: str | None, slug: str) -> str:
    """A filesystem-safe folder name from the feed title, falling back to the slug."""
    name = ' '.join(_UNSAFE_DIR_CHARS.sub(' ', title or '').split()).strip(' .')[:DIR_NAME_MAX].strip(' .')
    return name or slug


def _eligible_by_feed(db, enabled_at: str, kinds: set[str]) -> dict[str, list[dict]]:
    """Servable episodes finished since the enable time and not yet handed over, grouped by feed slug."""
    grouped: dict[str, list[dict]] = {}
    for ep in db.abs_candidate_episodes(enabled_at, sorted(kinds)):
        if published_episode_version(ep) is None:
            continue
        if ep.get('title_skip_action') == 'hide' and episode_matches_feed_filters(ep, ep):
            continue
        grouped.setdefault(ep['slug'], []).append(ep)
    return grouped


def _episode_payload(ep: dict, enclosure_url: str) -> dict:
    published = parse_iso_utc(ep.get('published_at'))
    number = ep.get('episode_number')
    return {
        'title': ep.get('title') or '', 'subtitle': '', 'description': ep.get('description') or '',
        'enclosure': {'url': enclosure_url, 'type': 'audio/mpeg', 'length': str(ep.get('processed_size_bytes') or 0)},
        'pubDate': format_datetime(published) if published else '',
        'publishedAt': int(published.timestamp() * 1000) if published else 0,
        'season': '', 'episode': '' if number is None else str(number), 'episodeType': ep.get('episode_type') or '',
    }


def _fail(result) -> str:
    """The error code for a failed client call; auth and redirect end the whole pass."""
    code = FAILURE_ERRORS.get(result.kind, 'server_unreachable')
    if result.kind in ('auth', 'redirect') or (result.kind == 'retry' and result.status is None):
        raise _StopPass(code)
    return code


class _Pass:
    """State of one reconcile pass: the server, the published base URL and what has happened so far."""

    def __init__(self, db, server: str, token: str, base_url: str):
        self.db = db
        self.server = server
        self.token = token
        self.base_url = base_url
        self.key = active_feed_key(db)
        self.library_id = registry_current_value(db, 'abs_library_id') or ''
        self.folder_id = registry_current_value(db, 'abs_folder_id') or ''
        self.keep = registry_int(db, 'abs_max_episodes_to_keep')
        self.errors: list[str] = []
        self.created = self.pushed = self.updated = self.removed = 0
        self.dropped: set[str] = set()
        self._folder_path: str | None = None

    def feed_url(self, slug: str) -> str:
        return modified_feed_url(self.base_url, slug, self.key)

    def folder_path(self) -> str:
        if self._folder_path is None:
            result = audiobookshelf_client.list_podcast_libraries(self.server, self.token)
            if not result.ok:
                raise _FeedError(_fail(result))
            folders = next((lib['folders'] for lib in result.data if lib['id'] == self.library_id), [])
            path = next((f['path'] for f in folders if f['id'] == self.folder_id), '')
            if not path:
                raise _StopPass('library_missing')
            self._folder_path = path.rstrip('/')
        return self._folder_path

    def remove_gone(self, row: dict) -> None:
        if registry_bool(self.db, 'abs_remove_on_delete'):
            result = audiobookshelf_client.delete_item(self.server, self.token, row['library_item_id'])
            if not result.ok and result.kind != 'not_found':
                raise _FeedError(_fail(result))
            self.removed += 1
        self.db.abs_drop_podcast(row['slug'], with_pushed=True)

    def fix_feed_url(self, row: dict) -> None:
        desired = self.feed_url(row['slug'])
        result = audiobookshelf_client.update_feed_url(self.server, self.token, row['library_item_id'], desired)
        if result.kind == 'not_found':
            self.db.abs_drop_podcast(row['slug'])
            self.dropped.add(row['slug'])
        elif result.ok:
            self.db.abs_set_feed_url(row['slug'], desired)
            self.updated += 1
        else:
            raise _FeedError(_fail(result))

    def ensure_podcast(self, slug: str, title: str | None) -> str:
        """The library item id for a feed: the saved one, an existing item with the same feed URL, or a new podcast."""
        feed_url = self.feed_url(slug)
        found = audiobookshelf_client.find_item_by_feed_url(self.server, self.token, self.library_id, feed_url)
        if not found.ok:
            raise _FeedError(_fail(found))
        item_id = found.data
        if item_id is None:
            item_id = self._create(slug, title, feed_url)
            self.created += 1
        self.db.abs_save_podcast(slug, item_id, self.library_id, feed_url)
        return item_id

    def _create(self, slug: str, title: str | None, feed_url: str) -> str:
        podcast = self.db.get_podcast_by_slug(slug) or {}
        metadata = {'title': podcast.get('title_override') or podcast.get('title') or title or slug,
                    'author': podcast.get('author') or '', 'description': podcast.get('description') or '',
                    'feedUrl': feed_url, 'language': podcast.get('language_override') or ''}
        image_url = _channel_artwork_url(slug, self.base_url, self.key, storage, podcast)
        if image_url:
            metadata['imageUrl'] = image_url
        folder = self.folder_path()
        name = directory_name(title, slug)
        for candidate in (name, f'{name} ({slug})'):
            result = audiobookshelf_client.create_podcast(
                self.server, self.token, self.library_id, self.folder_id, f'{folder}/{candidate}', metadata, self.keep)
            if result.ok:
                return result.data
            if result.kind != 'bad_request':
                break
        raise _FeedError(_fail(result))

    def push(self, slug: str, item_id: str, episodes: list[dict]) -> None:
        """Hand over the episodes Audiobookshelf has neither stored nor queued."""
        have = audiobookshelf_client.get_item_episode_urls(self.server, self.token, item_id)
        if not have.ok:
            if have.kind == 'not_found':
                self.db.abs_drop_podcast(slug)
                return
            raise _FeedError(_fail(have))
        queued = audiobookshelf_client.get_queued_download_urls(self.server, self.token, item_id)
        if not queued.ok:
            raise _FeedError(_fail(queued))
        present = {k for k in map(episode_key, [*have.data, *queued.data]) if k}
        already = [ep['episode_id'] for ep in episodes if (slug, ep['episode_id']) in present]
        todo = [ep for ep in episodes if (slug, ep['episode_id']) not in present]
        for start in range(0, len(todo), PUSH_BATCH):
            batch = todo[start:start + PUSH_BATCH]
            payload = [_episode_payload(ep, episode_public_url(
                self.base_url, slug, ep['episode_id'], published_episode_version(ep), key=self.key)) for ep in batch]
            result = audiobookshelf_client.download_episodes(self.server, self.token, item_id, payload)
            if not result.ok:
                if result.kind == 'not_found':
                    self.db.abs_drop_podcast(slug)
                    return
                raise _FeedError(_fail(result))
            self.db.abs_record_pushed(slug, [ep['episode_id'] for ep in batch])
            self.pushed += len(batch)
        if already:
            self.db.abs_record_pushed(slug, already)


class _FeedError(Exception):
    """A failure confined to one feed; the pass goes on with the others."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _finish(db, errors: list[str], stop: str | None) -> None:
    if stop in STOPPING_ERRORS:
        set_text(db, 'abs_last_error', redact_error(stop))
        clear_if_set(db, 'abs_next_attempt_at')
        return
    if errors:
        attempts = db.get_setting_int('abs_attempts') + 1
        set_text(db, 'abs_attempts', attempts)
        set_text(db, 'abs_next_attempt_at', iso_after(backoff_delay(attempts)))
        set_text(db, 'abs_last_error', redact_error(errors[0]))
        return
    if db.get_setting_int('abs_attempts'):
        set_text(db, 'abs_attempts', 0)
    clear_if_set(db, 'abs_next_attempt_at', 'abs_last_error')
    set_text(db, 'abs_last_success_at', utc_now_iso())


def _outcome(ran: bool, ok: bool, detail: str, run: '_Pass | None' = None) -> dict:
    return {'ran': ran, 'ok': ok, 'detail': detail, 'created': run.created if run else 0,
            'pushed': run.pushed if run else 0, 'updated': run.updated if run else 0,
            'removed': run.removed if run else 0}


def _run(db) -> dict:
    snap = SettingsSnapshot(db.abs_settings())
    if not registry_bool(snap, 'abs_enabled'):
        return _outcome(False, False, 'disabled')
    blocked = _blocked_reason(db)
    if blocked:
        return _outcome(False, False, blocked)
    enabled_at = snap.rows.get('abs_enabled_at')
    if not enabled_at:
        set_text(db, 'abs_enabled_at', utc_now_iso())  # an enable that bypassed the route pushes nothing already finished
        return _outcome(True, True, 'ok')
    server, token = registry_current_value(snap, 'abs_server_url'), db.get_secret('abs_api_key')
    if not token:
        set_text(db, 'abs_last_error', 'token_unreadable')
        return _outcome(False, False, 'token_unreadable')
    identity = f"{audiobookshelf_client.normalize_server_url(server)}\n{snap.rows.get('abs_library_id') or ''}"
    if snap.rows.get('abs_identity') != identity:
        db.abs_clear_all()  # saved podcasts belong to another server or library
        set_text(db, 'abs_identity', identity)
    run = _Pass(db, server, token, configured_base_url(db).strip())
    rows = db.abs_podcast_rows()
    saved = {r['slug']: r for r in rows if not r['gone']}
    eligible = _eligible_by_feed(db, enabled_at, enabled_feed_kinds(snap, KIND_SWITCHES))
    stop = None
    try:
        for row in rows:
            work = run.remove_gone if row['gone'] else (
                run.fix_feed_url if row['feed_url'] != run.feed_url(row['slug']) else None)
            if work:
                _guarded(run, work, row['slug'], row)
        for slug, episodes in eligible.items():
            row = None if slug in run.dropped else saved.get(slug)
            _guarded(run, _feed_push, slug, run, row, slug, episodes)
    except _StopPass as exc:
        stop = exc.code
        run.errors.insert(0, exc.code)
    _finish(db, run.errors, stop)
    ok = not run.errors
    return _outcome(True, ok, 'ok' if ok else run.errors[0], run)


def _guarded(run: _Pass, call, slug: str, *args) -> None:
    """Run one feed's work; a feed-level failure is recorded and the pass moves on."""
    try:
        call(*args)
    except _FeedError as exc:
        run.errors.append(f'{exc.code}:{slug}')
        logger.warning('Audiobookshelf sync for feed %s failed: %s', slug, exc.code)


def _feed_push(run: _Pass, row: dict | None, slug: str, episodes: list[dict]) -> None:
    item_id = row['library_item_id'] if row else run.ensure_podcast(slug, episodes[0].get('podcast_title'))
    run.push(slug, item_id, episodes)


def reconcile(db) -> dict:
    """One pass: create missing podcasts, hand over finished episodes, fix feed URLs and handle deleted feeds."""
    return run_exclusive(LOCK_NAME, lambda: _run(db), lambda: _outcome(False, False, 'already running'))


def audiobookshelf_tick(db=None) -> None:
    """Background tick: run a pass unless the integration is off, a retry is not yet due or a settings change is awaited."""
    if db is None:
        from main_app import db as app_db  # main_app imports this module at load, so a top-level import cycles
        db = app_db
    snap = SettingsSnapshot(db.abs_settings())
    if not registry_bool(snap, 'abs_enabled'):
        return
    next_attempt = parse_iso_utc(snap.rows.get('abs_next_attempt_at') or None)
    if next_attempt:
        if datetime.now(timezone.utc) < next_attempt:
            return
    elif snap.rows.get('abs_last_error') in STOPPING_ERRORS:
        return
    reconcile(db)
