"""The seven totals of a session and their split across local midnight."""
from datetime import datetime, timezone

from listening_sessions import round_seconds, session_amounts, session_parts

FIELDS = ('listened_ms', 'saved_by_speed_ms', 'saved_by_trimming_ms', 'skipped_ms', 'saved_by_ad_cuts_ms')


def _ms(text: str) -> int:
    return int(datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp() * 1000)


def _session(**over):
    body = {'sessionId': '7d1c2f0e-4b5a-4c3d-8e9f-0a1b2c3d4e5f', 'slug': 'example-podcast', 'episodeId': 'a1b2c3d4e5f6',
            'startedAt': _ms('2027-03-11T12:00:00'), 'utcOffsetMinutes': 0, 'wallSeconds': 100,
            'fromPositionSeconds': 0, 'toPositionSeconds': 100, 'speed': 1, 'trimSavedSeconds': 0,
            'skippedSeconds': 0, 'audio': 'clean', 'endReason': 'paused'}
    body.update(over)
    return body


def test_amounts_follow_the_agreed_rules():
    plain = session_amounts(_session())
    assert (plain['listened_ms'], plain['saved_by_speed_ms'], plain['saved_by_trimming_ms']) == (100_000, 0, 0)
    assert (plain['skipped_ms'], plain['saved_by_ad_cuts_ms'], plain['sessions'], plain['episodes_finished']) == (0, 0, 1, 0)

    fast = session_amounts(_session(wallSeconds=100, toPositionSeconds=160, trimSavedSeconds=10.5, speed=2))
    assert fast['saved_by_speed_ms'] == 49_500
    assert fast['saved_by_trimming_ms'] == 10_500
    assert session_amounts(_session(wallSeconds=200))['saved_by_speed_ms'] == 0
    assert session_amounts(_session(fromPositionSeconds=50, toPositionSeconds=10))['listened_ms'] == 100_000

    assert session_amounts(_session(skippedSeconds=30.25))['skipped_ms'] == 30_250
    assert session_amounts(_session(endReason='finished'))['episodes_finished'] == 1
    assert session_amounts(_session(endReason='switched'))['episodes_finished'] == 0


def test_ad_time_is_the_difference_between_the_ranges_on_clean_audio_only():
    cut = dict(fromPositionSeconds=100, toPositionSeconds=150, originalFromPositionSeconds=100,
               originalToPositionSeconds=160)
    clean = session_amounts(_session(**cut))
    assert clean['saved_by_ad_cuts_ms'] == 10_000
    assert clean['ad_seconds_saved'] == 10.0
    for audio in ('publisher', 'server_original'):
        assert session_amounts(_session(audio=audio, **cut))['saved_by_ad_cuts_ms'] == 0
    for missing in ('originalFromPositionSeconds', 'originalToPositionSeconds'):
        body = dict(cut, **{missing: None})
        assert session_amounts(_session(**body))['saved_by_ad_cuts_ms'] == 0
    assert session_amounts(_session(**dict(cut, originalToPositionSeconds=120)))['saved_by_ad_cuts_ms'] == 0


def test_one_part_when_the_session_stays_on_a_day():
    parts = session_parts(_session(endReason='finished', trimSavedSeconds=5))
    assert len(parts) == 1
    assert parts[0]['part'] == 0 and parts[0]['day'] == '2027-03-11' and parts[0]['hour'] == 12
    assert parts[0]['sessions'] == 1 and parts[0]['episodes_finished'] == 1
    assert parts[0]['saved_by_trimming_ms'] == 5000


def test_session_across_local_midnight_is_split():
    session = _session(startedAt=_ms('2027-03-11T04:50:00'), utcOffsetMinutes=-300, wallSeconds=1200,
                       fromPositionSeconds=0, toPositionSeconds=1380, trimSavedSeconds=60, skippedSeconds=30,
                       endReason='finished')
    parts = session_parts(session)
    assert [(p['part'], p['day'], p['hour']) for p in parts] == [(0, '2027-03-10', 23), (1, '2027-03-11', 0)]
    assert [p['listened_ms'] for p in parts] == [600_000, 600_000]
    assert [p['saved_by_trimming_ms'] for p in parts] == [30_000, 30_000]
    assert [p['skipped_ms'] for p in parts] == [15_000, 15_000]
    assert [p['sessions'] for p in parts] == [1, 0]
    assert [p['episodes_finished'] for p in parts] == [0, 1]


def test_split_parts_sum_to_the_unsplit_amounts_for_odd_values():
    session = _session(startedAt=_ms('2027-03-11T23:50:00'), wallSeconds=1234.567, fromPositionSeconds=10,
                       toPositionSeconds=2001.333, trimSavedSeconds=61.001, skippedSeconds=7.777,
                       originalFromPositionSeconds=10, originalToPositionSeconds=2100.123)
    whole = session_amounts(session)
    parts = session_parts(session)
    assert len(parts) == 2
    for field in FIELDS:
        assert sum(p[field] for p in parts) == whole[field], field
    assert sum(p['sessions'] for p in parts) == 1
    assert parts[0]['listened_ms'] == 600_000


def test_round_seconds_rounds_half_up_once():
    assert [round_seconds(ms) for ms in (0, 499, 500, 1499, 1500)] == [0, 0, 1, 1, 2]
