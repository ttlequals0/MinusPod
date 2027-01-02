"""Statistics of a profile: totals from parts, rollups and early counters, groups, today, history and insights."""
from datetime import datetime, timezone

import pytest

import listening_stats
import listening_sync
from database import Database
from listening_sync import validate_request
from utils.source_guid import show_key

SLUG = 'example-podcast'
EPISODE = 'a1b2c3d4e5f0'
OTHER_EPISODE = 'a1b2c3d4e5f1'
NOW = datetime(2027, 1, 2, 23, 30, tzinfo=timezone.utc)


def at(year, month, day, hour=12, offset=0):
    """Epoch milliseconds of a local wall time at a UTC offset in minutes."""
    local = datetime(year, month, day, hour, tzinfo=timezone.utc).timestamp() * 1000
    return int(local - offset * 60_000)


def sid(number):
    return f'00000000-0000-4000-8000-{number:012d}'


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.create_podcast(SLUG, 'https://example.com/a.xml', 'Example Podcast')
    instance.upsert_episode(SLUG, EPISODE, title='Episode 0')
    instance.upsert_episode(SLUG, OTHER_EPISODE, title='Episode 1')
    instance.create_podcast('other-podcast', 'https://example.com/b.xml', 'Other Podcast')
    instance.upsert_episode('other-podcast', EPISODE, title='Other Episode')
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def session(number, started_at, wall=600, slug=SLUG, episode=EPISODE, offset=0, **extra):
    return {'sessionId': sid(number), 'slug': slug, 'episodeId': episode, 'startedAt': started_at,
            'utcOffsetMinutes': offset, 'wallSeconds': wall, 'fromPositionSeconds': 0,
            'toPositionSeconds': wall * 2, 'endReason': 'paused', **extra}


def store(db, *sessions, profile_id=1, statistics=None):
    body = {'deviceId': 'device-a', 'clientTime': 1, 'since': 0, 'progress': [], 'pull': False,
            'sessions': {'cursor': 0, 'sessions': list(sessions)}}
    if statistics is not None:
        body['statistics'] = {'cursor': 0, 'days': statistics}
    listening_sync.sync(db, validate_request(body), 1, profile_id=profile_id)


def counters(db, *days, profile_id=1):
    body = {'deviceId': 'device-a', 'clientTime': 1, 'since': 0, 'progress': [], 'pull': False,
            'statistics': {'cursor': 0, 'days': list(days)}}
    listening_sync.sync(db, validate_request(body), 1, profile_id=profile_id)


def counter_day(day, listened, slug=SLUG):
    return {'deviceId': 'device-a', 'day': day, 'slug': slug, 'listened': listened, 'savedBySpeed': 10}


def roll(db, *numbers, profile_id=1):
    with db.transaction(immediate=True) as conn:
        db.listening_roll_up(conn, [sid(n) for n in numbers], profile_id=profile_id)


def show_key_of(db, slug=SLUG):
    return show_key(db.get_podcast_row(slug))


def test_totals_are_the_sum_of_rollups_sessions_and_early_counters(db):
    counters(db, counter_day('2026-12-20', 1000))
    store(db, session(1, at(2026, 12, 28), wall=0.4), session(2, at(2026, 12, 29), wall=0.4),
          session(3, at(2026, 12, 30), wall=0.4))
    roll(db, 1)
    summary = listening_stats.summary(db, 1, None, NOW)
    assert summary['listenedSeconds'] == 1001
    assert summary['savedBySpeedSeconds'] == 11
    assert summary['sessions'] == 3 and summary['since'] == '2026-12-20'


def test_groups_by_day_show_episode_hour(db):
    store(db, session(1, at(2026, 12, 28, 9), wall=300), session(2, at(2026, 12, 28, 21), wall=200, episode=OTHER_EPISODE),
          session(3, at(2026, 12, 29, 9), wall=100, slug='other-podcast'))
    rng = ('2026-12-01', '2026-12-31')
    days = listening_stats.stats_groups(db, 1, *rng, 'day')
    assert [(g['key'], g['listenedSeconds']) for g in days] == [('2026-12-28', 500), ('2026-12-29', 100)]
    hours = listening_stats.stats_groups(db, 1, *rng, 'hour')
    assert [g['key'] for g in hours] == ['9', '21'] and [g['listenedSeconds'] for g in hours] == [400, 200]
    shows = listening_stats.stats_groups(db, 1, *rng, 'show')
    assert [(g['key'], g['title'], g['listenedSeconds']) for g in shows] == [
        (show_key_of(db), 'Example Podcast', 500), (show_key_of(db, 'other-podcast'), 'Other Podcast', 100)]
    episodes = listening_stats.stats_groups(db, 1, *rng, 'episode')
    assert [(g['key'], g['title']) for g in episodes][0] == (f'{show_key_of(db)}/{EPISODE}', 'Episode 0')
    assert [g['listenedSeconds'] for g in episodes] == [300, 200, 100]


def test_day_uses_the_session_offset_not_the_server_zone(db):
    db.set_setting('notification_timezone', 'Asia/Tokyo')
    store(db, session(1, at(2026, 12, 28, 23, offset=-300), wall=60, offset=-300))
    days = listening_stats.stats_groups(db, 1, '2026-12-01', '2026-12-31', 'day')
    assert [g['key'] for g in days] == ['2026-12-28']
    assert listening_stats.stats_groups(db, 1, '2026-12-01', '2026-12-31', 'hour')[0]['key'] == '23'


def test_midnight_split_day_groups(db):
    store(db, session(1, at(2026, 12, 28, 23) + 30 * 60_000, wall=3600))
    days = listening_stats.stats_groups(db, 1, '2026-12-01', '2026-12-31', 'day')
    assert [(g['key'], g['listenedSeconds']) for g in days] == [('2026-12-28', 1800), ('2026-12-29', 1800)]
    assert sum(g['sessions'] for g in days) == 1


def test_show_group_counts_a_rollup_only_for_whole_months_in_range(db):
    store(db, session(1, at(2026, 11, 10), wall=100), session(2, at(2026, 12, 10), wall=200),
          session(3, at(2026, 12, 20), wall=400))
    roll(db, 1, 2)
    key = show_key_of(db)
    whole = listening_stats.stats_groups(db, 1, '2026-11-01', '2026-12-31', 'show')
    assert [(g['key'], g['listenedSeconds']) for g in whole] == [(key, 700)]
    partial = listening_stats.stats_groups(db, 1, '2026-12-05', '2026-12-31', 'show')
    assert [(g['key'], g['listenedSeconds']) for g in partial] == [(key, 400)]
    assert listening_stats.stats_groups(db, 1, '2026-11-01', '2026-12-31', 'day')[0]['key'] == '2026-12-20'


def streak_sessions(db):
    store(db, session(1, at(2026, 12, 31, 12), wall=60), session(2, at(2027, 1, 1, 12, offset=840), wall=60, offset=840))


def test_today_uses_query_offset_then_latest_session_then_instance_zone(db):
    streak_sessions(db)
    assert listening_stats.summary(db, 1, -840, NOW)['currentStreakDays'] == 2
    assert listening_stats.summary(db, 1, None, NOW)['currentStreakDays'] == 0


def test_today_falls_back_to_the_instance_zone_without_sessions(db):
    counters(db, counter_day('2026-12-31', 5), counter_day('2027-01-01', 5))
    db.set_setting('notification_timezone', 'America/Los_Angeles')
    assert listening_stats.summary(db, 1, None, NOW)['currentStreakDays'] == 2
    db.set_setting('notification_timezone', 'Pacific/Kiritimati')
    assert listening_stats.summary(db, 1, None, NOW)['currentStreakDays'] == 0


def test_streaks_survive_a_rollup(db):
    store(db, *[session(n, at(2026, 12, n, 12), wall=60) for n in range(1, 6)], session(9, at(2026, 12, 20), wall=60))
    before = listening_stats.summary(db, 1, 0, NOW)
    roll(db, 1, 2, 3, 4, 5)
    after = listening_stats.summary(db, 1, 0, NOW)
    assert before['longestStreakDays'] == after['longestStreakDays'] == 5
    assert before['since'] == after['since'] == '2026-12-01'
    assert {k: v for k, v in after.items()} == before


def test_history_latest_first_paging_and_cursor(db):
    t = at(2026, 12, 28)
    store(db, session(1, t), session(2, t), session(3, t + 1000), session(4, t + 2000), session(5, t - 1000))
    db.get_connection().execute("DELETE FROM episodes WHERE episode_id = ?", (EPISODE,))
    db.get_connection().commit()
    first = listening_stats.history(db, 1, None, 2)
    assert [s['sessionId'] for s in first['sessions']] == [sid(4), sid(3)] and first['nextCursor']
    second = listening_stats.history(db, 1, first['nextCursor'], 2)
    assert [s['sessionId'] for s in second['sessions']] == [sid(2), sid(1)]
    third = listening_stats.history(db, 1, second['nextCursor'], 2)
    assert [s['sessionId'] for s in third['sessions']] == [sid(5)] and third['nextCursor'] is None
    assert third['sessions'][0]['title'] == 'Episode 0'
    with pytest.raises(ValueError):
        listening_stats.history(db, 1, 'not-a-cursor', 2)


def progress(episode, position, played=False, duration=1000.0, slug=SLUG):
    return {'slug': slug, 'episodeId': episode, 'positionSeconds': position, 'durationSeconds': duration,
            'played': played, 'changedAt': 1}


def test_insights_from_progress(db):
    db.upsert_episode(SLUG, 'a1b2c3d4e5f2', title='Episode 2')
    db.upsert_episode(SLUG, 'a1b2c3d4e5f3', title='Episode 3')
    body = {'deviceId': 'device-a', 'clientTime': 1, 'since': 0, 'pull': False, 'progress': [
        progress(EPISODE, 500.0), progress(OTHER_EPISODE, 100.0), progress('a1b2c3d4e5f2', 1000.0, played=True),
        progress('a1b2c3d4e5f3', 0.0, played=True)]}
    listening_sync.sync(db, validate_request(body), 1, profile_id=1)
    body['progress'] = [progress(EPISODE, 0.0, slug='other-podcast')]
    listening_sync.sync(db, validate_request(body), 2, profile_id=1)
    shows = listening_stats.insights(db, 1)['shows']
    assert len(shows) == 1
    assert shows[0]['showKey'] == show_key_of(db) and shows[0]['title'] == 'Example Podcast'
    assert shows[0]['episodesStarted'] == 4 and shows[0]['episodesFinished'] == 2
    assert shows[0]['completionRate'] == 0.5 and shows[0]['medianDropOffFraction'] == pytest.approx(0.3)


def test_other_profile_is_invisible(db):
    other = db.create_profile('second.user', 'Second')['id']
    store(db, session(1, at(2026, 12, 28)), profile_id=other)
    assert listening_stats.summary(db, 1, 0, NOW)['sessions'] == 0
    assert listening_stats.stats_groups(db, 1, '2026-12-01', '2026-12-31', 'day') == []
    assert listening_stats.history(db, 1, None, 10)['sessions'] == []
    assert listening_stats.summary(db, other, 0, NOW)['sessions'] == 1


def test_empty_profile_returns_zeros_and_null_since(db):
    assert listening_stats.summary(db, 1, 0, NOW) == {
        'listenedSeconds': 0, 'savedBySpeedSeconds': 0, 'savedByTrimmingSeconds': 0, 'skippedSeconds': 0,
        'savedByAdCutsSeconds': 0, 'sessions': 0, 'episodesFinished': 0, 'since': None,
        'currentStreakDays': 0, 'longestStreakDays': 0}
    assert listening_stats.insights(db, 1) == {'shows': []}
