"""Listening progress sync: request validation and the merge of one device's changes."""
import json
import math
import re
import uuid
from functools import partial

import session_archive
from database.client_settings import client_limit

MAX_ITEMS = 500
MAX_UP_NEXT = MAX_ITEMS  # the longest Up Next list a replace or a set of edits may leave
PAGE_SIZE = 500
MAX_DEVICE_ID_CHARS = 64
MAX_REF_CHARS = 255
MAX_SHARED_ID_CHARS = 512
MAX_TITLE_CHARS = 10_000
MAX_VALUE_BYTES = 512 * 1024
PAGE_VALUE_BYTES = 1024 * 1024
MAX_VALUE_DEPTH = 64
MAX_ITEM_ROWS = 50_000
MAX_COUNTER = 2 ** 53
MAX_SQLITE_INT = (1 << 63) - 1
RESYNC_BASE = 1 << 40  # added to a cursor that continues a resync, so the next page is not read as an old cursor
STAT_COUNTERS = ('listened', 'savedBySpeed', 'savedByTrimming', 'skipped', 'savedByAdCuts')
_DAY = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}')
PROGRESS_AUDIO = ('clean', 'publisher')
SESSION_AUDIO = ('clean', 'publisher', 'server_original')
SESSION_END_REASONS = ('paused', 'finished', 'skipped', 'switched')
MAX_WALL_SECONDS = 86_400
MAX_POSITION_SECONDS = 10_000_000
MAX_SPEED = 16
MAX_STARTED_AT = 4_102_444_800_000
_KIND = re.compile(r'[a-z0-9_-]{1,64}')


class QuotaError(Exception):
    """A sync would take a store past its total size limit."""


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _text(value, what: str, limit: int = MAX_REF_CHARS) -> str:
    # JSON can carry half of a surrogate pair, which SQLite cannot store.
    if not isinstance(value, str) or not 1 <= len(value) <= limit or any('\ud800' <= c <= '\udfff' for c in value):
        raise ValueError(f'{what} must be a string of 1 to {limit} valid characters')
    return value


def _time(value, what: str) -> int:
    if not _is_int(value) or not 0 <= value <= MAX_SQLITE_INT:
        raise ValueError(f'{what} must be a whole number of milliseconds from 0 to {MAX_SQLITE_INT}')
    return value


def validate_device_id(value) -> str:
    return _text(value, 'deviceId', MAX_DEVICE_ID_CHARS)


def _episode_ref(item) -> dict:
    if not isinstance(item, dict):
        raise ValueError('must be an object')
    return {'slug': _text(item.get('slug'), 'slug'), 'episodeId': _text(item.get('episodeId'), 'episodeId')}


def _at(where: str, check, *args):
    """Run a validator and name where it failed."""
    try:
        return check(*args)
    except ValueError as exc:
        raise ValueError(f'{where}: {exc}') from None


def _optional_seconds(item: dict, name: str) -> float | None:
    value = item.get(name)
    if value is None:
        return None
    if not _is_number(value) or value < 0:
        raise ValueError(f'{name} must be a number of at least 0')
    return float(value)


def validate_progress_item(item) -> dict:
    """Return the normalised entry with every field set; ValueError names the first bad one."""
    ref = _episode_ref(item)
    changed_at = _time(item.get('changedAt'), 'changedAt')
    if item.get('deleted') is True:
        return {**ref, 'changedAt': changed_at, 'deleted': True, 'positionSeconds': 0.0,
                'durationSeconds': None, 'played': False, 'processedVersion': None,
                'originalPositionSeconds': None, 'audio': None, 'chapterOriginalStartSeconds': None}
    if 'deleted' in item and not isinstance(item['deleted'], bool):
        raise ValueError('deleted must be true or false')
    position = item.get('positionSeconds')
    if not _is_number(position) or position < 0:
        raise ValueError('positionSeconds must be a number of at least 0')
    duration = item.get('durationSeconds')
    if duration is not None and (not _is_number(duration) or duration < 0):
        raise ValueError('durationSeconds must be a number of at least 0')
    if not isinstance(item.get('played'), bool):
        raise ValueError('played must be true or false')
    version = item.get('processedVersion')
    if version is not None and (not _is_int(version) or not 0 <= version <= MAX_SQLITE_INT):
        raise ValueError(f'processedVersion must be a whole number from 0 to {MAX_SQLITE_INT}')
    audio = item.get('audio', 'clean')
    if audio not in PROGRESS_AUDIO:
        raise ValueError(f"audio must be one of {', '.join(PROGRESS_AUDIO)}")
    return {**ref, 'changedAt': changed_at, 'deleted': False, 'positionSeconds': float(position),
            'durationSeconds': None if duration is None else float(duration), 'played': item['played'],
            'processedVersion': version,
            'originalPositionSeconds': _optional_seconds(item, 'originalPositionSeconds'),
            'audio': None if audio == 'clean' else audio,
            'chapterOriginalStartSeconds': _optional_seconds(item, 'chapterOriginalStartSeconds')}


UP_NEXT_ACTIONS = ('add', 'remove', 'move', 'clear')
UP_NEXT_PLACES = ('next', 'last', 'after')


def validate_up_next_edit(edit) -> dict:
    if not isinstance(edit, dict):
        raise ValueError('must be an object')
    action = edit.get('action')
    if action not in UP_NEXT_ACTIONS:
        raise ValueError(f"action must be one of {', '.join(UP_NEXT_ACTIONS)}")
    out = {'action': action, 'changedAt': _time(edit.get('changedAt'), 'changedAt'),
           'episode': None, 'place': None, 'after': None}
    if action == 'clear':
        return out
    out['episode'] = _at('episode', _episode_ref, edit.get('episode'))
    if action == 'remove':
        return out
    place = edit.get('place', 'after' if edit.get('after') is not None else 'last')
    if place not in UP_NEXT_PLACES:
        raise ValueError(f"place must be one of {', '.join(UP_NEXT_PLACES)}")
    out['place'] = place
    if place == 'after':
        out['after'] = _at('after', _episode_ref, edit.get('after'))
    return out


def validate_up_next(value) -> dict:
    """Return {'changedAt', 'items'} to replace the list or {'edits'} to change it; a request has one of the two."""
    if not isinstance(value, dict):
        raise ValueError('must be an object')
    items, edits = value.get('items'), value.get('edits')
    if items is not None and edits is not None:
        raise ValueError('send items or edits, not both')
    if edits is not None:
        if not isinstance(edits, list) or len(edits) > MAX_ITEMS:
            raise ValueError(f'edits must be an array of at most {MAX_ITEMS} entries')
        return {'edits': [_at(f'edits[{i}]', validate_up_next_edit, edit) for i, edit in enumerate(edits)]}
    if not isinstance(items, list) or len(items) > MAX_UP_NEXT:
        raise ValueError(f'items must be an array of at most {MAX_UP_NEXT} entries')
    return {'changedAt': _time(value.get('changedAt'), 'changedAt'),
            'items': [_at(f'items[{i}]', _episode_ref, item) for i, item in enumerate(items)]}


def validate_stat_day(item) -> dict:
    if not isinstance(item, dict):
        raise ValueError('must be an object')
    day = item.get('day')
    if not isinstance(day, str) or not _DAY.fullmatch(day):
        raise ValueError('day must be a date written YYYY-MM-DD')
    out = {'deviceId': validate_device_id(item.get('deviceId')), 'day': day, 'slug': _text(item.get('slug'), 'slug')}
    for name in STAT_COUNTERS:
        value = item.get(name, 0)
        if not _is_int(value) or not 0 <= value <= MAX_COUNTER:
            raise ValueError(f'{name} must be a whole number of seconds from 0 to {MAX_COUNTER}')
        out[name] = value
    return out


def _uuid(value, name: str) -> str:
    try:
        if isinstance(value, str):
            return str(uuid.UUID(value))
    except ValueError:
        pass
    raise ValueError(f'{name} must be a UUID')


def _range(item: dict, name: str, high: float, default=None, required: bool = False) -> float | None:
    value = item.get(name)
    if value is None and not required:
        return default
    if not _is_number(value) or not 0 <= value <= high:
        raise ValueError(f'{name} must be a number from 0 to {high}')
    return float(value)


def validate_session(item) -> dict:
    """Return the normalised session with defaults applied; ValueError names the first bad field."""
    if not isinstance(item, dict):
        raise ValueError('must be an object')
    show_key = item.get('showKey')
    media_version = item.get('mediaVersion')
    if media_version is not None and (not _is_int(media_version) or not 0 <= media_version <= MAX_SQLITE_INT):
        raise ValueError(f'mediaVersion must be a whole number from 0 to {MAX_SQLITE_INT}')
    audio = item.get('audio', 'clean')
    if audio not in SESSION_AUDIO:
        raise ValueError(f"audio must be one of {', '.join(SESSION_AUDIO)}")
    started_at = item.get('startedAt')
    if not _is_int(started_at) or not 0 <= started_at <= MAX_STARTED_AT:
        raise ValueError(f'startedAt must be a whole number of milliseconds from 0 to {MAX_STARTED_AT}')
    offset = item.get('utcOffsetMinutes')
    if not _is_int(offset) or not -840 <= offset <= 840:
        raise ValueError('utcOffsetMinutes must be a whole number from -840 to 840')
    speed = item.get('speed', 1)
    if not _is_number(speed) or not 0 < speed <= MAX_SPEED:
        raise ValueError(f'speed must be a number above 0 and at most {MAX_SPEED}')
    end_reason = item.get('endReason')
    if end_reason not in SESSION_END_REASONS:
        raise ValueError(f"endReason must be one of {', '.join(SESSION_END_REASONS)}")
    return {
        'sessionId': _uuid(item.get('sessionId'), 'sessionId'),
        'slug': _text(item.get('slug'), 'slug'),
        'showKey': None if show_key is None else _uuid(show_key, 'showKey'),
        'episodeId': _text(item.get('episodeId'), 'episodeId'),
        'mediaVersion': media_version,
        'audio': audio,
        'startedAt': started_at,
        'utcOffsetMinutes': offset,
        'wallSeconds': _range(item, 'wallSeconds', MAX_WALL_SECONDS, required=True),
        'fromPositionSeconds': _range(item, 'fromPositionSeconds', MAX_POSITION_SECONDS, required=True),
        'toPositionSeconds': _range(item, 'toPositionSeconds', MAX_POSITION_SECONDS, required=True),
        'originalFromPositionSeconds': _range(item, 'originalFromPositionSeconds', MAX_POSITION_SECONDS),
        'originalToPositionSeconds': _range(item, 'originalToPositionSeconds', MAX_POSITION_SECONDS),
        'speed': float(speed),
        'trimSavedSeconds': _range(item, 'trimSavedSeconds', MAX_POSITION_SECONDS, 0.0),
        'skippedSeconds': _range(item, 'skippedSeconds', MAX_POSITION_SECONDS, 0.0),
        'endReason': end_reason,
    }


def validate_backup_session(item) -> dict:
    """A session of a configuration export: validate_session with any text as the show key, plus the device id and titles."""
    if not isinstance(item, dict):
        raise ValueError('must be an object')
    checked = validate_session({**item, 'showKey': None})
    checked['showKey'] = _text(item.get('showKey'), 'showKey')
    checked['deviceId'] = validate_device_id(item.get('deviceId'))
    for name, key in (('showTitle', 'showTitle'), ('title', 'episodeTitle')):
        value = item.get(name)
        checked[key] = None if value in (None, '') else _text(value, name, MAX_TITLE_CHARS)
    return checked


def _check_depth(value) -> None:
    """Raise ValueError when containers nest deeper than MAX_VALUE_DEPTH; walks with a stack, not recursion."""
    stack = [(value, 1)] if isinstance(value, (list, dict)) else []
    while stack:
        node, depth = stack.pop()
        if depth > MAX_VALUE_DEPTH:
            raise ValueError(f'value must nest at most {MAX_VALUE_DEPTH} levels deep')
        children = node.values() if isinstance(node, dict) else node
        stack.extend((child, depth + 1) for child in children if isinstance(child, (list, dict)))


def validate_shared_item(item) -> dict:
    if not isinstance(item, dict):
        raise ValueError('must be an object')
    kind = item.get('kind')
    if not isinstance(kind, str) or not _KIND.fullmatch(kind):
        raise ValueError('kind must be 1 to 64 characters of a-z, 0-9, _ and -')
    item_id = _text(item.get('id'), 'id', MAX_SHARED_ID_CHARS)
    if 'value' not in item:
        raise ValueError('value is required; null deletes the item')
    value = item['value']
    _check_depth(value)
    try:
        text = None if value is None else json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)
        size = 0 if text is None else len(text.encode())
    except (RecursionError, ValueError, TypeError):  # UnicodeEncodeError is a ValueError
        raise ValueError('value cannot be encoded as JSON') from None
    if size > MAX_VALUE_BYTES:
        raise ValueError(f'value must encode to at most {MAX_VALUE_BYTES} bytes')
    return {'kind': kind, 'id': item_id, 'value': text, 'changedAt': _time(item.get('changedAt'), 'changedAt')}


def _validate_batch(value, list_key: str, check) -> dict | None:
    """Validate a statistics or items block (a cursor and at most MAX_ITEMS entries); None stays None."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError('must be an object')
    cursor = value.get('cursor')
    if cursor is None:
        cursor = 0
    if not _is_int(cursor) or not 0 <= cursor <= MAX_SQLITE_INT:
        raise ValueError(f'cursor must be a whole number from 0 to {MAX_SQLITE_INT}')
    entries = value.get(list_key)
    if entries is None:
        entries = []
    if not isinstance(entries, list) or len(entries) > MAX_ITEMS:
        raise ValueError(f'{list_key} must be an array of at most {MAX_ITEMS} entries')
    return {'cursor': cursor, list_key: [_at(f'{list_key}[{i}]', check, entry) for i, entry in enumerate(entries)]}


def validate_request(body) -> dict:
    """Return the normalised sync request; ValueError carries the message for a 400."""
    if not isinstance(body, dict):
        raise ValueError('Request body must be a JSON object')
    since = body.get('since')
    if since is None:
        since = 0
    if not _is_int(since) or not 0 <= since <= MAX_SQLITE_INT:
        raise ValueError(f'since must be a whole number from 0 to {MAX_SQLITE_INT}')
    progress = body.get('progress', [])
    if not isinstance(progress, list) or len(progress) > MAX_ITEMS:
        raise ValueError(f'progress must be an array of at most {MAX_ITEMS} entries')
    pull = body.get('pull', True)
    if not isinstance(pull, bool):
        raise ValueError('pull must be true or false')
    return {
        'deviceId': validate_device_id(body.get('deviceId')),
        'clientTime': _time(body.get('clientTime'), 'clientTime'),
        'since': since,
        'pull': pull,
        'progress': [_at(f'progress[{i}]', validate_progress_item, item) for i, item in enumerate(progress)],
        'upNext': _at('upNext', validate_up_next, body['upNext']) if body.get('upNext') is not None else None,
        'statistics': _at('statistics', _validate_batch, body.get('statistics'), 'days', validate_stat_day),
        'items': _at('items', _validate_batch, body.get('items'), 'items', validate_shared_item),
        'sessions': _at('sessions', _validate_batch, body.get('sessions'), 'sessions', validate_session),
    }


def resolve_items(db, conn, items: list[dict], on_skip) -> list[tuple[dict, int, int | None]]:
    """Return (item, podcast_id, processed_version) for items the server has; on_skip(index, item, reason) for the rest."""
    found = db.listening_resolve_many(conn, [(item['slug'], item['episodeId']) for item in items])
    missing = {item['slug'] for item in items if (item['slug'], item['episodeId']) not in found}
    known = db.listening_known_slugs(conn, missing) if missing else set()
    resolved = []
    for index, item in enumerate(items):
        ref = found.get((item['slug'], item['episodeId']))
        if ref is None:
            on_skip(index, item, 'unknown episode' if item['slug'] in known else 'unknown feed')
        else:
            resolved.append((item, *ref))
    return resolved


def up_next_entries(db, conn, items: list[dict], on_skip) -> list[tuple[int, str]]:
    """Return (podcast_id, episode_id) for the Up next items the server has, in order."""
    return [(podcast_id, item['episodeId']) for item, podcast_id, _ in resolve_items(db, conn, items, on_skip)]


def resolve_edits(db, conn, edits: list[dict], on_skip, corrected) -> list[dict]:
    """Edits in timestamp order (ties keep the order sent) with refs resolved; an edit naming an unknown episode is dropped."""
    refs = list(dict.fromkeys(
        (ref['slug'], ref['episodeId']) for edit in edits for ref in (edit['episode'], edit['after']) if ref))
    found = db.listening_resolve_many(conn, refs)
    missing = [pair for pair in refs if pair not in found]
    known = db.listening_known_slugs(conn, {slug for slug, _ in missing}) if missing else set()
    for slug, episode_id in missing:
        on_skip(None, {'slug': slug, 'episodeId': episode_id}, 'unknown episode' if slug in known else 'unknown feed')

    def entry(ref):
        return None if ref is None else (found[(ref['slug'], ref['episodeId'])][0], ref['episodeId'])

    resolved = [{'action': e['action'], 'changedAt': corrected(e['changedAt']), 'place': e['place'],
                 'episode': entry(e['episode']), 'after': entry(e['after'])}
                for e in edits if all(ref is None or (ref['slug'], ref['episodeId']) in found
                                      for ref in (e['episode'], e['after']))]
    return sorted(resolved, key=lambda e: e['changedAt'])


def _cursor(value: int) -> tuple[int, bool]:
    """Return the real cursor and whether it continues a resync."""
    return (value - RESYNC_BASE, True) if value >= RESYNC_BASE else (value, False)


def _mark(cursor: int, on: bool) -> int:
    """Tag a cursor as continuing a resync when `on`; _cursor reads the tag."""
    return cursor + RESYNC_BASE if on else cursor


def progress_row(item: dict, podcast_id: int, *, device_id: str, changed_at: int, processed_version) -> dict:
    return {'podcast_id': podcast_id, 'episode_id': item['episodeId'], 'device_id': device_id,
            'changed_at': changed_at, 'deleted': item['deleted'], 'position': item['positionSeconds'],
            'duration': item['durationSeconds'], 'played': item['played'], 'processed_version': processed_version,
            'original_position': item.get('originalPositionSeconds'), 'audio': item.get('audio'),
            'chapter_original_start': item.get('chapterOriginalStartSeconds')}


def correct_time(changed_at: int, offset: int, now_ms: int) -> int:
    """Shift a device time by its clock offset and keep it between 0 and server time."""
    return max(0, min(changed_at + offset, now_ms))


def fit_items(db, conn, rows: list[dict], *, profile_id: int) -> tuple[list[dict], list[int]]:
    """(rows to write, indexes refused) for the writes that rows would make against the profile's item quotas; a losing row or a write adding no key or bytes always fits."""
    if not rows:
        return [], []
    held_rows, held_bytes, held_total = db.listening_item_totals(conn, profile_id=profile_id)
    max_bytes, max_total = client_limit(db, 'itemBytesPerProfile'), client_limit(db, 'itemsPerProfile')
    position = {id(row): index for index, row in enumerate(rows)}
    steps = []
    for row, old in db.listening_plan_items(conn, rows, profile_id=profile_id):
        new = None if row['value'] is None else len(row['value'].encode())
        was = None if old is None else old[2]
        steps.append((row, (new is not None) - (was is not None), (new or 0) - (was or 0), old is None))
    after = (held_rows + sum(s[1] for s in steps), held_bytes + sum(s[2] for s in steps),
             held_total + sum(s[3] for s in steps))
    if not any(now > limit and now > before for now, limit, before in zip(
            after, (MAX_ITEM_ROWS, max_bytes, max_total), (held_rows, held_bytes, held_total), strict=True)):
        return [step[0] for step in steps], []
    fit, rejected = [], []
    rows_now, bytes_now, total_now = held_rows, held_bytes, held_total
    for row, more_rows, more_bytes, new_key in sorted(steps, key=lambda s: not (s[1] < 0 or s[2] < 0)):  # entries that free space go first
        if ((more_rows > 0 and rows_now + more_rows > MAX_ITEM_ROWS) or (more_bytes > 0 and bytes_now + more_bytes > max_bytes)
                or (new_key and total_now + 1 > max_total)):
            rejected.append(position[id(row)])
            continue
        rows_now, bytes_now, total_now = rows_now + more_rows, bytes_now + more_bytes, total_now + new_key
        fit.append(row)
    return fit, sorted(rejected)


def fit_statistics(db, conn, days: list[dict], *, profile_id: int) -> tuple[list[dict], list[int]]:
    """Split days into those that fit the statistics quota and the indexes of those that do not; updates always fit."""
    if not days:
        return [], []
    rows = db.listening_statistics_count(conn, profile_id=profile_id)
    limit = client_limit(db, 'statisticsRowsPerProfile')
    known = db.listening_stored_statistics(
        conn, list(dict.fromkeys((d['deviceId'], d['day'], d['slug']) for d in days)), profile_id=profile_id)
    fit, rejected = [], []
    for index, day in enumerate(days):
        key = (day['deviceId'], day['day'], day['slug'])
        if key not in known:
            if rows >= limit:
                rejected.append(index)
                continue
            rows += 1
            known.add(key)
        fit.append(day)
    return fit, rejected


def fit_sessions(db, conn, sessions: list[dict], *, profile_id: int) -> tuple[list[dict], list[int]]:
    """(sessions to store, indexes refused); new ids are refused when the store is over its lowered limit by more than MAX_ITEMS or its archive is full."""
    if not sessions:
        return sessions, []
    over_count = db.listening_session_count(conn, profile_id=profile_id) > client_limit(db, 'sessionsPerProfile') + MAX_ITEMS
    if not over_count and session_archive.archive_bytes(db.data_dir, profile_id) < client_limit(db, 'sessionArchiveBytesPerProfile'):
        return sessions, []
    known = db.listening_known_session_ids(conn, [s['sessionId'] for s in sessions], profile_id=profile_id)
    fit, rejected = [], []
    for index, entry in enumerate(sessions):
        if entry['sessionId'] in known:
            fit.append(entry)
        else:
            rejected.append(index)
    return fit, rejected


def with_context(db, conn, sessions: list[dict]) -> list[dict]:
    """Sessions with the show key and the titles known now; the key falls back to the slug."""
    context = db.listening_session_context(conn, [(s['slug'], s['episodeId']) for s in sessions])
    out = []
    for entry in sessions:
        found = context.get((entry['slug'], entry['episodeId']), {})
        out.append({**entry, 'showKey': entry['showKey'] or found.get('showKey') or entry['slug'],
                    'showTitle': found.get('showTitle'), 'episodeTitle': found.get('episodeTitle')})
    return out


def sync(db, req: dict, now_ms: int, *, profile_id: int) -> dict:
    """Apply one device's changes in a single transaction and return what it has not seen yet."""
    offset = now_ms - req['clientTime']
    device_id = req['deviceId']
    skipped: list[dict] = []

    corrected = partial(correct_time, offset=offset, now_ms=now_ms)

    def skip(_index, item, reason):
        skipped.append({'slug': item['slug'], 'episodeId': item['episodeId'], 'reason': reason})

    with db.transaction(immediate=True) as conn:
        library_id, progress_horizon, items_horizon = db.listening_library_state(conn, profile_id)
        floor = db.listening_seq(conn)
        stats, shared, sent_sessions = req['statistics'], req['items'], req['sessions']
        counters_closed = db.listening_counters_closed(conn, profile_id=profile_id)
        rejected_days: list[int] = []
        stats_fit: list[dict] = []
        if stats is not None and not counters_closed:
            stats_fit, rejected_days = fit_statistics(db, conn, stats['days'], profile_id=profile_id)
        sessions_fit: list[dict] = []
        rejected_sessions: list[int] = []
        if sent_sessions is not None:
            sessions_fit, rejected_sessions = fit_sessions(db, conn, sent_sessions['sessions'], profile_id=profile_id)
        refused = {key: found for key, found in (('days', rejected_days), ('sessions', rejected_sessions)) if found}
        shared_fit: list[dict] = []
        if shared is not None:
            shared_rows = [{**entry, 'changedAt': corrected(entry['changedAt']), 'deviceId': device_id}
                           for entry in shared['items']]
            shared_fit, shared_rejected = fit_items(db, conn, shared_rows, profile_id=profile_id)
            if shared_rejected:
                raise QuotaError('The shared item store is full')
        rows = [progress_row(item, podcast_id, device_id=device_id, changed_at=corrected(item['changedAt']),
                             processed_version=current if item['processedVersion'] is None else item['processedVersion'])
                for item, podcast_id, current in resolve_items(db, conn, req['progress'], skip)]
        db.listening_apply_many(conn, rows, profile_id=profile_id)
        up_next = req['upNext']
        edited = up_next is not None and 'edits' in up_next
        if edited:
            edits = resolve_edits(db, conn, up_next['edits'], skip, corrected)
            try:
                db.listening_edit_up_next(conn, edits, device_id=device_id, profile_id=profile_id,
                                          max_entries=MAX_UP_NEXT)
            except OverflowError:
                raise QuotaError('The Up Next list is full') from None
        elif up_next is not None:
            entries = up_next_entries(db, conn, up_next['items'], skip)
            if entries or not up_next['items']:  # nothing resolved: keep the stored list
                db.listening_replace_up_next(conn, entries, device_id=device_id, profile_id=profile_id,
                                             changed_at=corrected(up_next['changedAt']))
        if stats_fit:
            db.listening_apply_statistics(conn, stats_fit, profile_id=profile_id)
        if sessions_fit:
            db.listening_add_sessions(conn, with_context(db, conn, sessions_fit),
                                      profile_id=profile_id, device_id=device_id)
        if shared is not None:
            db.listening_apply_items(conn, shared_fit, planned=True, profile_id=profile_id)
        db.listening_announce_wrap(conn, profile_id, now_ms)
        top = db.listening_seq(conn)
        since, paging = _cursor(req['since'])
        items_cursor, items_paging = _cursor(shared['cursor']) if shared is not None else (0, False)
        # A cursor below its table's purge horizon missed deletion markers that are gone: serve the full state from 0.
        resync = req['pull'] and any(
            0 < cursor < horizon and not resuming
            for cursor, resuming, horizon in ((since, paging, progress_horizon),
                                              (items_cursor, items_paging, items_horizon)))
        if resync:
            since, items_cursor = 0, 0
        elif since > top:
            since = 0
        if not req['pull']:
            out = {'cursor': req['since'] if paging else since, 'serverTime': now_ms, 'skipped': skipped,
                   'libraryId': library_id}
            if refused:
                out['statisticsRejected'] = refused
            return out
        entries, last_seq, has_more = db.listening_changes(conn, since, device_id, floor, PAGE_SIZE, profile_id=profile_id)
        cursor = last_seq if has_more else top
        state = db.listening_up_next_state(conn, profile_id=profile_id)
        response = {'cursor': _mark(cursor, has_more and (resync or paging)), 'serverTime': now_ms,
                    'hasMore': has_more, 'skipped': skipped, 'progress': entries}
        own_write = state['deviceId'] == device_id and state['seq'] > floor
        if edited or (since < state['seq'] <= cursor and not own_write):
            response['upNext'] = {'changedAt': state['changedAt'], 'deviceId': state['deviceId'],
                                  'items': db.listening_up_next_items(conn, profile_id=profile_id)}
        response['libraryId'] = library_id
        if refused:
            response['statisticsRejected'] = refused
        if resync:
            response['resync'] = True
        if stats is not None:
            response['statistics'] = db.listening_statistics_page(
                conn, stats['cursor'], device_id, floor, PAGE_SIZE, profile_id=profile_id)
        if sent_sessions is not None:
            response['sessions'] = db.listening_sessions_page(
                conn, 0 if resync else sent_sessions['cursor'], device_id, floor, PAGE_SIZE, profile_id=profile_id)
        if shared is not None:
            page = db.listening_items_page(
                conn, items_cursor, device_id, floor, PAGE_SIZE, PAGE_VALUE_BYTES, profile_id=profile_id)
            if page['hasMore']:
                page['cursor'] = _mark(page['cursor'], resync or items_paging)
            else:  # the table's top can sit below a purged marker
                page['cursor'] = max(page['cursor'], items_horizon)
            response['items'] = page
    return response
