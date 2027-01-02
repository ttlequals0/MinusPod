"""Client routes for a profile's export in the MinusPod import format and for the erase of its data."""
import contextlib
import fcntl
import json
import logging
import os
import tempfile
import time
from pathlib import Path

from flask import Response, g, request

from api import get_database, retry_after_response
from client_api import client
from client_api.auth import client_error
from client_api.limits import library_limit
from client_api.playback import show_key
from client_api.shapes import ms
from session_archive import export_session
from utils.app_version import APP_VERSION
from utils.opml import podcast_title
from utils.publisher_data import clean_url
from utils.source_guid import address_is_public, listed_public_hosts
from utils.time import now_ms

logger = logging.getLogger('podcast.client')

FORMAT = 'minuspod-import'
FORMAT_VERSION = 1
EXPORT_PAGE = 1000  # sessions read and written at a time
EXPORT_DIR = 'export-tmp'
EXPORT_RETRY_SECONDS = 10
CHUNK_BYTES = 64 * 1024
STALE_SECONDS = 86_400  # a spooled file this old belongs to a crashed worker


def _source_id(podcast: dict) -> str:
    return show_key(podcast) or podcast['slug']


def _show(podcast: dict, follow: dict | None, public: bool) -> dict:
    """A show of the format; a private feed that is not followed has no address."""
    out = {'sourceId': _source_id(podcast), 'title': podcast_title(podcast)}
    if show_key(podcast):
        out['podcastGuid'] = show_key(podcast)
    address = clean_url(podcast.get('source_url')) if public else None
    if address:
        out['feedUrl'] = address
    if podcast.get('author'):
        out['author'] = podcast['author']
    out['subscribed'] = follow is not None
    if follow is not None:
        out['route'] = follow['route']
    return out


def _episode(entry: dict | None, stored: dict | None, show_id: str, episode_id: str, public: bool) -> dict:
    """An episode of the format from its progress entry and episode row, each optional."""
    out = {'sourceId': f'{show_id}/{episode_id}', 'showSourceId': show_id}
    if stored:
        if stored.get('title'):
            out['title'] = stored['title']
        address = clean_url(stored.get('original_url')) if public else None
        if address:
            out['enclosureUrl'] = address
        published = ms(stored.get('published_at'))
        if published is not None:
            out['publishedAt'] = published
    if entry:
        out['positionSeconds'] = entry['positionSeconds']
        if entry['durationSeconds'] is not None:
            out['durationSeconds'] = entry['durationSeconds']
        out['played'] = entry['played']
        out['audio'] = 'publisher' if entry.get('audio') == 'publisher' else 'clean'
        # A position on the publisher's audio belongs to no cut.
        if out['audio'] == 'clean' and entry['processedVersion'] is not None:
            out['mediaVersion'] = entry['processedVersion']
        out['changedAt'] = entry['changedAt']
    return out


def _seconds(milliseconds: int) -> int:
    return (milliseconds + 500) // 1000


def _rollup_rows(db, profile_id: int) -> tuple[list[dict], dict[str, str]]:
    """Rollup rows of the format and a title per show key: monthly rows of rolled sessions, then the daily counters."""
    out, titles = [], {}
    for row in db.listening_export_rollups(db.get_connection(), profile_id=profile_id):
        key = row['show_key']
        out.append({
            'sourceId': f"rollup:{key or '-'}:{row['month']}:{row['import_id'] or 'local'}",
            'showSourceId': key or None, 'month': row['month'],
            'listenedSeconds': _seconds(row['listened_ms']), 'savedBySpeedSeconds': _seconds(row['saved_by_speed_ms']),
            'savedByTrimmingSeconds': _seconds(row['saved_by_trimming_ms']), 'skippedSeconds': _seconds(row['skipped_ms']),
            'savedByAdCutsSeconds': _seconds(row['saved_by_ad_cuts_ms']), 'sessions': row['sessions'],
            'episodesFinished': row['episodes_finished']})
        if key and row['show_title']:
            titles[key] = row['show_title']
    # Counters keep their own rows: a show and month can also have rows from rolled sessions.
    counted: dict[tuple[str, str], dict] = {}
    for row in db.listening_export_counters(db.get_connection(), profile_id=profile_id):
        podcast = db.get_podcast_row(row['slug'])
        key = (show_key(podcast) if podcast else None) or row['slug']
        titles.setdefault(key, podcast_title(podcast) if podcast else row['slug'])
        total = counted.setdefault((key, row['month']), dict.fromkeys(
            ('listened', 'saved_by_speed', 'saved_by_trimming', 'skipped', 'saved_by_ad_cuts'), 0))
        for name in total:
            total[name] += row[name]
    for (key, month), total in counted.items():
        out.append({
            'sourceId': f'counters:{key}:{month}', 'showSourceId': key, 'month': month,
            'listenedSeconds': total['listened'], 'savedBySpeedSeconds': total['saved_by_speed'],
            'savedByTrimmingSeconds': total['saved_by_trimming'], 'skippedSeconds': total['skipped'],
            'savedByAdCutsSeconds': total['saved_by_ad_cuts']})
    return out, titles


def _export_head(db, profile: dict, exported_at: int) -> dict:
    """The export without its sessions; reports are not stored."""
    profile_id = profile['id']
    data = db.listening_export(statistics=False, profile_id=profile_id)
    follows = db.list_profile_follows(profile_id)
    podcasts = db.get_podcast_rows_by_ids([f['podcast_id'] for f in follows])
    by_slug = {p['slug']: p for p in podcasts.values()}
    progress, up_next = data['progress'], data.get('upNext', {}).get('items', [])
    for slug in dict.fromkeys(e['slug'] for e in [*progress, *up_next]):
        if slug not in by_slug:
            by_slug[slug] = db.get_podcast_row(slug)
    public_hosts = listed_public_hosts(db)
    followed = {f['podcast_id']: f for f in follows}
    # A followed show keeps its address, private or not; any other show follows the library rule.
    public = {slug: p['id'] in followed or address_is_public(p, public_hosts) for slug, p in by_slug.items()}
    ordered = [podcasts[f['podcast_id']] for f in follows if f['podcast_id'] in podcasts]
    ordered += [p for p in by_slug.values() if p['id'] not in followed]
    # Feeds that share a show key are one show of the format; the first, a followed one, stands.
    shows = list({_source_id(p): _show(p, followed.get(p['id']), public[p['slug']]) for p in reversed(ordered)}.values())[::-1]
    stored = db.get_client_episodes_by_keys([(by_slug[e['slug']]['id'], e['episodeId']) for e in [*progress, *up_next]])
    episodes: dict[str, dict] = {}
    for entry in progress:
        podcast = by_slug[entry['slug']]
        episode = _episode(entry, stored.get((podcast['id'], entry['episodeId'])), _source_id(podcast),
                           entry['episodeId'], public[entry['slug']])
        episodes[episode['sourceId']] = episode
    for ref in up_next:
        podcast = by_slug[ref['slug']]
        episode = _episode(None, stored.get((podcast['id'], ref['episodeId'])), _source_id(podcast),
                           ref['episodeId'], public[ref['slug']])
        episodes.setdefault(episode['sourceId'], episode)
    session_titles = db.listening_session_show_titles(db.get_connection(), profile_id=profile_id)
    rollups, titles = _rollup_rows(db, profile_id)
    listed = {s['sourceId'] for s in shows}
    # A show that has history but no feed any more still needs its entry.
    for key in dict.fromkeys([*(r['showSourceId'] for r in rollups if r['showSourceId']), *session_titles]):
        if key not in listed:
            shows.append({'sourceId': key, 'title': session_titles.get(key) or titles.get(key) or key,
                          'subscribed': False})
            listed.add(key)
    out = {'format': FORMAT, 'version': FORMAT_VERSION,
           'source': {'app': 'minuspod', 'appVersion': APP_VERSION, 'exportedAt': exported_at},
           'profile': {'username': profile['username'],
                       **({'displayName': profile['display_name']} if profile.get('display_name') else {})},
           'shows': shows, 'episodes': list(episodes.values()), 'rollups': rollups,
           'upNext': [{'episodeSourceId': f'{_source_id(by_slug[r["slug"]])}/{r["episodeId"]}'} for r in up_next],
           'items': [{'kind': i['kind'], 'id': i['id'], 'value': i['value'], 'changedAt': i['changedAt']}
                     for i in data['items'] if i['value'] is not None]}
    return out


def _session_pages(db, conn, profile_id: int, page_size: int):
    """Pages of export sessions in start order, read by keyset so only one page is held."""
    after = None
    while True:
        rows = db.listening_export_sessions_page(conn, profile_id=profile_id, after=after, limit=page_size)
        if not rows:
            return
        yield [export_session(r) for r in rows]
        after = (rows[-1]['started_at'], rows[-1]['session_id'])
        if len(rows) < page_size:
            return


def build_export(db, profile: dict, exported_at: int, page_size: int = EXPORT_PAGE) -> dict:
    """Everything stored for the profile in the import format, held in memory."""
    head = _export_head(db, profile, exported_at)
    head['sessions'] = [s for page in _session_pages(db, db.get_connection(), profile['id'], page_size) for s in page]
    return head


def _dump(value) -> str:
    return json.dumps(value, separators=(',', ':'))


def _pieces(db, profile: dict, exported_at: int, page_size: int):
    """The export as JSON bytes in pieces, read inside one short snapshot that ends with the generator."""
    conn = db.get_connection()
    if conn.in_transaction:
        conn.rollback()
    conn.execute('BEGIN')
    try:
        head = _dump(_export_head(db, profile, exported_at))
        yield (head[:-1] + ',"sessions":[').encode()
        first = True
        for page in _session_pages(db, conn, profile['id'], page_size):
            yield (('' if first else ',') + ','.join(_dump(s) for s in page)).encode()
            first = False
        yield b']}'
    finally:
        conn.rollback()


def export_dir(data_dir) -> Path:
    return Path(data_dir) / EXPORT_DIR


def spool_export(db, profile: dict, exported_at: int, directory: Path, page_size: int = EXPORT_PAGE) -> Path:
    """Write the export to a new file (mode 0600) in `directory` and return it; a failed write leaves no file."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    cutoff = time.time() - STALE_SECONDS
    for old in directory.glob('export-*.json'):
        with contextlib.suppress(OSError):
            if old.stat().st_mtime < cutoff:
                old.unlink()
    fd, name = tempfile.mkstemp(dir=directory, prefix=f"export-{profile['id']}-", suffix='.json')
    path = Path(name)
    try:
        with os.fdopen(fd, 'wb', buffering=0) as out, contextlib.closing(_pieces(db, profile, exported_at, page_size)) as pieces:
            for piece in pieces:
                out.write(piece)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def _take_export_lock(data_dir, profile_id: int) -> int | None:
    """Take the profile's one export in flight (a lock file in the data folder); the descriptor, or None while another holds it."""
    fd = os.open(Path(data_dir) / f'.export-{profile_id}.lock', os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def _release_export_lock(fd: int) -> None:
    os.close(fd)


def _chunks(handle):
    while chunk := handle.read(CHUNK_BYTES):
        yield chunk


@client.route('/me/export', methods=['GET'])
@library_limit
def export_my_data():
    db = get_database()
    profile_id = g.client_profile['id']
    lock = _take_export_lock(db.data_dir, profile_id)
    if lock is None:
        return retry_after_response('An export of this profile is already running; try again shortly', EXPORT_RETRY_SECONDS,
                                    429, in_body=True, extra={'pollAfter': EXPORT_RETRY_SECONDS})
    try:
        path = spool_export(db, g.client_profile, now_ms(), export_dir(db.data_dir))
        handle = path.open('rb')
    except BaseException as exc:
        _release_export_lock(lock)
        if not isinstance(exc, OSError):
            raise
        logger.error('The export of profile %d could not be written: %s', profile_id, exc)
        return client_error('The export could not be written', 500)

    def finish():
        handle.close()
        path.unlink(missing_ok=True)
        _release_export_lock(lock)

    response = Response(_chunks(handle), mimetype='application/json')
    response.content_length = path.stat().st_size
    response.call_on_close(finish)
    return response


@client.route('/me/data', methods=['DELETE'])
@library_limit
def erase_my_data():
    body = request.get_json(silent=True)
    username = body.get('username') if isinstance(body, dict) else None
    if not isinstance(username, str) or username.lower() != g.client_profile['username']:
        return client_error('username must be the username of this profile', 400)
    get_database().erase_profile_data(g.client_profile['id'])
    logger.info("Data of profile %d erased by its own request", g.client_profile['id'])
    return '', 204
