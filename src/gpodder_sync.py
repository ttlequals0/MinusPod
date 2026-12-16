"""gPodder sync: push the feeds MinusPod serves to a gPodder API v2 server and keep the two in step."""
import fcntl
import ipaddress
import json
import logging
import os
from datetime import datetime, timezone
from urllib.parse import urlsplit

import gpodder_client
from base_url import configured_base_url
from community_hold import backoff_delay
from database.settings import (
    GPODDER_MAX_TARGET_DEVICES, SETTINGS_REGISTRY, registry_bool, registry_current_value, registry_default,
    registry_int,
)
from feed_build_support import active_feed_key
from utils.opml import modified_feed_url
from utils.paths import resolve_data_dir
from utils.time import iso_after, parse_iso_utc, utc_now_iso

logger = logging.getLogger(__name__)

BATCH_SIZE = 100
LOCK_NAME = '.gpodder_sync.lock'
KIND_SWITCHES = {
    'subscribed': 'gpodder_sync_subscribed',
    'youtube': 'gpodder_sync_youtube',
    'local': 'gpodder_sync_local',
    'recents': 'gpodder_sync_recents',
}


# Errors that end a pass for the whole account; only a settings change lifts them.
STOPPING_ERRORS = frozenset({'credentials_refused', 'server_redirected', 'password_unreadable'})
FAILURE_ERRORS = {'auth': 'credentials_refused', 'redirect': 'server_redirected', 'bad_request': 'bad_request'}


USERNAME_MAX = 256
DEVICE_ID_RULE = '1 to 64 letters, digits, underscores, dots or hyphens'


class UrlReasonError(ValueError):
    """A server URL rejected with the client's reason text."""


def field_error(label: str, exc: ValueError) -> str:
    """Caller-side message: the field or key name followed by the validator's reason."""
    return f'{label}: {exc}' if isinstance(exc, UrlReasonError) else f'{label} {exc}'


def own_device(db, value) -> str:
    """The device id in force: the supplied one, else the saved one (default when no db)."""
    return value or (registry_current_value(db, 'gpodder_device_id') if db is not None
                     else registry_default('gpodder_device_id'))


def server_url_text(value) -> str:
    """Normalised storage text for a server URL ('' stays empty); ValueError when invalid."""
    if not isinstance(value, str):
        raise ValueError('must be a string')
    value = value.strip()
    reason = gpodder_client.valid_gpodder_server_url(value) if value else None
    if reason:
        raise UrlReasonError(reason)
    return gpodder_client.normalize_server_url(value) if value else ''


def username_text(value) -> str:
    if not isinstance(value, str) or ':' in value:
        raise ValueError('must be a string without a colon')
    if len(value.strip()) > USERNAME_MAX:
        raise ValueError(f'can be at most {USERNAME_MAX} characters')
    return value.strip()


def device_id_text(value) -> str:
    if not isinstance(value, str) or not SETTINGS_REGISTRY['gpodder_device_id'].validator(value):
        raise ValueError(f'must be {DEVICE_ID_RULE}')
    return value


def target_devices_text(value, own_device: str) -> str:
    """JSON storage text for the target list: duplicates and the own device dropped, capped."""
    valid_id = SETTINGS_REGISTRY['gpodder_device_id'].validator
    if not isinstance(value, list) or not all(isinstance(d, str) and valid_id(d) for d in value):
        raise ValueError(f'must be a list of device ids, each {DEVICE_ID_RULE}')
    devices = [d for d in dict.fromkeys(value) if d != own_device]
    if len(devices) > GPODDER_MAX_TARGET_DEVICES:
        raise ValueError(f'can hold at most {GPODDER_MAX_TARGET_DEVICES} devices.')
    return json.dumps(devices)


def saved_account(db) -> tuple[str, str]:
    """Saved (normalised server URL, username)."""
    server = registry_current_value(db, 'gpodder_server_url') or ''
    return (gpodder_client.normalize_server_url(server) if server else '',
            registry_current_value(db, 'gpodder_username') or '')


def _set(db, key: str, value) -> None:
    db.set_setting(key, str(value), is_default=False)


def credentials(db) -> tuple[str, str, str] | None:
    """Saved (server, username, password) when all three are set and the password decrypts."""
    server = registry_current_value(db, 'gpodder_server_url') or ''
    username = registry_current_value(db, 'gpodder_username') or ''
    password = db.get_secret('gpodder_password') or ''
    return (server, username, password) if server and username and password else None


def extra_devices(db) -> list[str]:
    """Target device ids saved beside the own device."""
    try:
        return list(json.loads(registry_current_value(db, 'gpodder_target_devices') or '[]'))
    except ValueError:
        return []


def _base_url_reason(base_url: str | None) -> str | None:
    """None when BASE_URL is publicly usable, else the blocked reason."""
    if not base_url or not base_url.strip():
        return 'base_url_unset'
    try:
        host = (urlsplit(base_url.strip()).hostname or '').lower()
    except ValueError:
        return 'base_url_unset'
    if not host:
        return 'base_url_unset'
    if host == 'localhost':
        return 'base_url_loopback'
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return None
    return 'base_url_loopback' if addr.is_loopback or addr.is_unspecified else None


def _blocked_reason(db) -> str | None:
    """Static blockers only; the stored password is not decrypted here."""
    server = registry_current_value(db, 'gpodder_server_url') or ''
    if not server or not (registry_current_value(db, 'gpodder_username') or '') or not db.get_setting('gpodder_password'):
        return 'not_configured'
    if gpodder_client.valid_gpodder_server_url(server) is not None:
        return 'invalid_server_url'
    return _base_url_reason(configured_base_url(db).strip())


def _text(db, key: str) -> str | None:
    return db.get_setting(key) or None


def status(db) -> dict:
    """State, blocked reason and run history for the settings page."""
    blocked = None
    last_error = _text(db, 'gpodder_last_error')
    if not registry_bool(db, 'gpodder_enabled'):
        state = 'off'
    else:
        blocked = _blocked_reason(db) or ('password_unreadable' if last_error == 'password_unreadable' else None)
        if blocked:
            state = 'blocked'
        elif last_error:
            state = 'error'
        elif db.get_setting_int('gpodder_change_seq') != db.get_setting_int('gpodder_synced_seq'):
            state = 'pending'
        else:
            state = 'idle'
    return {
        'state': state,
        'blockedReason': blocked,
        'lastSuccessAt': _text(db, 'gpodder_last_success_at'),
        'lastError': last_error,
        'nextAttemptAt': _text(db, 'gpodder_next_attempt_at'),
        'pushed': db.gpodder_pushed_counts(),
    }


def desired_urls(db, rows: list[dict] | None = None) -> dict[str, dict]:
    """Served URL to {slug, feed_type, upstream} for every feed the kind switches allow."""
    base_url = configured_base_url(db).strip()
    if _base_url_reason(base_url):
        return {}
    key = active_feed_key(db)
    allowed = {kind for kind, setting in KIND_SWITCHES.items() if registry_bool(db, setting)}
    desired = {}
    for row in db.get_all_podcast_rows() if rows is None else rows:
        feed_type = row.get('feed_type') or 'subscribed'
        if row.get('deletion_requested_at') or feed_type not in allowed:
            continue
        source = row.get('source_url') or ''
        upstream = source if feed_type == 'subscribed' and source.startswith(('http://', 'https://')) else None
        desired[modified_feed_url(base_url, row['slug'], key)] = {
            'slug': row['slug'], 'feed_type': feed_type, 'upstream': upstream}
    return desired


def _target_devices(db) -> list[str]:
    devices = [registry_current_value(db, 'gpodder_device_id')]
    devices.extend(d for d in extra_devices(db) if isinstance(d, str) and d not in devices)
    return devices


def _plan(db, device: str, desired: dict[str, dict], replace: bool, live_slugs: set[str]) -> tuple[list[dict], list[dict]]:
    """Adds and removes for one device; each remove carries its table url, sent url, kind and slug."""
    rows = db.gpodder_pushed_rows(device)
    served = {r['url']: r for r in rows if r['kind'] == 'served'}
    upstream_done = {r['url'] for r in rows if r['kind'] == 'upstream_removed'}
    adds = [{'url': u, 'slug': meta['slug']} for u, meta in desired.items() if u not in served]
    add_urls = {a['url'] for a in adds}
    removes = [{'url': u, 'sent': r['server_url'] or u, 'kind': 'served', 'slug': r['slug'],
                'gone': r['slug'] not in live_slugs}
               for u, r in served.items() if u not in desired]
    if replace:
        taken = set(desired) | set(served)
        seen = set()
        for meta in desired.values():
            up = meta['upstream']
            if up and up not in upstream_done and up not in taken and up not in seen:
                seen.add(up)
                removes.append({'url': up, 'sent': up, 'kind': 'upstream', 'slug': meta['slug']})
    removes = [r for r in removes if r['url'] not in add_urls and r['sent'] not in add_urls]
    return adds, removes


def _push_device(db, server, username, password, device, adds, removes) -> tuple[int, int, str | None, str | None]:
    """Send one device's changes in batches; returns (added, removed, error, fatal kind)."""
    ops = [('add', a) for a in adds] + [('remove', r) for r in removes]
    added = removed = 0
    for start in range(0, len(ops), BATCH_SIZE):
        chunk = ops[start:start + BATCH_SIZE]
        batch_adds = [o for kind, o in chunk if kind == 'add']
        batch_removes = [o for kind, o in chunk if kind == 'remove']
        result = gpodder_client.upload_changes(
            server, username, password, device,
            [a['url'] for a in batch_adds], [r['sent'] for r in batch_removes])
        if not result.ok:
            error = ({'not_found': f'device_not_found:{device}'}.get(result.kind)
                     or FAILURE_ERRORS.get(result.kind, 'server_unreachable'))
            return added, removed, error, result.kind
        stored = result.data if isinstance(result.data, dict) else {}
        db.gpodder_record_push(
            device,
            [{'url': a['url'], 'server_url': stored.get(a['url']) or None, 'slug': a['slug']} for a in batch_adds],
            [r['url'] for r in batch_removes if r['kind'] == 'served'],
            [{'url': r['url'], 'slug': r['slug']} for r in batch_removes if r['kind'] == 'upstream'],
            [r['slug'] for r in batch_removes if r['kind'] == 'served' and r['gone']])
        added += len(batch_adds)
        removed += len(batch_removes)
    return added, removed, None, None


def _clear_if_set(db, *keys: str) -> None:
    for key in keys:
        if db.get_setting(key):
            db.clear_setting(key)


def _finish(db, seq: int, fatal: str | None, errors: list[str]) -> None:
    if fatal == 'retry':
        attempts = db.get_setting_int('gpodder_attempts') + 1
        _set(db, 'gpodder_attempts', attempts)
        _set(db, 'gpodder_next_attempt_at', iso_after(backoff_delay(attempts)))
        _set(db, 'gpodder_last_error', 'server_unreachable')
        return
    _set(db, 'gpodder_synced_seq', seq)
    _set(db, 'gpodder_last_check_at', utc_now_iso())
    if db.get_setting_int('gpodder_attempts'):
        _set(db, 'gpodder_attempts', 0)
    _clear_if_set(db, 'gpodder_next_attempt_at')
    if errors:
        _set(db, 'gpodder_last_error', errors[0])
        return
    _clear_if_set(db, 'gpodder_last_error')
    _set(db, 'gpodder_last_success_at', utc_now_iso())


def _register_once(db, server, username, password, device, identity) -> None:
    marker = f'{identity}\n{device}'
    if db.get_setting('gpodder_device_registered') == marker:
        return
    result = gpodder_client.register_device(server, username, password, device)
    if result.ok:
        _set(db, 'gpodder_device_registered', marker)
    else:
        logger.warning('gPodder device registration failed: %s', result.kind)


def _run(db) -> dict:
    blocked = _blocked_reason(db)
    if blocked or not registry_bool(db, 'gpodder_enabled'):
        return {'ran': False, 'ok': False, 'detail': blocked or 'disabled', 'devices': {}}
    seq = db.get_setting_int('gpodder_change_seq')
    creds = credentials(db)
    if creds is None:
        _set(db, 'gpodder_synced_seq', seq)
        _set(db, 'gpodder_last_error', 'password_unreadable')
        return {'ran': False, 'ok': False, 'detail': 'password_unreadable', 'devices': {}}
    server, username, password = creds
    identity = f'{gpodder_client.normalize_server_url(server)}\n{username}'
    if db.get_setting('gpodder_identity') != identity:
        db.gpodder_clear_pushed()
        _set(db, 'gpodder_device_registered', '')
        _set(db, 'gpodder_identity', identity)
    devices = _target_devices(db)
    _register_once(db, server, username, password, devices[0], identity)
    rows = db.get_all_podcast_rows()
    desired = desired_urls(db, rows)
    live_slugs = {r['slug'] for r in rows if not r.get('deletion_requested_at')}
    replace = registry_bool(db, 'gpodder_replace_originals')
    report, errors, fatal = {}, [], None
    for device in devices:
        adds, removes = _plan(db, device, desired, replace, live_slugs)
        added, removed, error, kind = _push_device(db, server, username, password, device, adds, removes)
        report[device] = {'added': added, 'removed': removed, 'error': error}
        if error:
            errors.append(error)
            logger.warning('gPodder sync for device %s failed: %s', device, error)
        if kind in ('auth', 'retry', 'redirect'):
            fatal = kind
            break
        logger.info('gPodder sync for device %s: %d added, %d removed', device, added, removed)
    _finish(db, seq, fatal, errors)
    return {'ran': True, 'ok': not errors, 'detail': errors[0] if errors else 'ok', 'devices': report}


def reconcile(db) -> dict:
    """One pass: diff the desired feed set against what each device was told and send the difference."""
    path = resolve_data_dir() / LOCK_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {'ran': False, 'ok': False, 'detail': 'already running', 'devices': {}}
        return _run(db)
    finally:
        os.close(fd)


class _Snapshot:
    """Settings rows read once, answering the get_setting calls the registry helpers make."""

    def __init__(self, rows: dict[str, str]):
        self.rows = rows

    def get_setting(self, key: str) -> str | None:
        return self.rows.get(key)

    def as_int(self, key: str) -> int:
        try:
            return int(float(self.rows.get(key) or 0))
        except ValueError:
            return 0

    def elapsed(self, key: str, seconds: float) -> bool:
        stamp = parse_iso_utc(self.rows.get(key) or None)
        return stamp is None or (datetime.now(timezone.utc) - stamp).total_seconds() >= seconds


def gpodder_tick(db=None) -> None:
    """Background tick: run a pass for a due retry, a settled change or a due full check."""
    if db is None:
        from main_app import db as app_db  # main_app imports this module at load, so a top-level import cycles
        db = app_db
    snap = _Snapshot(db.gpodder_settings())
    if not registry_bool(snap, 'gpodder_enabled'):
        return
    next_attempt = parse_iso_utc(snap.rows.get('gpodder_next_attempt_at') or None)
    if next_attempt:
        if datetime.now(timezone.utc) < next_attempt:
            return
    elif snap.rows.get('gpodder_last_error') in STOPPING_ERRORS and snap.as_int('gpodder_change_seq') == snap.as_int('gpodder_synced_seq'):
        return
    elif snap.as_int('gpodder_change_seq') != snap.as_int('gpodder_synced_seq'):
        if not snap.elapsed('gpodder_changed_at', registry_int(snap, 'gpodder_settle_seconds')):
            return
    else:
        hours = registry_int(snap, 'gpodder_full_check_hours')
        if hours <= 0 or not snap.elapsed('gpodder_last_check_at', hours * 3600):
            return
    reconcile(db)
