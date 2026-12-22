"""Audiobookshelf sync, one direction: reconcile published episodes against what was already handed over."""
import logging
import re
from datetime import datetime, timezone
from email.utils import format_datetime
from typing import NamedTuple
from urllib.parse import urlsplit

import audiobookshelf_client
from base_url import configured_base_url
from community_hold import backoff_delay
from culvert_urls import RemoteAddress, remote_slug
from config import episode_matches_feed_filters
from database.error_text import redact_error
from database.settings import registry_bool, registry_current_value, registry_int
from feed_build_support import active_feed_key, storage
from local_feed_builder import _channel_artwork_url
from sync_common import (
    CULVERT_INACTIVE, FEED_KINDS, SettingsSnapshot, UrlReasonError, clear_if_set, culvert_warning, enabled_feed_kinds,
    pushes_remote, reset_retry, retry_gate, run_exclusive, schedule_retry, set_text, slug_key_of, sync_state,
    text_setting, wanted_remote,
)
from utils.episode_paths import episode_public_url, published_episode_version
from utils.opml import modified_feed_url
from utils.sync_http import normalize_server_url
from utils.time import iso_after, parse_iso_utc, utc_now_iso

logger = logging.getLogger(__name__)

LOCK_NAME = '.audiobookshelf_sync.lock'
# A recents feed has no episodes of its own, so it has no switch here.
KIND_SWITCHES = {kind: f'abs_sync_{kind}' for kind in FEED_KINDS if kind != 'recents'}
PUSH_BATCH = 50
TRIM_BATCH = 50  # deletions per podcast and pass; the podcast is read again before the next batch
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
    return normalize_server_url(value) if value else ''


def saved_server(db) -> str:
    server = registry_current_value(db, 'abs_server_url') or ''
    return normalize_server_url(server) if server else ''


def credentials(db) -> tuple[str, str] | None:
    """Saved (server, api key) when both are set and the key decrypts."""
    server = registry_current_value(db, 'abs_server_url') or ''
    token = db.get_secret('abs_api_key') or ''
    return (server, token) if server and token else None


def _config_blocker(src) -> str | None:
    """Static blockers read from a settings snapshot or the db; the stored key is not decrypted."""
    server = registry_current_value(src, 'abs_server_url') or ''
    if (not server or not (registry_current_value(src, 'abs_library_id') or '')
            or not (registry_current_value(src, 'abs_folder_id') or '') or not src.get_setting('abs_api_key')):
        return 'not_configured'
    return 'invalid_server_url' if audiobookshelf_client.valid_server_url(server, resolve=False) is not None else None


def _blocked_reason(db) -> str | None:
    if pushes_remote(db, 'abs_address'):
        return _config_blocker(db)
    return _config_blocker(db) or (None if configured_base_url(db).strip() else 'base_url_unset')


def status(db) -> dict:
    """State, blocked reason and run history for the settings page."""
    last_error = text_setting(db, 'abs_last_error')
    enabled = registry_bool(db, 'abs_enabled')
    blocked = enabled and (_blocked_reason(db) or ('token_unreadable' if last_error == 'token_unreadable' else None))
    if enabled and not last_error:
        last_error = next((f"{t['last_error']}:{t['slug']}" for t in _pending_trims(db, db) if t['last_error']), None)
    return {
        'state': sync_state(enabled, blocked or None, last_error, lambda: not text_setting(db, 'abs_last_success_at')),
        'blockedReason': blocked or None,
        'warning': culvert_warning(db, 'abs_address') if enabled else None,
        'enabledAt': text_setting(db, 'abs_enabled_at'),
        'lastSuccessAt': text_setting(db, 'abs_last_success_at'),
        'lastError': last_error,
        'nextAttemptAt': text_setting(db, 'abs_next_attempt_at'),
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


def _pending_trims(db, src) -> list[dict]:
    """Podcasts whose episode limit is still to be applied; empty while the option is off."""
    if not registry_bool(src, 'abs_enforce_episode_limit'):
        return []
    return db.abs_pending_trims(sorted(enabled_feed_kinds(src, KIND_SWITCHES)))


def _trim_due(row: dict) -> bool:
    next_attempt = parse_iso_utc(row['next_attempt_at'])
    return next_attempt is None or datetime.now(timezone.utc) >= next_attempt


def _episode_keys(podcast: dict) -> dict[str, tuple]:
    """Audiobookshelf episode id to the (slug, episode id) its URL names, for MinusPod URLs only."""
    keys = {ep['id']: episode_key(ep['url']) for ep in podcast['episodes']}
    return {abs_id: key for abs_id, key in keys.items() if key}


def _delivered_in(keys: dict[str, tuple], episode_ids: set[str]) -> dict[str, str]:
    """Audiobookshelf episode id to MinusPod episode id, for the given episodes the podcast has."""
    return {abs_id: key[1] for abs_id, key in keys.items() if key[1] in episode_ids}


def _sent_by_minuspod(keys: dict[str, tuple], slugs: set[str], pushed: set[str]) -> set[str]:
    """Audiobookshelf ids of the episodes whose URL names one of the slugs and an episode MinusPod recorded as sent."""
    return {abs_id for abs_id, key in keys.items() if key[0] in slugs and key[1] in pushed}


def episodes_over_limit(podcast: dict, delivered: set[str], sent: set[str]) -> list[dict]:
    """The episodes to delete, oldest first, to bring the podcast down to its limit.

    Only episodes in sent (Audiobookshelf ids MinusPod handed over) count toward the limit or can be returned.
    The newest dated episode and delivered ones are kept. Undated episodes are ignored.
    """
    dated = sorted((ep for ep in podcast['episodes'] if ep['published_at']), key=lambda ep: ep['published_at'])
    excess = sum(1 for ep in dated if ep['id'] in sent) - podcast['limit']
    if not podcast['limit'] or excess <= 0:
        return []
    # Audiobookshelf's feed check downloads what is newer than the newest episode it has, so deleting that one
    # would bring it straight back.
    return [ep for ep in dated[:-1] if ep['id'] in sent and ep['id'] not in delivered][:excess]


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

    def __init__(self, db, server: str, token: str, base_url: str, remote: RemoteAddress | None = None):
        self.db = db
        self.server = server
        self.token = token
        self.base_url = base_url
        self.remote = remote
        self.key = active_feed_key(db)
        self.library_id = registry_current_value(db, 'abs_library_id') or ''
        self.folder_id = registry_current_value(db, 'abs_folder_id') or ''
        self.keep = registry_int(db, 'abs_max_episodes_to_keep')
        self.enforce_limit = registry_bool(db, 'abs_enforce_episode_limit')
        self.errors: list[str] = []
        self.trim_errors: list[str] = []
        self.created = self.pushed = self.removed = self.trimmed = 0
        self.updated: set[str] = set()
        self.dropped: set[str] = set()
        self._library_items: list[dict] | None = None
        self._folder_path: str | None = None

    def feed_url(self, slug: str) -> str:
        return modified_feed_url(self.base_url, slug, self.key, slug_key_of(self.remote))

    def url_slug(self, slug: str, endpoint: str) -> str:
        """The slug as it appears in a pushed URL."""
        return remote_slug(self.remote.slug_key, slug, endpoint) if self.remote else slug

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
        if self._item_updated(row['slug'], result):
            self.db.abs_set_feed_url(row['slug'], desired)

    def fix_max_episodes(self, row: dict) -> None:
        result = audiobookshelf_client.update_max_episodes(self.server, self.token, row['library_item_id'], self.keep)
        if self._item_updated(row['slug'], result):
            self.db.abs_set_max_episodes(row['slug'], self.keep)

    def _item_updated(self, slug: str, result) -> bool:
        """True when the item took the update; an item that is gone is forgotten."""
        if result.kind == 'not_found':
            self.db.abs_drop_podcast(slug)
            self.dropped.add(slug)
            return False
        if not result.ok:
            raise _FeedError(_fail(result))
        self.updated.add(slug)
        return True

    def update_podcast(self, row: dict, limit_due: bool) -> None:
        """Send the feed URL and the episode limit when they are due."""
        if row['feed_url'] != self.feed_url(row['slug']):
            self.fix_feed_url(row)
        if limit_due and row['slug'] not in self.dropped:
            self.fix_max_episodes(row)

    def ensure_podcast(self, slug: str, title: str | None) -> str:
        """The library item id for a feed: the saved one, an existing item with the same feed URL, or a new podcast."""
        feed_url = self.feed_url(slug)
        item_id = audiobookshelf_client.item_id_for_feed_url(self._library_feed_urls(), feed_url)
        if item_id is None:
            item_id = self._create(slug, title, feed_url)
            self._library_items.append({'id': item_id, 'feedUrl': feed_url})
            self.created += 1
        self.db.abs_save_podcast(slug, item_id, self.library_id, feed_url)
        return item_id

    def _library_feed_urls(self) -> list[dict]:
        """The library's podcasts, fetched once per pass."""
        if self._library_items is None:
            listed = audiobookshelf_client.list_library_feed_urls(self.server, self.token, self.library_id)
            if not listed.ok:
                raise _FeedError(_fail(listed))
            self._library_items = listed.data
        return self._library_items

    def _create(self, slug: str, title: str | None, feed_url: str) -> str:
        podcast = self.db.get_podcast_by_slug(slug) or {}
        metadata = {'title': podcast.get('title_override') or podcast.get('title') or title or slug,
                    'author': podcast.get('author') or '', 'description': podcast.get('description') or '',
                    'feedUrl': feed_url, 'language': podcast.get('language_override') or ''}
        image_url = _channel_artwork_url(slug, self.base_url, self.key, storage, podcast,
                                         url_slug=self.url_slug(slug, 'serve_minuspod_cover'))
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

    def _recreate(self, slug: str, item_id: str, episodes: list[dict]) -> None:
        """The item vanished: drop its row and push to a fresh podcast, once."""
        self.db.abs_drop_podcast(slug)
        if self._library_items is not None:
            self._library_items = [i for i in self._library_items if i.get('id') != item_id]
        self.push(slug, self.ensure_podcast(slug, episodes[0].get('podcast_title')), episodes, retry=False)

    def push(self, slug: str, item_id: str, episodes: list[dict], retry: bool = True) -> None:
        """Hand over the episodes Audiobookshelf has neither stored nor queued."""
        have = audiobookshelf_client.get_item_episode_urls(self.server, self.token, item_id)
        if not have.ok:
            if have.kind == 'not_found':
                if not retry:
                    self.db.abs_drop_podcast(slug)
                    raise _FeedError(_fail(have))
                self._recreate(slug, item_id, episodes)
                return
            raise _FeedError(_fail(have))
        queued = audiobookshelf_client.get_queued_download_urls(self.server, self.token, item_id)
        if not queued.ok:
            raise _FeedError(_fail(queued))
        present = {k for k in map(episode_key, [*have.data, *queued.data]) if k}
        # An item filled over either address names the episode by the slug or by its hash.
        names = {slug, self.url_slug(slug, 'serve_episode')}
        already = [ep['episode_id'] for ep in episodes if any((n, ep['episode_id']) in present for n in names)]
        todo = [ep for ep in episodes if not any((n, ep['episode_id']) in present for n in names)]
        sent = 0
        for start in range(0, len(todo), PUSH_BATCH):
            batch = todo[start:start + PUSH_BATCH]
            payload = [_episode_payload(ep, episode_public_url(
                self.base_url, self.url_slug(slug, 'serve_episode'), ep['episode_id'], published_episode_version(ep), key=self.key)) for ep in batch]
            result = audiobookshelf_client.download_episodes(self.server, self.token, item_id, payload)
            if not result.ok:
                if result.kind == 'not_found':
                    self.pushed -= sent  # earlier batches went to the vanished item
                    if not retry:
                        self.db.abs_drop_podcast(slug)
                        raise _FeedError(_fail(result))
                    self._recreate(slug, item_id, episodes)
                    return
                raise _FeedError(_fail(result))
            self.db.abs_record_pushed(slug, [ep['episode_id'] for ep in batch], trim=self.enforce_limit)
            self.pushed += len(batch)
            sent += len(batch)
        if already:
            self.db.abs_record_pushed(slug, already, trim=self.enforce_limit)

    def _podcast_for_trim(self, item_id: str) -> dict | None:
        """The podcast as Audiobookshelf has it, or None when the item is gone."""
        result = audiobookshelf_client.get_podcast_for_trim(self.server, self.token, item_id)
        if result.ok:
            return result.data
        if result.kind == 'not_found':
            return None
        raise _FeedError('trim_failed')

    def trim(self, row: dict) -> None:
        """Apply the podcast's own episode limit, once nothing is left to download for it."""
        slug, item_id = row['slug'], row['library_item_id']
        podcast = self._podcast_for_trim(item_id)
        keys = _episode_keys(podcast) if podcast else {}
        if podcast and not podcast['downloading'] and set(_delivered_in(keys, row['episode_ids']).values()) != row['episode_ids']:
            # A download that ends while Audiobookshelf answers shows up neither as an episode nor as a download.
            podcast = self._podcast_for_trim(item_id)
            keys = _episode_keys(podcast) if podcast else {}
        if podcast and podcast['downloading']:
            return
        delivered = _delivered_in(keys, row['episode_ids'])
        # Downloads that all failed added nothing, so there is nothing to make room for.
        doomed = []
        if delivered:
            slugs = {slug, self.url_slug(slug, 'serve_episode')}
            sent = _sent_by_minuspod(keys, slugs, self.db.abs_pushed_episode_ids(slug)) | set(delivered)
            doomed = episodes_over_limit(podcast, set(delivered), sent)
        for ep in doomed[:TRIM_BATCH]:
            result = audiobookshelf_client.delete_episode(self.server, self.token, item_id, ep['id'])
            if result.ok:
                self.trimmed += 1
                logger.info('Deleted episode %r (%s) of feed %s from Audiobookshelf (episode limit %d)',
                            ep['title'], ep['id'], slug, podcast['limit'])
            elif result.kind != 'not_found':
                raise _FeedError('trim_refused' if result.kind == 'auth' else 'trim_failed')
        if len(doomed) <= TRIM_BATCH:
            self.db.abs_clear_trim(slug)


class _FeedError(Exception):
    """A failure confined to one feed; the pass goes on with the others."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _finish(db, errors: list[str], stop: str | None) -> None:
    if stop in STOPPING_ERRORS:
        set_text(db, 'abs_last_error', redact_error(stop))
        clear_if_set(db, 'abs_next_attempt_at')
    elif errors:
        schedule_retry(db, 'abs', redact_error(errors[0]))
    else:
        reset_retry(db, 'abs')
        clear_if_set(db, 'abs_last_error')
        set_text(db, 'abs_last_success_at', utc_now_iso())


def _outcome(ran: bool, ok: bool, detail: str, run: '_Pass | None' = None) -> dict:
    return {'ran': ran, 'ok': ok, 'detail': detail, 'created': run.created if run else 0,
            'pushed': run.pushed if run else 0, 'updated': len(run.updated) if run else 0,
            'removed': run.removed if run else 0, 'trimmed': run.trimmed if run else 0}


class _Plan(NamedTuple):
    rows: list[dict]
    eligible: dict[str, list[dict]]
    trims: list[dict]
    enabled_at: str
    base_url: str
    remote: RemoteAddress | None
    key: str | None
    identity: str
    limit_due: set[str]
    work: bool


def _identity(snap) -> str:
    return f"{normalize_server_url(registry_current_value(snap, 'abs_server_url'))}\n{snap.rows.get('abs_library_id') or ''}"


def _limit_due(snap, live: list[dict], kinds: set[str]) -> set[str]:
    """Synced feeds whose last-sent limit differs from the setting; empty while the switch is off."""
    if not registry_bool(snap, 'abs_update_max_episodes'):
        return set()
    keep = registry_int(snap, 'abs_max_episodes_to_keep')
    return {r['slug'] for r in live if r['max_episodes_to_keep'] != keep and r['feed_type'] in kinds
            and not r['abs_sync_excluded'] and not r['deletion_requested_at']}


def _plan(db, snap, manual: bool = False) -> '_Plan | dict':
    """What a pass has to do, or the outcome when it cannot or need not run; costs queries but no HTTP.

    A manual pass also takes on trims that wait for a retry.
    """
    if not registry_bool(snap, 'abs_enabled'):
        return _outcome(False, False, 'disabled')
    blocked = _config_blocker(snap)
    if blocked:
        return _outcome(False, False, blocked)
    enabled_at = snap.rows.get('abs_enabled_at')
    if not enabled_at:
        # An enable that bypassed the route must not push what already finished.
        set_text(db, 'abs_enabled_at', utc_now_iso())
        return _outcome(True, True, 'ok')
    rows = db.abs_podcast_rows()
    kinds = enabled_feed_kinds(snap, KIND_SWITCHES)
    eligible = _eligible_by_feed(db, enabled_at, kinds)
    trims = [t for t in _pending_trims(db, snap) if manual or _trim_due(t)]
    base_url, key = '', None
    live = [r for r in rows if not r['gone']]
    missing, remote = wanted_remote(db, snap, 'abs_address')
    if missing:
        # Keep what was pushed: nothing is added, fixed or removed, and there is no fall back to local addresses.
        return _outcome(False, False, CULVERT_INACTIVE)
    if eligible or live:
        base_url = remote.base if remote else configured_base_url(db).strip()
        if not base_url:
            return _outcome(False, False, 'base_url_unset')
        key = active_feed_key(db)
    drift = any(r['feed_url'] != modified_feed_url(base_url, r['slug'], key, slug_key_of(remote)) for r in live)
    limit_due = _limit_due(snap, live, kinds)
    identity = _identity(snap)
    work = bool(eligible or trims or drift or limit_due or len(live) != len(rows)
                or snap.rows.get('abs_identity') != identity)
    return _Plan(rows, eligible, trims, enabled_at, base_url, remote, key, identity, limit_due, work)


def _settle_idle(db, snap) -> None:
    """Record a clean pass only when the stored state says otherwise, so an idle tick writes nothing."""
    rows = snap.rows
    if rows.get('abs_last_error') or rows.get('abs_next_attempt_at') or rows.get('abs_attempts') not in (None, '0') \
            or not rows.get('abs_last_success_at'):
        _finish(db, [], None)


def _run(db, manual: bool) -> dict:
    snap = SettingsSnapshot(db.abs_settings())
    plan = _plan(db, snap, manual)
    if isinstance(plan, dict):
        return plan
    if not plan.work:
        _settle_idle(db, snap)
        return _outcome(True, True, 'ok')
    server, token = registry_current_value(snap, 'abs_server_url'), db.get_secret('abs_api_key')
    if not token:
        set_text(db, 'abs_last_error', 'token_unreadable')
        return _outcome(False, False, 'token_unreadable')
    if snap.rows.get('abs_identity') != plan.identity:
        db.abs_clear_all()  # saved podcasts belong to another server or library
        set_text(db, 'abs_identity', plan.identity)
        snap.rows['abs_identity'] = plan.identity
        plan = _plan(db, snap, manual)
        if isinstance(plan, dict):
            return plan
    rows = plan.rows
    run = _Pass(db, server, token, plan.base_url, plan.remote)
    saved = {r['slug']: r for r in rows if not r['gone']}
    stop = None
    try:
        for row in rows:
            if row['gone']:
                _guarded(run, run.remove_gone, row['slug'], row)
            else:
                _guarded(run, run.update_podcast, row['slug'], row, row['slug'] in plan.limit_due)
        for slug, episodes in plan.eligible.items():
            row = None if slug in run.dropped else saved.get(slug)
            _guarded(run, _feed_push, slug, run, row, slug, episodes)
        for row in plan.trims:
            if row['slug'] not in plan.eligible:  # just sent more: wait until that has arrived too
                _guarded_trim(run, row)
    except _StopPass as exc:
        stop = exc.code
        run.errors.insert(0, exc.code)
    _finish(db, run.errors, stop)
    failed = run.errors + run.trim_errors
    return _outcome(True, not failed, failed[0] if failed else 'ok', run)


def _guarded(run: _Pass, call, slug: str, *args) -> None:
    """Run one feed's work; a feed-level failure is recorded and the pass moves on."""
    try:
        call(*args)
    except _FeedError as exc:
        run.errors.append(f'{exc.code}:{slug}')
        logger.warning('Audiobookshelf sync for feed %s failed: %s', slug, exc.code)


def _guarded_trim(run: _Pass, row: dict) -> None:
    """Trim one podcast; a failure delays only that podcast's next trim, never the sync itself."""
    try:
        run.trim(row)
    except _FeedError as exc:
        run.trim_errors.append(f"{exc.code}:{row['slug']}")
        run.db.abs_delay_trim(row['slug'], exc.code, iso_after(backoff_delay(row['attempts'] + 1)))
        logger.warning('Applying the Audiobookshelf episode limit for feed %s failed: %s', row['slug'], exc.code)


def _feed_push(run: _Pass, row: dict | None, slug: str, episodes: list[dict]) -> None:
    item_id = row['library_item_id'] if row else run.ensure_podcast(slug, episodes[0].get('podcast_title'))
    run.push(slug, item_id, episodes)


def reconcile(db, snap=None) -> dict:
    """One pass: create missing podcasts, hand over finished episodes, fix feed URLs, send episode limits, handle
    deleted feeds and apply episode limits. Without a snapshot it is a manual run, which ignores retry delays."""
    manual = snap is None
    snap = snap or SettingsSnapshot(db.abs_settings())
    plan = _plan(db, snap, manual)
    if isinstance(plan, dict):
        return plan
    if not plan.work:
        _settle_idle(db, snap)
        return _outcome(True, True, 'ok')
    return run_exclusive(LOCK_NAME, lambda: _run(db, manual), lambda: _outcome(False, False, 'already running'))


def audiobookshelf_tick(db) -> None:
    """Background tick: run a pass unless the integration is off, a retry is not yet due or a settings change is awaited."""
    snap = SettingsSnapshot(db.abs_settings())
    if registry_bool(snap, 'abs_enabled') and retry_gate(snap, 'abs', STOPPING_ERRORS) is not False:
        reconcile(db, snap)
