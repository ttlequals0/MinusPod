"""Rolling the oldest sessions into monthly rows at the cap, with an archive file written first."""
import json
import os
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

import listening_rollup
import session_archive
from database import Database
from listening_sessions import session_amounts
from listening_time import mask_days, month_of, streaks
from datetime import date

NOW = 1_800_000_000_000
DAY_MS = 86_400_000
SCHEMA = json.loads((Path(__file__).resolve().parents[2] / 'docs/client-api/minuspod-import.schema.json').read_text())
SHOWS = ('9a1b2c3d-4e5f-4a6b-8c7d-0e1f2a3b4c5d', '1f2e3d4c-5b6a-4978-8695-a4b3c2d1e0f9', 'example-podcast')
COLUMNS = ('listened_ms', 'saved_by_speed_ms', 'saved_by_trimming_ms', 'skipped_ms', 'saved_by_ad_cuts_ms',
           'sessions', 'episodes_finished')


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.create_podcast('example-podcast', 'https://example.com/a.xml', 'Example Podcast')
    instance.upsert_episode('example-podcast', 'a1b2c3d4e5f0', title='Episode 0')
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def make(number, started_at=None, show=None, **extra):
    return {'sessionId': f'00000000-0000-4000-8000-{number:012d}', 'slug': 'example-podcast',
            'episodeId': 'a1b2c3d4e5f0', 'showKey': show or SHOWS[number % 3], 'showTitle': f'Show {number % 3}',
            'episodeTitle': 'Episode 0', 'mediaVersion': None, 'audio': 'clean',
            'startedAt': NOW + number * 20 * DAY_MS // 7 if started_at is None else started_at,
            'utcOffsetMinutes': -300 if number % 2 else 120, 'wallSeconds': 100 + number * 0.137,
            'fromPositionSeconds': 0, 'toPositionSeconds': 200 + number * 0.31,
            'originalFromPositionSeconds': 0, 'originalToPositionSeconds': 230 + number * 0.31,
            'speed': 1.0, 'trimSavedSeconds': number * 0.0013, 'skippedSeconds': number % 5 * 1.001,
            'endReason': 'finished' if number % 4 == 0 else 'paused', **extra}


def store(db, sessions, device='device-a'):
    with db.transaction(immediate=True) as conn:
        for start in range(0, len(sessions), 500):
            db.listening_add_sessions(conn, sessions[start:start + 500], profile_id=1, device_id=device)


def set_limit(db, limit):
    db.set_setting('client_sessions_per_profile', str(limit))


def snapshot(db):
    """Every total, read as the statistics do: parts plus rollup rows, as summed integers."""
    conn = db.get_connection()
    sums = {c: 0 for c in COLUMNS}
    by_show: dict[str, dict] = {}
    by_month: dict[str, dict] = {}
    days: set[str] = set()
    sources = [(r['show_key'], month_of(r['day']), r) for r in conn.execute("SELECT * FROM listening_session_parts")]
    for r in conn.execute("SELECT * FROM listening_rollups"):
        sources.append((r['show_key'], r['month'], r))
        days.update(mask_days(r['month'], r['days_mask']))
    days.update(r['day'] for r in conn.execute("SELECT day FROM listening_session_parts"))
    for key, month, row in sources:
        for c in COLUMNS:
            sums[c] += row[c]
            by_show.setdefault(key, {c2: 0 for c2 in COLUMNS})[c] += row[c]
            by_month.setdefault(month, {c2: 0 for c2 in COLUMNS})[c] += row[c]
    return {'sums': sums, 'show': by_show, 'month': by_month, 'since': min(days) if days else None,
            'streaks': streaks(days, date(2027, 6, 1)), 'days': sorted(days)}


def count(db, table):
    return db.get_connection().execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]  # noqa: S608


def archive_files(db):
    return sorted((Path(db.data_dir) / 'session-archive' / '1').glob('*')) if (
        Path(db.data_dir) / 'session-archive' / '1').exists() else []


def crossing_midnight():
    # 23:50 local (+120) with 1200 s of listening: two parts
    start = (19_000 * DAY_MS) - 120 * 60_000 + (23 * 60 + 50) * 60_000 - DAY_MS
    return make(9000, started_at=start, wallSeconds=1200, utcOffsetMinutes=120, trimSavedSeconds=61.001)


def test_rolling_up_the_oldest_sessions_leaves_every_total_unchanged(db):
    store(db, [make(n) for n in range(1, 2501)] + [crossing_midnight()])
    set_limit(db, 2000)
    before = snapshot(db)
    assert count(db, 'listening_session_parts') == 2502
    rolled = listening_rollup.roll_up_if_needed(db, 1)
    assert rolled == 2501 - 1000
    assert snapshot(db) == before
    assert db.listening_session_count(db.get_connection(), profile_id=1) == 1000
    assert count(db, 'listening_sessions') == 1000 and count(db, 'listening_rolled_ids') == rolled
    assert count(db, 'listening_rollups') > 0
    assert len(archive_files(db)) == 1


def test_a_rollup_below_the_limit_does_nothing(db):
    store(db, [make(n) for n in range(1, 20)])
    set_limit(db, 2000)
    assert listening_rollup.roll_up_if_needed(db, 1) == 0
    assert count(db, 'listening_sessions') == 19 and archive_files(db) == []


def test_the_batch_size_is_capped(db, monkeypatch):
    monkeypatch.setattr(listening_rollup, 'ROLLUP_BATCH_MAX', 400)
    store(db, [make(n) for n in range(1, 2501)])
    set_limit(db, 2000)
    before = snapshot(db)
    assert listening_rollup.roll_up_if_needed(db, 1) == 1500
    assert len(archive_files(db)) == 4 and snapshot(db) == before


def test_oldest_means_earliest_start_not_arrival(db):
    store(db, [make(n) for n in range(1, 2501)])
    store(db, [make(9999, started_at=NOW - 400 * DAY_MS)])
    set_limit(db, 2000)
    listening_rollup.roll_up_if_needed(db, 1)
    assert make(9999)['sessionId'] in {r[0] for r in db.get_connection().execute(
        "SELECT session_id FROM listening_rolled_ids")}
    remaining = {r[0] for r in db.get_connection().execute("SELECT session_id FROM listening_sessions")}
    assert make(2500)['sessionId'] in remaining and make(1)['sessionId'] not in remaining


def test_a_reupload_of_a_rolled_session_is_not_counted_again(db):
    store(db, [make(n) for n in range(1, 2501)])
    set_limit(db, 2000)
    listening_rollup.roll_up_if_needed(db, 1)
    before, rolled = snapshot(db), count(db, 'listening_rolled_ids')
    with db.transaction(immediate=True) as conn:
        assert db.listening_add_sessions(conn, [make(1), make(2, wallSeconds=5000)], profile_id=1,
                                         device_id='device-b') == 0
    assert snapshot(db) == before and count(db, 'listening_rolled_ids') == rolled
    assert count(db, 'listening_sessions') == 1000


def test_a_late_session_for_a_rolled_month_adds_to_the_same_row_and_rolls_again(db):
    store(db, [make(n) for n in range(1, 2501)])
    set_limit(db, 2000)
    listening_rollup.roll_up_if_needed(db, 1)
    first = make(1)
    month = month_of(session_day(first))
    rollup_before = {r['show_key']: dict(r) for r in db.get_connection().execute(
        "SELECT * FROM listening_rollups WHERE month = ?", (month,))}
    late = make(8000, started_at=first['startedAt'] - 3600_000, show=first['showKey'])
    store(db, [late])
    assert count(db, 'listening_sessions') == 1001
    set_limit(db, 1000)
    before = snapshot(db)
    listening_rollup.roll_up_if_needed(db, 1)
    assert snapshot(db)['sums'] == before['sums']
    rows = db.get_connection().execute(
        "SELECT * FROM listening_rollups WHERE show_key = ? AND month = ?", (first['showKey'], month)).fetchall()
    assert len(rows) == 1 and rows[0]['sessions'] > rollup_before[first['showKey']]['sessions']


def session_day(entry):
    local = entry['startedAt'] + entry['utcOffsetMinutes'] * 60_000
    return date.fromordinal(date(1970, 1, 1).toordinal() + local // DAY_MS).isoformat()


def test_archive_is_a_valid_import_file(db):
    store(db, [make(n) for n in range(1, 2501)])
    set_limit(db, 2000)
    listening_rollup.roll_up_if_needed(db, 1)
    [path] = archive_files(db)
    assert path.name.startswith('sessions-') and path.suffix == '.json'
    assert oct(path.stat().st_mode & 0o777) == '0o600'
    doc = json.loads(path.read_text())
    assert list(Draft202012Validator(SCHEMA).iter_errors(doc)) == []
    ids = [s['sourceId'] for s in doc['sessions']]
    rolled = {r[0] for r in db.get_connection().execute("SELECT session_id FROM listening_rolled_ids")}
    assert len(ids) == len(set(ids)) == len(rolled) and set(ids) == rolled
    assert not list(path.parent.glob('*.tmp'))
    one = doc['sessions'][0]
    assert one['skippedSeconds'] >= 0 and one['episodeSourceId'] == f"{one['showSourceId']}/a1b2c3d4e5f0"
    assert {s['sourceId'] for s in doc['shows']} == {s['showSourceId'] for s in doc['sessions']}


def test_failed_archive_write_changes_nothing(db, monkeypatch):
    store(db, [make(n) for n in range(1, 2501)])
    set_limit(db, 2000)
    before = snapshot(db)
    tables = {t: count(db, t) for t in ('listening_sessions', 'listening_session_parts', 'listening_rollups',
                                        'listening_rolled_ids')}
    real = os.replace

    def boom(*_a, **_k):
        raise OSError('disk full')
    monkeypatch.setattr(session_archive.os, 'replace', boom)
    assert listening_rollup.roll_up_if_needed(db, 1) == 0
    assert {t: count(db, t) for t in tables} == tables and snapshot(db) == before
    assert [p for p in archive_files(db) if p.suffix == '.json'] == [] and not [p for p in archive_files(db) if p.suffix == '.tmp']
    monkeypatch.setattr(session_archive.os, 'replace', real)
    assert listening_rollup.roll_up_if_needed(db, 1) == 1500
    assert snapshot(db) == before and len(archive_files(db)) == 1


def test_a_crash_between_the_file_and_the_database_is_safe_to_rerun(db, monkeypatch):
    store(db, [make(n) for n in range(1, 2501)])
    set_limit(db, 2000)
    before = snapshot(db)
    real = db.listening_roll_up
    calls = []

    def crash_once(*args, **kwargs):
        if not calls:
            calls.append(1)
            raise RuntimeError('killed')
        return real(*args, **kwargs)
    monkeypatch.setattr(db, 'listening_roll_up', crash_once)
    assert listening_rollup.roll_up_if_needed(db, 1) == 0
    [first] = archive_files(db)
    assert count(db, 'listening_sessions') == 2500 and snapshot(db) == before
    assert listening_rollup.roll_up_if_needed(db, 1) == 1500
    assert archive_files(db) == [first] and snapshot(db) == before
    assert count(db, 'listening_rolled_ids') == 1500


def test_rolled_detail_survives_in_the_archive_after_feed_deletion(db):
    store(db, [make(n) for n in range(1, 2501)])
    set_limit(db, 2000)
    listening_rollup.roll_up_if_needed(db, 1)
    db.delete_podcast('example-podcast')
    doc = json.loads(archive_files(db)[0].read_text())
    assert len(doc['sessions']) == 1500 and doc['sessions'][0]['slug'] == 'example-podcast'
    assert doc['sessions'][0]['title'] == 'Episode 0' and doc['sessions'][0]['showTitle'].startswith('Show')


def test_the_archive_keeps_every_session_field(db):
    entry = make(5, audio='publisher', mediaVersion=3, speed=1.5)
    row_amounts = session_amounts(entry)
    store(db, [entry] + [make(n) for n in range(10, 2500)])
    set_limit(db, 2000)
    listening_rollup.roll_up_if_needed(db, 1)
    doc = json.loads(archive_files(db)[0].read_text())
    got = next(s for s in doc['sessions'] if s['sourceId'] == entry['sessionId'])
    assert got['audio'] == 'publisher' and got['mediaVersion'] == 3 and got['speed'] == 1.5
    assert got['deviceId'] == 'device-a' and got['endReason'] == entry['endReason']
    assert got['adSecondsSaved'] == row_amounts['ad_seconds_saved']
    assert got['trimSavedSeconds'] == entry['trimSavedSeconds']


def test_a_rollup_failure_is_logged_and_never_raised(db, caplog, monkeypatch):
    store(db, [make(n) for n in range(1, 2501)])
    set_limit(db, 2000)
    monkeypatch.setattr(listening_rollup, 'archive_sessions', lambda *a, **k: (_ for _ in ()).throw(ValueError('x')))
    with caplog.at_level('ERROR'):
        assert listening_rollup.roll_up_if_needed(db, 1) == 0
    assert any('roll' in r.getMessage().lower() for r in caplog.records)


def test_removing_one_show_from_the_archive_rewrites_the_files(db):
    store(db, [make(n) for n in range(1, 2501)])
    set_limit(db, 2000)
    listening_rollup.roll_up_if_needed(db, 1)
    [path] = archive_files(db)
    before = json.loads(path.read_text())
    gone = SHOWS[0]
    removed = session_archive.remove_show_from_archive(Path(db.data_dir), 1, gone)
    after = json.loads(path.read_text())
    assert removed == sum(1 for s in before['sessions'] if s['showSourceId'] == gone) > 0
    assert all(s['showSourceId'] != gone for s in after['sessions'])
    assert gone not in {s['sourceId'] for s in after['shows']}
    assert len(after['sessions']) == len(before['sessions']) - removed
    assert list(Draft202012Validator(SCHEMA).iter_errors(after)) == []
    assert oct(path.stat().st_mode & 0o777) == '0o600' and not list(path.parent.glob('*.tmp'))


def test_removing_the_last_show_of_a_file_deletes_it(db):
    store(db, [make(n, show=SHOWS[0]) for n in range(1, 2501)])
    set_limit(db, 2000)
    listening_rollup.roll_up_if_needed(db, 1)
    assert session_archive.remove_show_from_archive(Path(db.data_dir), 1, SHOWS[0]) == 1500
    assert archive_files(db) == []


def test_removing_from_a_profile_without_an_archive_is_a_no_op(tmp_path):
    assert session_archive.remove_show_from_archive(tmp_path, 7, SHOWS[0]) == 0
    session_archive.remove_archive(tmp_path, 7)


def test_removing_a_profiles_archive_leaves_other_profiles(db):
    store(db, [make(n) for n in range(1, 2501)])
    set_limit(db, 2000)
    listening_rollup.roll_up_if_needed(db, 1)
    other = Path(db.data_dir) / 'session-archive' / '2'
    other.mkdir(parents=True)
    (other / 'sessions-1-1-aaaaaaaa.json').write_text('{}')
    session_archive.remove_archive(Path(db.data_dir), 1)
    assert archive_files(db) == [] and (other / 'sessions-1-1-aaaaaaaa.json').exists()
