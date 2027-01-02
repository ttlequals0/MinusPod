"""The listener's local day: parts of a session, month and day masks, today, streaks."""
from datetime import date, datetime, timezone, tzinfo
from zoneinfo import ZoneInfo

from client_api.playback import show_key as playback_show_key
from listening_time import day_bit, local_parts, mask_days, month_of, resolve_today, streaks
from utils.source_guid import show_key

MS_HOUR = 3_600_000


def _ms(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp() * 1000)


def test_session_at_2300_with_minus_300_is_counted_on_the_local_day():
    started = _ms('2027-03-11T04:00:00')
    assert local_parts(started, -300, 600_000) == [(0, '2027-03-10', 23, 600_000)]


def test_session_across_local_midnight_is_split():
    started = _ms('2027-03-11T04:50:00')
    assert local_parts(started, -300, 1_200_000) == [
        (0, '2027-03-10', 23, 600_000), (1, '2027-03-11', 0, 600_000)]


def test_session_ending_exactly_at_midnight_stays_on_one_day():
    started = _ms('2027-03-11T04:50:00')
    assert local_parts(started, -300, 600_000) == [(0, '2027-03-10', 23, 600_000)]


def test_a_day_long_session_touches_two_days():
    started = _ms('2027-03-11T12:00:00')
    parts = local_parts(started, 0, 86_400_000)
    assert [(p[0], p[1]) for p in parts] == [(0, '2027-03-11'), (1, '2027-03-12')]
    assert sum(p[3] for p in parts) == 86_400_000


def test_extreme_offsets():
    assert local_parts(0, 840, 1000) == [(0, '1970-01-01', 14, 1000)]
    assert local_parts(0, -840, 1000) == [(0, '1969-12-31', 10, 1000)]
    assert local_parts(_ms('2099-12-31T23:00:00'), 840, 1000) == [(0, '2100-01-01', 13, 1000)]


def test_month_and_day_bits_round_trip():
    assert month_of('2027-03-10') == '2027-03'
    assert day_bit('2027-03-01') == 1
    assert day_bit('2027-03-31') == 1 << 30
    mask = day_bit('2027-03-02') | day_bit('2027-03-10') | day_bit('2027-03-31')
    assert mask_days('2027-03', mask) == ['2027-03-02', '2027-03-10', '2027-03-31']
    assert mask_days('2027-03', 0) == []


def test_streaks():
    today = date(2027, 3, 10)
    assert streaks([], today) == (0, 0)
    assert streaks(['2027-03-10', '2027-03-09', '2027-03-08', '2027-03-01'], today) == (3, 3)
    assert streaks(['2027-03-09', '2027-03-08'], today) == (2, 2)
    assert streaks(['2027-03-07', '2027-03-08'], today) == (0, 2)
    assert streaks(['2027-03-01', '2027-03-02', '2027-03-03', '2027-03-09'], today) == (1, 3)
    future = ['2027-03-12', '2027-03-13', '2027-03-14', '2027-03-15']
    assert streaks(future + ['2027-03-10'], today) == (1, 4)
    assert streaks(['2027-03-10', '2027-03-10'], today) == (1, 1)


def test_resolve_today_prefers_query_then_session_then_zone():
    now = datetime(2027, 3, 10, 23, 30, tzinfo=timezone.utc)
    tokyo: tzinfo = ZoneInfo('Asia/Tokyo')
    assert resolve_today(-300, 540, tokyo, now) == date(2027, 3, 10)
    assert resolve_today(None, 540, tokyo, now) == date(2027, 3, 11)
    assert resolve_today(None, None, ZoneInfo('America/New_York'), now) == date(2027, 3, 10)
    assert resolve_today(None, None, tokyo, now) == date(2027, 3, 11)
    assert resolve_today(0, 840, tokyo, now) == date(2027, 3, 10)


def test_show_key_is_shared():
    podcast = {'source_guid': '3f8b7c1e-0d2a-5b6c-9e4f-1a2b3c4d5e6f', 'source_url': 'https://feeds.example.com/rss'}
    assert playback_show_key is show_key
    assert show_key(podcast) == podcast['source_guid']
    assert show_key({'source_url': 'https://feeds.example.com/rss'}) == playback_show_key(
        {'source_url': 'https://feeds.example.com/rss'})
    assert show_key({}) is None
