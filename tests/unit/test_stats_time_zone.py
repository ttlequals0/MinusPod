"""Day-based stats bucket in the viewer's time zone (tz query parameter, else UTC)."""
import os
import sqlite3
import tempfile
from datetime import timezone
from unittest.mock import patch

import pytest

os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='stats-tz-test-'))

from api import get_database
from database.stats import _date_range_clauses, _local_day_start
from utils.time import is_valid_timezone, resolve_display_timezone

# 2026-12-06 is a Sunday; Stockholm is UTC+1 in winter, so 23:30Z is already Monday there.
SUNDAY_LATE_UTC = '2026-12-06T23:30:00Z'
STOCKHOLM = 'Europe/Stockholm'


@pytest.fixture(autouse=True)
def _no_server_tz(monkeypatch):
    monkeypatch.delenv('TZ', raising=False)


def _record(db, processed_at, ads=1, episode_id='ep1'):
    if not db.get_podcast_by_slug('tz-show'):
        db.create_podcast('tz-show', 'https://example.com/tz.xml', 'TZ Show')
    podcast = db.get_podcast_by_slug('tz-show')
    run_id = db.record_processing_history(
        podcast_id=podcast['id'], podcast_slug='tz-show', podcast_title='TZ Show',
        episode_id=episode_id, episode_title=episode_id, status='completed', ads_detected=ads)
    conn = db.get_connection()
    conn.execute("UPDATE processing_history SET processed_at = ? WHERE id = ?", (processed_at, run_id))
    conn.commit()


def _by_day(db, **kwargs):
    return {d['dayIndex']: d for d in db.get_stats_by_day(**kwargs)}


def test_by_day_defaults_to_utc_weekdays(temp_db):
    _record(temp_db, SUNDAY_LATE_UTC, ads=4)
    days = _by_day(temp_db)
    assert days[0]['count'] == 1 and days[0]['avgAds'] == 4
    assert days[1]['count'] == 0


def test_by_day_buckets_in_requested_zone(temp_db):
    _record(temp_db, SUNDAY_LATE_UTC, ads=4)
    days = _by_day(temp_db, tz_name=STOCKHOLM)
    assert days[1]['count'] == 1 and days[1]['avgAds'] == 4
    assert days[0]['count'] == 0


def test_by_day_uses_the_offset_in_force_at_each_row(temp_db):
    # Sunday 22:30Z is Sunday 23:30 in winter (UTC+1) but Monday 00:30 in summer (UTC+2).
    _record(temp_db, '2026-12-06T22:30:00Z', episode_id='winter')
    _record(temp_db, '2026-06-07T22:30:00Z', episode_id='summer')
    days = _by_day(temp_db, tz_name=STOCKHOLM)
    assert days[0]['count'] == 1 and days[1]['count'] == 1


def test_by_day_keeps_response_shape(temp_db):
    result = temp_db.get_stats_by_day(tz_name=STOCKHOLM)
    assert [d['dayIndex'] for d in result] == list(range(7))
    assert result[0] == {'day': 'Sunday', 'dayIndex': 0, 'count': 0, 'avgAds': 0}
    assert result[6]['day'] == 'Saturday'


@pytest.mark.parametrize('bad', ['Not/AZone', '', 'Europe/Stockholm; DROP', None])
def test_by_day_invalid_tz_falls_back_to_utc(temp_db, bad):
    _record(temp_db, SUNDAY_LATE_UTC)
    days = _by_day(temp_db, tz_name=bad)
    assert days[0]['count'] == 1


@pytest.mark.parametrize('pseudo', ['localtime', 'posixrules', 'Factory'])
def test_pseudo_zones_are_rejected(temp_db, pseudo):
    _record(temp_db, SUNDAY_LATE_UTC)
    assert not is_valid_timezone(pseudo)
    assert resolve_display_timezone(pseudo) is timezone.utc
    assert _by_day(temp_db, tz_name=pseudo)[0]['count'] == 1


@pytest.mark.parametrize('name', ['Asia/Calcutta', 'UTC'])
def test_legacy_and_utc_names_are_accepted(name):
    assert is_valid_timezone(name)


def test_server_tz_env_is_ignored_without_tz_param(temp_db, monkeypatch):
    _record(temp_db, SUNDAY_LATE_UTC)
    monkeypatch.setenv('TZ', STOCKHOLM)
    assert resolve_display_timezone(None) is timezone.utc
    assert _by_day(temp_db)[0]['count'] == 1
    assert _by_day(temp_db)[1]['count'] == 0
    assert _by_day(temp_db, tz_name='Not/AZone')[0]['count'] == 1


def test_legacy_iana_name_buckets_like_its_canonical_zone(temp_db):
    # 2026-12-06T20:00Z is already Monday 01:30 in India (UTC+5:30), still Sunday in UTC.
    _record(temp_db, '2026-12-06T20:00:00Z')
    legacy = _by_day(temp_db, tz_name='Asia/Calcutta')
    canonical = _by_day(temp_db, tz_name='Asia/Kolkata')
    assert legacy == canonical
    assert legacy[1]['count'] == 1 and legacy[0]['count'] == 0


# from/to: whole local days, converted to UTC instants.

def _rows_in_range(timestamps, from_date, to_date, zone_name):
    conn = sqlite3.connect(':memory:')
    conn.execute('CREATE TABLE t (created_at TEXT)')
    conn.executemany('INSERT INTO t VALUES (?)', [(ts,) for ts in timestamps])
    clauses, params = _date_range_clauses(
        'created_at', from_date, to_date, resolve_display_timezone(zone_name))
    where = ' AND '.join(clauses) or '1 = 1'
    query = f'SELECT created_at FROM t WHERE {where} ORDER BY created_at'  # noqa: S608
    return [r[0] for r in conn.execute(query, params)]


def test_from_to_without_zone_is_whole_utc_days():
    assert _local_day_start('2026-09-14') == '2026-09-14T00:00:00Z'
    clauses, params = _date_range_clauses('created_at', '2026-09-14', '2026-09-14')
    assert params == ['2026-09-14T00:00:00Z', '2026-09-15T00:00:00Z']


def test_timestamp_just_after_local_midnight_belongs_to_that_local_day():
    stamps = ['2026-12-06T22:59:59Z', '2026-12-06T23:00:00Z', '2026-12-07T22:59:59Z', '2026-12-07T23:00:00Z']
    got = _rows_in_range(stamps, '2026-12-07', '2026-12-07', STOCKHOLM)
    assert got == ['2026-12-06T23:00:00Z', '2026-12-07T22:59:59Z']


def test_from_only_and_to_only_use_the_zone():
    stamps = ['2026-12-06T22:59:59Z', '2026-12-06T23:30:00Z']
    assert _rows_in_range(stamps, '2026-12-07', None, STOCKHOLM) == ['2026-12-06T23:30:00Z']
    assert _rows_in_range(stamps, None, '2026-12-06', STOCKHOLM) == ['2026-12-06T22:59:59Z']


def test_spring_forward_day_is_23_hours_long():
    # Stockholm 2026-03-29: clocks go 02:00 -> 03:00, local day = 2026-03-28T23:00Z .. 2026-03-29T22:00Z.
    stamps = ['2026-03-28T22:59:59Z', '2026-03-28T23:30:00Z', '2026-03-29T21:59:59Z',
              '2026-03-29T22:00:00Z', '2026-03-29T22:30:00Z']
    got = _rows_in_range(stamps, '2026-03-29', '2026-03-29', STOCKHOLM)
    assert got == ['2026-03-28T23:30:00Z', '2026-03-29T21:59:59Z']
    # 00:30 local on the 30th (+02:00) is the next local day, not the 29th.
    assert _rows_in_range(stamps, '2026-03-30', '2026-03-30', STOCKHOLM) == [
        '2026-03-29T22:00:00Z', '2026-03-29T22:30:00Z']


def test_fall_back_day_is_25_hours_long():
    # Stockholm 2026-10-25: local day = 2026-10-24T22:00Z .. 2026-10-25T23:00Z.
    stamps = ['2026-10-24T21:59:59Z', '2026-10-24T22:00:00Z', '2026-10-25T22:30:00Z', '2026-10-25T23:00:00Z']
    got = _rows_in_range(stamps, '2026-10-25', '2026-10-25', STOCKHOLM)
    assert got == ['2026-10-24T22:00:00Z', '2026-10-25T22:30:00Z']


def test_timestamp_input_maps_to_its_local_day():
    # 2026-12-06T23:30Z is Monday 2026-12-07 in Stockholm.
    zone = resolve_display_timezone(STOCKHOLM)
    assert _local_day_start('2026-12-06T23:30:00Z', zone) == '2026-12-06T23:00:00Z'


# route path, database method it calls
TZ_ROUTES = [
    ('by-day', 'get_stats_by_day', []),
    ('model-usage', 'get_model_usage_stats', ([], 0)),
    ('episode-costs', 'get_episode_cost_stats', ([], 0)),
    ('systemone', 'get_systemone_stats', {}),
    ('llm', 'get_llm_stats', {}),
    ('audio-matching', 'get_audio_matching_stats', {}),
    ('cleanup', 'get_cleanup_stats', {}),
    ('ledger-filter-options', 'get_ledger_filter_options', []),
]


@pytest.fixture
def authed_client(app_client):
    with app_client.session_transaction() as sess:
        sess['authenticated'] = True
    app_client.get('/api/v1/auth/status')
    return app_client


@pytest.mark.parametrize('route,method,returns', TZ_ROUTES)
def test_every_tz_route_passes_tz_to_the_database(authed_client, route, method, returns):
    db = get_database()
    with patch.object(db, method, return_value=returns) as call, \
            patch.object(db, 'history_backfill_pending', return_value=False):
        assert authed_client.get(f'/api/v1/stats/{route}?tz={STOCKHOLM}').status_code == 200
        assert call.call_args.kwargs['tz_name'] == STOCKHOLM
        assert authed_client.get(f'/api/v1/stats/{route}').status_code == 200
        assert call.call_args.kwargs['tz_name'] is None


@pytest.mark.parametrize('query', [
    'from=0001-01-01&tz=Asia/Tokyo',
    'to=9999-12-31&tz=America/Los_Angeles',
    'to=9999-12-31T23:00:00-05:00&tz=America/Los_Angeles',
])
@pytest.mark.parametrize('route', ['llm', 'audio-matching', 'model-usage'])
def test_dates_beyond_the_datetime_range_are_a_400_not_a_500(authed_client, route, query):
    response = authed_client.get(f'/api/v1/stats/{route}?{query}')
    assert response.status_code == 400
