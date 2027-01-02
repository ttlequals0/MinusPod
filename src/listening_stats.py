"""Statistics answers for a profile: totals, groups, history, insights and the year wrap."""
import statistics
from datetime import date, datetime

from database.listening_sessions import stored_session
from database.settings import instance_zone
from listening_sessions import round_seconds
from listening_time import resolve_today, streaks
from utils.cursor import decode_cursor, encode_cursor
from utils.source_guid import show_key

TOP_SHOWS = 10


def totals_json(counts: dict) -> dict:
    """The seven totals of a response, rounded once from milliseconds."""
    return {
        'listenedSeconds': round_seconds(counts['listened_ms']),
        'savedBySpeedSeconds': round_seconds(counts['saved_by_speed_ms']),
        'savedByTrimmingSeconds': round_seconds(counts['saved_by_trimming_ms']),
        'skippedSeconds': round_seconds(counts['skipped_ms']),
        'savedByAdCutsSeconds': round_seconds(counts['saved_by_ad_cuts_ms']),
        'sessions': counts['sessions'], 'episodesFinished': counts['episodes_finished'],
    }


def today(db, conn, profile_id: int, offset: int | None, now: datetime) -> date:
    """Today for the listener: the request's offset, else the latest session's, else the instance zone."""
    return resolve_today(offset, db.latest_session_offset(conn, profile_id), instance_zone(db), now)


def stats_groups(db, profile_id: int, from_day: str, to_day: str, group_by: str) -> list[dict]:
    conn = db.get_connection()
    groups = db.stats_between(conn, profile_id, from_day, to_day, group_by)
    if group_by in ('show', 'episode'):
        groups.sort(key=lambda g: (-g['listened_ms'], g['key']))
    else:
        groups.sort(key=lambda g: int(g['key']) if group_by == 'hour' else g['key'])
    titles: dict = {}
    if group_by == 'show':
        titles = db.show_titles(conn, profile_id, [g['key'] for g in groups])
    elif group_by == 'episode':
        titles = db.episode_titles(conn, profile_id, [tuple(g['key'].split('/', 1)) for g in groups])
    out = []
    for g in groups:
        item = {'key': g['key'], **totals_json(g)}
        if group_by == 'show':
            item['title'] = titles[g['key']]
        elif group_by == 'episode':
            item['title'] = titles[tuple(g['key'].split('/', 1))]
        out.append(item)
    return out


def summary(db, profile_id: int, offset: int | None, now: datetime) -> dict:
    conn = db.get_connection()
    found = db.stats_summary(conn, profile_id)
    current, longest = streaks(db.all_listening_days(conn, profile_id), today(db, conn, profile_id, offset, now))
    return {**totals_json(found), 'since': found['since'], 'currentStreakDays': current, 'longestStreakDays': longest}


def history(db, profile_id: int, cursor: str | None, limit: int) -> dict:
    """A page of stored sessions, newest first; a cursor that is not ours raises ValueError."""
    after = None
    if cursor is not None:
        parts = decode_cursor(cursor, 2)
        if parts is None or not isinstance(parts[0], int) or not isinstance(parts[1], str):
            raise ValueError('cursor is not valid')
        after = (parts[0], parts[1])
    rows = db.history_rows(db.get_connection(), profile_id, after, limit + 1)
    more = len(rows) > limit
    rows = rows[:limit]
    return {'sessions': [stored_session(r) for r in rows],
            'nextCursor': encode_cursor(rows[-1]['started_at'], rows[-1]['session_id']) if more else None}


def insights(db, profile_id: int) -> dict:
    """Completion rate and usual drop-off per show from the profile's stored progress."""
    shows: dict[str, dict] = {}
    for r in db.progress_for_insights(db.get_connection(), profile_id):
        show = shows.setdefault(show_key(dict(r)) or r['slug'], {'title': r['title'], 'started': 0, 'finished': 0, 'drops': []})
        show['started'] += 1
        if r['played']:
            show['finished'] += 1
        elif r['duration_seconds']:
            show['drops'].append(min(1.0, max(0.0, r['position_seconds'] / r['duration_seconds'])))
    ordered = sorted(shows.items(), key=lambda kv: (-kv[1]['started'], kv[0]))
    return {'shows': [{
        'showKey': key, 'title': s['title'], 'episodesStarted': s['started'], 'episodesFinished': s['finished'],
        'completionRate': s['finished'] / s['started'],
        'medianDropOffFraction': statistics.median(s['drops']) if s['drops'] else None} for key, s in ordered]}


def build_wrap(db, profile_id: int, year: int) -> dict | None:
    """The numbers of one local year, or None when the profile did not listen in it."""
    conn = db.get_connection()
    if not db.year_has_listening(conn, profile_id, year):
        return None
    found = db.wrap_inputs(conn, profile_id, year)
    total = {name: sum(month[name] for month in found['by_month'].values()) for name in found['by_month'][1]}
    ranked = sorted(found['by_show'].items(), key=lambda kv: (-kv[1]['listened_ms'], kv[0]))[:TOP_SHOWS]
    titles = db.show_titles(conn, profile_id, [key for key, _ in ranked])
    hours = found['hours']
    busiest = max(hours, key=lambda h: (hours[h], -h)) if any(hours.values()) else None
    return {
        **totals_json(total), 'year': year, 'daysListened': len(found['days']),
        'longestStreakDays': streaks(found['days'], date(year, 12, 31))[1],
        'topShows': [{'showKey': key, 'title': titles[key], 'listenedSeconds': round_seconds(c['listened_ms']),
                      'episodesFinished': c['episodes_finished']} for key, c in ranked],
        'byMonth': [{'month': m, 'listenedSeconds': round_seconds(c['listened_ms'])} for m, c in found['by_month'].items()],
        'busiestHour': busiest}


def wrap(db, profile_id: int, year: int, offset: int | None, now: datetime) -> dict | None:
    """The cached wrap of a year; None for a year outside 2000 to 2100, after the local year, or without listening."""
    conn = db.get_connection()
    if not 2000 <= year <= 2100 or year > today(db, conn, profile_id, offset, now).year:
        return None
    return db.listening_wrap(conn, profile_id, year, build=lambda: build_wrap(db, profile_id, year))
