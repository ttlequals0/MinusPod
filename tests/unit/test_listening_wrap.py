"""The year wrap: numbers, local year, cache and its invalidation, and the wrap_ready announcement."""
from datetime import datetime, timezone

import pytest

import listening_stats
import listening_sync
from database import Database
from listening_sync import validate_request
from utils.source_guid import show_key

SLUG = 'example-podcast'
EPISODE = 'a1b2c3d4e5f0'
NOW = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)


def at(year, month, day, hour=12, offset=0, minute=0):
    local = datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp() * 1000
    return int(local - offset * 60_000)


def sid(number):
    return f'00000000-0000-4000-8000-{number:012d}'


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.create_podcast(SLUG, 'https://example.com/a.xml', 'Example Podcast')
    instance.upsert_episode(SLUG, EPISODE, title='Episode 0')
    instance.create_podcast('other-podcast', 'https://example.com/b.xml', 'Other Podcast')
    instance.upsert_episode('other-podcast', EPISODE, title='Other Episode')
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def session(number, started_at, wall=600, slug=SLUG, offset=0, **extra):
    return {'sessionId': sid(number), 'slug': slug, 'episodeId': EPISODE, 'startedAt': started_at,
            'utcOffsetMinutes': offset, 'wallSeconds': wall, 'fromPositionSeconds': 0, 'toPositionSeconds': wall * 2,
            'endReason': 'finished', **extra}


def sync(db, *sessions, profile_id=1, now=NOW_MS, days=None):
    body = {'deviceId': 'device-a', 'clientTime': now, 'since': 0, 'progress': [], 'pull': False}
    if sessions or days is None:
        body['sessions'] = {'cursor': 0, 'sessions': list(sessions)}
    if days is not None:
        body['statistics'] = {'cursor': 0, 'days': days}
    return listening_sync.sync(db, validate_request(body), now, profile_id=profile_id)


def roll(db, *numbers):
    with db.transaction(immediate=True) as conn:
        db.listening_roll_up(conn, [sid(n) for n in numbers], profile_id=1)


def events(db, profile_id=1):
    return db.get_connection().execute(
        "SELECT year FROM client_events WHERE type = 'wrap_ready' AND profile_id = ?", (profile_id,)).fetchall()


def test_wrap_numbers_for_a_year(db):
    sync(db, session(1, at(2026, 3, 1, 9), wall=600), session(2, at(2026, 3, 2, 9), wall=300),
         session(3, at(2026, 3, 3, 21), wall=900, slug='other-podcast'), session(4, at(2026, 7, 9, 9), wall=100),
         session(5, at(2025, 7, 9, 9), wall=5000))
    body = listening_stats.wrap(db, 1, 2026, 0, NOW)
    assert body['year'] == 2026 and body['listenedSeconds'] == 1900 and body['sessions'] == 4
    assert [(s['title'], s['listenedSeconds']) for s in body['topShows']] == [('Example Podcast', 1000), ('Other Podcast', 900)]
    assert body['topShows'][0]['showKey'] == show_key(db.get_podcast_row(SLUG))
    assert len(body['byMonth']) == 12 and [m['month'] for m in body['byMonth']] == list(range(1, 13))
    by_month = {m['month']: m['listenedSeconds'] for m in body['byMonth']}
    assert by_month[3] == 1800 and by_month[7] == 100 and by_month[1] == 0
    assert body['daysListened'] == 4 and body['longestStreakDays'] == 3 and body['busiestHour'] == 9


def test_a_session_after_midnight_offset_belongs_to_its_local_year(db):
    sync(db, session(1, at(2026, 12, 31, 23, offset=-300, minute=30), wall=60, offset=-300))
    assert listening_stats.wrap(db, 1, 2026, 0, NOW)['listenedSeconds'] == 60
    assert listening_stats.wrap(db, 1, 2027, 0, NOW) is None


def test_wrap_is_cached_and_recomputed_when_the_statistics_change(db, monkeypatch):
    sync(db, session(1, at(2026, 3, 1)))
    built = []
    real = listening_stats.build_wrap
    monkeypatch.setattr(listening_stats, 'build_wrap', lambda *a: built.append(a) or real(*a))
    first = listening_stats.wrap(db, 1, 2026, 0, NOW)
    assert listening_stats.wrap(db, 1, 2026, 0, NOW) == first and len(built) == 1
    sync(db, session(2, at(2026, 3, 2), wall=60))
    assert listening_stats.wrap(db, 1, 2026, 0, NOW)['listenedSeconds'] == 660 and len(built) == 2
    sync(db, session(3, at(2025, 3, 2), wall=60))
    listening_stats.wrap(db, 1, 2026, 0, NOW)
    assert len(built) == 3  # the version is the profile's, so another year's session also rebuilds


def test_counters_bump_the_version_too(db, monkeypatch):
    sync(db, session(1, at(2026, 3, 1)))
    first = listening_stats.wrap(db, 1, 2026, 0, NOW)
    sync(db, days=[{'deviceId': 'device-a', 'day': '2026-02-01', 'slug': SLUG, 'listened': 30}])
    assert db.stats_version(db.get_connection(), 1) > 0
    sync(db, session(2, at(2026, 4, 1), wall=60))
    assert listening_stats.wrap(db, 1, 2026, 0, NOW)['listenedSeconds'] == first['listenedSeconds'] + 60


def test_added_rollups_bump_the_version(db):
    sync(db, session(1, at(2026, 3, 1)))
    listening_stats.wrap(db, 1, 2026, 0, NOW)
    before = db.stats_version(db.get_connection(), 1)
    with db.transaction(immediate=True) as conn:
        assert db.listening_add_rollups(conn, [{'show_key': 'k', 'month': '2026-05', 'show_title': 'K', 'listened_ms': 5000,
                                                'saved_by_speed_ms': 0, 'saved_by_trimming_ms': 0, 'skipped_ms': 0,
                                                'saved_by_ad_cuts_ms': 0, 'sessions': 1, 'episodes_finished': 0,
                                                'days_mask': 4}], profile_id=1, import_id='imp') == 1
    assert db.stats_version(db.get_connection(), 1) == before + 1
    assert listening_stats.wrap(db, 1, 2026, 0, NOW)['listenedSeconds'] == 605


def test_wrap_is_none_for_a_year_without_listening_and_for_a_future_year(db):
    sync(db, session(1, at(2026, 3, 1)))
    assert listening_stats.wrap(db, 1, 2025, 0, NOW) is None
    assert listening_stats.wrap(db, 1, 2027, 0, NOW) is None
    assert listening_stats.wrap(db, 1, 2099, 0, NOW) is None
    assert listening_stats.wrap(db, 1, 1999, 0, NOW) is None


def test_the_current_year_is_a_so_far_summary(db):
    sync(db, session(1, at(2027, 1, 1)))
    assert listening_stats.wrap(db, 1, 2027, 0, NOW)['listenedSeconds'] == 600
    assert listening_stats.wrap(db, 1, 2027, -840, datetime(2026, 12, 31, 20, tzinfo=timezone.utc)) is None


def test_wrap_survives_a_rollup_exactly(db):
    sync(db, *[session(n, at(2026, 3, n), wall=0.4) for n in range(1, 6)])
    before = listening_stats.wrap(db, 1, 2026, 0, NOW)
    roll(db, 1, 2, 3)
    after = listening_stats.wrap(db, 1, 2026, 0, NOW)
    assert {k: v for k, v in after.items() if k != 'busiestHour'} == {k: v for k, v in before.items() if k != 'busiestHour'}
    assert after['busiestHour'] == before['busiestHour'] == 12


def test_wrap_ready_is_sent_once_after_the_year_ends(db):
    other = db.create_profile('second.user', 'Second')['id']
    sync(db, session(1, at(2026, 5, 1)), now=at(2026, 12, 31))
    assert events(db) == []
    sync(db, now=at(2027, 1, 2))
    assert [e['year'] for e in events(db)] == [2026]
    assert events(db, other) == []
    sync(db, session(2, at(2026, 6, 1)), now=at(2027, 1, 3))
    listening_stats.wrap(db, 1, 2026, 0, NOW)
    assert [e['year'] for e in events(db)] == [2026]
    db.get_connection().execute("DELETE FROM client_events")
    db.get_connection().commit()
    sync(db, now=at(2027, 1, 4))
    assert events(db) == []


def test_wrap_ready_needs_listening_in_the_year_and_the_listeners_zone(db):
    sync(db, session(1, at(2025, 5, 1)), now=at(2027, 1, 2))
    assert events(db) == []
    other = db.create_profile('second.user', 'Second')['id']
    local_evening = at(2026, 12, 31, 23, offset=-300)
    sync(db, session(2, at(2026, 12, 31, 22, offset=-300), wall=60, offset=-300), profile_id=other, now=local_evening)
    assert events(db, other) == []  # 2026-12-31 23:00 local: the year has not ended there
    sync(db, profile_id=other, now=at(2027, 1, 1, 0, offset=-300))
    assert [e['year'] for e in events(db, other)] == [2026]
