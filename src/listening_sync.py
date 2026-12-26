"""Listening progress sync: request validation and the merge of one device's changes."""
import math

MAX_ITEMS = 500
PAGE_SIZE = 500
MAX_DEVICE_ID_CHARS = 64


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _text(value, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f'{what} must be a non-empty string')
    return value


def _time(value, what: str) -> int:
    if not _is_int(value) or value < 0:
        raise ValueError(f'{what} must be a whole number of milliseconds')
    return value


def _episode_ref(item, where: str) -> dict:
    if not isinstance(item, dict):
        raise ValueError(f'{where} must be an object')
    return {'slug': _text(item.get('slug'), f'{where}.slug'),
            'episodeId': _text(item.get('episodeId'), f'{where}.episodeId')}


def validate_progress_item(item, where: str = 'progress') -> dict:
    """Return the normalised entry; ValueError names the first bad field."""
    ref = _episode_ref(item, where)
    changed_at = _time(item.get('changedAt'), f'{where}.changedAt')
    if item.get('deleted') is True:
        return {**ref, 'changedAt': changed_at, 'deleted': True}
    if 'deleted' in item and not isinstance(item['deleted'], bool):
        raise ValueError(f'{where}.deleted must be true or false')
    position = item.get('positionSeconds')
    if not _is_number(position) or position < 0:
        raise ValueError(f'{where}.positionSeconds must be a number of at least 0')
    duration = item.get('durationSeconds')
    if duration is not None and (not _is_number(duration) or duration < 0):
        raise ValueError(f'{where}.durationSeconds must be a number of at least 0')
    if not isinstance(item.get('played'), bool):
        raise ValueError(f'{where}.played must be true or false')
    version = item.get('processedVersion')
    if version is not None and (not _is_int(version) or version < 0):
        raise ValueError(f'{where}.processedVersion must be a whole number of at least 0')
    return {**ref, 'changedAt': changed_at, 'deleted': False, 'positionSeconds': float(position),
            'durationSeconds': None if duration is None else float(duration), 'played': item['played'],
            'processedVersion': version}


def validate_up_next(value, where: str = 'upNext') -> dict:
    if not isinstance(value, dict):
        raise ValueError(f'{where} must be an object')
    items = value.get('items')
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError(f'{where}.items must be an array of at most {MAX_ITEMS} entries')
    return {'changedAt': _time(value.get('changedAt'), f'{where}.changedAt'),
            'items': [_episode_ref(item, f'{where}.items[{i}]') for i, item in enumerate(items)]}


def validate_request(body) -> dict:
    """Return the normalised sync request; ValueError carries the message for a 400."""
    if not isinstance(body, dict):
        raise ValueError('Request body must be a JSON object')
    device_id = body.get('deviceId')
    if not isinstance(device_id, str) or not 1 <= len(device_id) <= MAX_DEVICE_ID_CHARS:
        raise ValueError(f'deviceId must be a string of 1 to {MAX_DEVICE_ID_CHARS} characters')
    since = body.get('since', 0)
    if since is None:
        since = 0
    if not _is_int(since) or since < 0:
        raise ValueError('since must be a whole number of at least 0')
    progress = body.get('progress', [])
    if not isinstance(progress, list) or len(progress) > MAX_ITEMS:
        raise ValueError(f'progress must be an array of at most {MAX_ITEMS} entries')
    return {
        'deviceId': device_id,
        'clientTime': _time(body.get('clientTime'), 'clientTime'),
        'since': since,
        'progress': [validate_progress_item(item, f'progress[{i}]') for i, item in enumerate(progress)],
        'upNext': validate_up_next(body['upNext']) if body.get('upNext') is not None else None,
    }


def _apply_progress(db, conn, req: dict, corrected, skipped: list) -> None:
    for item in req['progress']:
        ref, reason = db.listening_resolve(conn, item['slug'], item['episodeId'])
        if ref is None:
            skipped.append({'slug': item['slug'], 'episodeId': item['episodeId'], 'reason': reason})
            continue
        version = item.get('processedVersion')
        db.listening_apply_progress(
            conn, ref['podcast_id'], item['episodeId'], device_id=req['deviceId'],
            changed_at=corrected(item['changedAt']), deleted=item['deleted'],
            position=item.get('positionSeconds', 0.0), duration=item.get('durationSeconds'),
            played=item.get('played', False),
            processed_version=ref['processed_version'] if version is None else version)


def _resolve_up_next(db, conn, items: list, skipped: list) -> list[tuple[int, str]]:
    entries = []
    for item in items:
        ref, reason = db.listening_resolve(conn, item['slug'], item['episodeId'])
        if ref is None:
            skipped.append({'slug': item['slug'], 'episodeId': item['episodeId'], 'reason': reason})
        else:
            entries.append((ref['podcast_id'], item['episodeId']))
    return entries


def sync(db, req: dict, now_ms: int) -> dict:
    """Apply one device's changes in a single transaction and return what it has not seen yet."""
    offset = now_ms - req['clientTime']

    def corrected(changed_at: int) -> int:
        return min(changed_at + offset, now_ms)

    skipped: list[dict] = []
    device_id = req['deviceId']
    with db.transaction(immediate=True) as conn:
        floor = db.listening_seq(conn)
        _apply_progress(db, conn, req, corrected, skipped)
        if req['upNext'] is not None:
            entries = _resolve_up_next(db, conn, req['upNext']['items'], skipped)
            db.listening_replace_up_next(conn, entries, device_id=device_id,
                                         changed_at=corrected(req['upNext']['changedAt']))
        top = db.listening_seq(conn)
        since = req['since'] if req['since'] <= top else 0
        entries = db.listening_changes(conn, since, device_id, floor, PAGE_SIZE + 1)
        has_more = len(entries) > PAGE_SIZE
        entries = entries[:PAGE_SIZE]
        cursor = entries[-1]['seq'] if has_more else top
        meta = db.listening_up_next_meta(conn)
        response = {
            'cursor': cursor, 'serverTime': now_ms, 'hasMore': has_more, 'skipped': skipped,
            'progress': [{k: v for k, v in entry.items() if k != 'seq'} for entry in entries],
        }
        own_write = meta['deviceId'] == device_id and meta['seq'] > floor
        if since < meta['seq'] <= cursor and not own_write:
            response['upNext'] = {'changedAt': meta['changedAt'], 'deviceId': meta['deviceId'],
                                  'items': db.listening_up_next_items(conn)}
    return response
