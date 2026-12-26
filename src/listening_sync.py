"""Listening progress sync: request validation and the merge of one device's changes."""
import math

MAX_ITEMS = 500
PAGE_SIZE = 500
MAX_DEVICE_ID_CHARS = 64
MAX_REF_CHARS = 255


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _text(value, what: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_REF_CHARS:
        raise ValueError(f'{what} must be a string of 1 to {MAX_REF_CHARS} characters')
    return value


def _time(value, what: str) -> int:
    if not _is_int(value) or value < 0:
        raise ValueError(f'{what} must be a whole number of milliseconds')
    return value


def validate_device_id(value) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_DEVICE_ID_CHARS:
        raise ValueError(f'deviceId must be a string of 1 to {MAX_DEVICE_ID_CHARS} characters')
    return value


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


def validate_progress_item(item) -> dict:
    """Return the normalised entry with every field set; ValueError names the first bad one."""
    ref = _episode_ref(item)
    changed_at = _time(item.get('changedAt'), 'changedAt')
    if item.get('deleted') is True:
        return {**ref, 'changedAt': changed_at, 'deleted': True, 'positionSeconds': 0.0,
                'durationSeconds': None, 'played': False, 'processedVersion': None}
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
    if version is not None and (not _is_int(version) or version < 0):
        raise ValueError('processedVersion must be a whole number of at least 0')
    return {**ref, 'changedAt': changed_at, 'deleted': False, 'positionSeconds': float(position),
            'durationSeconds': None if duration is None else float(duration), 'played': item['played'],
            'processedVersion': version}


def validate_up_next(value) -> dict:
    if not isinstance(value, dict):
        raise ValueError('must be an object')
    items = value.get('items')
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError(f'items must be an array of at most {MAX_ITEMS} entries')
    return {'changedAt': _time(value.get('changedAt'), 'changedAt'),
            'items': [_at(f'items[{i}]', _episode_ref, item) for i, item in enumerate(items)]}


def validate_request(body) -> dict:
    """Return the normalised sync request; ValueError carries the message for a 400."""
    if not isinstance(body, dict):
        raise ValueError('Request body must be a JSON object')
    since = body.get('since')
    if since is None:
        since = 0
    if not _is_int(since) or since < 0:
        raise ValueError('since must be a whole number of at least 0')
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


def progress_row(item: dict, podcast_id: int, *, device_id: str, changed_at: int, processed_version) -> dict:
    return {'podcast_id': podcast_id, 'episode_id': item['episodeId'], 'device_id': device_id,
            'changed_at': changed_at, 'deleted': item['deleted'], 'position': item['positionSeconds'],
            'duration': item['durationSeconds'], 'played': item['played'], 'processed_version': processed_version}


def sync(db, req: dict, now_ms: int) -> dict:
    """Apply one device's changes in a single transaction and return what it has not seen yet."""
    offset = now_ms - req['clientTime']
    device_id = req['deviceId']
    skipped: list[dict] = []

    def corrected(changed_at: int) -> int:
        return max(0, min(changed_at + offset, now_ms))

    def skip(_index, item, reason):
        skipped.append({'slug': item['slug'], 'episodeId': item['episodeId'], 'reason': reason})

    with db.transaction(immediate=True) as conn:
        floor = db.listening_seq(conn)
        rows = [progress_row(item, podcast_id, device_id=device_id, changed_at=corrected(item['changedAt']),
                             processed_version=current if item['processedVersion'] is None else item['processedVersion'])
                for item, podcast_id, current in resolve_items(db, conn, req['progress'], skip)]
        db.listening_apply_many(conn, rows)
        if req['upNext'] is not None:
            entries = up_next_entries(db, conn, req['upNext']['items'], skip)
            if entries or not req['upNext']['items']:  # nothing resolved: keep the stored list
                db.listening_replace_up_next(conn, entries, device_id=device_id,
                                             changed_at=corrected(req['upNext']['changedAt']))
        top = db.listening_seq(conn)
        since = req['since'] if req['since'] <= top else 0
        if not req['pull']:
            return {'cursor': since, 'serverTime': now_ms, 'skipped': skipped}
        entries, last_seq, has_more = db.listening_changes(conn, since, device_id, floor, PAGE_SIZE)
        cursor = last_seq if has_more else top
        state = db.listening_up_next_state(conn)
        response = {'cursor': cursor, 'serverTime': now_ms, 'hasMore': has_more, 'skipped': skipped,
                    'progress': entries}
        own_write = state['deviceId'] == device_id and state['seq'] > floor
        if since < state['seq'] <= cursor and not own_write:
            response['upNext'] = {'changedAt': state['changedAt'], 'deviceId': state['deviceId'],
                                  'items': db.listening_up_next_items(conn)}
    return response
