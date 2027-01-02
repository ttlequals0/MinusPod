"""The configuration export carries sessions, rollups and counters per profile, and the import restores them."""
import json

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('config_transfer_statistics_test_')

import config_transfer  # noqa: E402
import listening_sync  # noqa: E402
from config_transfer import ConfigTransferError  # noqa: E402
from database.listening import LISTENING_TABLES  # noqa: E402
from database.listening_stats import COUNTS  # noqa: E402

NOW = 1_800_000_000_000
DAY_MS = 86_400_000
SLUG = 'example-podcast'
EPISODE = 'a1b2c3d4e5f6'
UUID = '0b7c1a52-3f0e-4d6e-9c1a-5a8e2f4d7b{:02d}'


def session(number, **extra):
    return {'sessionId': UUID.format(number), 'slug': SLUG, 'episodeId': EPISODE, 'startedAt': NOW + number * 3_600_000,
            'utcOffsetMinutes': -300 if number % 2 else 120, 'wallSeconds': 100.25 + number,
            'fromPositionSeconds': 0, 'toPositionSeconds': 260.5 + number, 'originalFromPositionSeconds': 0,
            'originalToPositionSeconds': 300.75 + number, 'trimSavedSeconds': 1.5, 'skippedSeconds': 2.25,
            'speed': 1.5, 'endReason': 'finished' if number % 3 == 0 else 'paused', **extra}


def sync(db, device='phone', **fields):
    request = {'deviceId': device, 'clientTime': NOW, **fields}
    return listening_sync.sync(db, listening_sync.validate_request(request), NOW, profile_id=1)


@pytest.fixture
def source(temp_db):
    temp_db.create_podcast(SLUG, 'local://example-podcast', 'Example', feed_type='local')
    temp_db.upsert_episode(SLUG, EPISODE, title='One')
    sync(temp_db, statistics={'days': [{'deviceId': 'phone', 'day': '2026-11-20', 'slug': SLUG, 'listened': 90,
                                        'savedBySpeed': 10, 'skipped': 3}]})
    crossing = session(7, startedAt=NOW - NOW % DAY_MS + DAY_MS - 30_000, utcOffsetMinutes=0, wallSeconds=200)
    sync(temp_db, sessions={'sessions': [session(n) for n in range(1, 7)] + [crossing]})
    sync(temp_db, 'tablet', sessions={'sessions': [session(8, audio='publisher', showKey='7c1a52b0-3f0e-4d6e-9c1a-5a8e2f4d7b10'),
                                                   session(9, slug='gone-feed', episodeId='zz')]})
    conn = temp_db.get_connection()
    oldest = [r['session_id'] for r in temp_db.listening_oldest_sessions(conn, 3, profile_id=1)]
    with temp_db.transaction(immediate=True) as tx:
        temp_db.listening_roll_up(tx, oldest, profile_id=1)
    return temp_db


def wipe(db):
    conn = db.get_connection()
    for table in LISTENING_TABLES:
        if table not in ('listening_totals',):
            conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.execute('DELETE FROM listening_totals')
    conn.commit()


def snapshot(db):
    conn = db.get_connection()
    summary = db.stats_summary(conn, 1)
    return {
        'totals': {name: summary[name] for name in COUNTS}, 'since': summary['since'],
        'sessions': [dict(r) for r in conn.execute('SELECT * FROM listening_sessions ORDER BY started_at, session_id')],
        'parts': [dict(r) for r in conn.execute('SELECT * FROM listening_session_parts ORDER BY session_id, part')],
        'rollups': [dict(r) for r in conn.execute('SELECT * FROM listening_rollups ORDER BY show_key, month, import_id')],
        'counters': [{k: v for k, v in dict(r).items() if k != 'seq'}
                     for r in conn.execute('SELECT * FROM listening_statistics ORDER BY day, slug')],
        'closed': db.listening_counters_closed(conn, profile_id=1),
    }


def restore(db, document, monkeypatch):
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    preview = config_transfer.build_preview(db, document, 'everything')
    config_transfer.apply_config(db, document, 'everything', None, preview['previewToken'])
    return preview


def same_except_seq(before, after):
    strip = lambda rows: [{k: v for k, v in r.items() if k != 'seq'} for r in rows]  # noqa: E731
    assert strip(after['sessions']) == strip(before['sessions'])
    assert {k: v for k, v in after.items() if k != 'sessions'} == {k: v for k, v in before.items() if k != 'sessions'}


def test_the_export_holds_sessions_rollups_and_the_counter_flag(source):
    section = config_transfer.export_config(source, '3.0.0')['listening']['profiles']['owner']
    assert len(section['sessions']) == 6 and len(section['rollups']) >= 1 and section['countersClosed'] is True
    assert 'omitted' not in section and section['statistics'][0]['listened'] == 90
    assert {s['showKey'] for s in section['sessions']} >= {'7c1a52b0-3f0e-4d6e-9c1a-5a8e2f4d7b10'}


def test_export_then_import_reproduces_sessions_parts_rollups_counters_and_totals(source, monkeypatch):
    before = snapshot(source)
    assert before['rollups'] and before['parts'] and before['counters'] and before['closed']
    document = json.loads(json.dumps(config_transfer.export_config(source, '3.0.0')))
    wipe(source)
    restore(source, document, monkeypatch)
    same_except_seq(before, snapshot(source))


def test_importing_twice_does_not_double_count(source, monkeypatch):
    document = json.loads(json.dumps(config_transfer.export_config(source, '3.0.0')))
    before = snapshot(source)
    wipe(source)
    restore(source, document, monkeypatch)
    restore(source, document, monkeypatch)
    same_except_seq(before, snapshot(source))


def test_importing_into_a_profile_that_has_some_of_the_sessions_keeps_one_copy(source, monkeypatch):
    document = json.loads(json.dumps(config_transfer.export_config(source, '3.0.0')))
    before = snapshot(source)
    restore(source, document, monkeypatch)
    same_except_seq(before, snapshot(source))
    conn = source.get_connection()
    conn.execute('DELETE FROM listening_sessions WHERE session_id IN (?, ?)', (UUID.format(5), UUID.format(6)))
    conn.execute('DELETE FROM listening_session_parts WHERE session_id IN (?, ?)', (UUID.format(5), UUID.format(6)))
    conn.commit()
    restore(source, document, monkeypatch)
    same_except_seq(before, snapshot(source))


def test_an_import_never_lowers_a_total_the_destination_already_has(source, monkeypatch):
    document = json.loads(json.dumps(config_transfer.export_config(source, '3.0.0')))
    for row in document['listening']['profiles']['owner']['rollups']:
        row['listenedMs'] = 0
    before = snapshot(source)
    restore(source, document, monkeypatch)
    assert snapshot(source)['totals'] == before['totals']


def test_a_profile_with_no_sessions_keeps_its_counters_open(temp_db, monkeypatch):
    temp_db.create_podcast(SLUG, 'local://example-podcast', 'Example', feed_type='local')
    sync(temp_db, statistics={'days': [{'deviceId': 'phone', 'day': '2026-11-20', 'slug': SLUG, 'listened': 90}]})
    document = json.loads(json.dumps(config_transfer.export_config(temp_db, '3.0.0')))
    section = document['listening']['profiles']['owner']
    assert 'sessions' not in section and 'countersClosed' not in section
    wipe(temp_db)
    restore(temp_db, document, monkeypatch)
    assert temp_db.listening_counters_closed(temp_db.get_connection(), profile_id=1) is False
    assert snapshot(temp_db)['totals']['listened_ms'] == 90_000


def test_an_oversize_export_reports_the_omitted_sessions_and_keeps_rollups_and_counters(source, monkeypatch):
    full = config_transfer.export_config(source, '3.0.0')
    selected = [f['slug'] for f in full['feeds']]
    trimmed = {k: v for k, v in full['listening']['profiles']['owner'].items() if k not in ('sessions', 'libraryId')}
    envelope = {**full, 'listening': {'profiles': {'owner': {**trimmed, 'omitted': ['items', 'sessions']}}}}
    monkeypatch.setattr(config_transfer, 'MAX_CONFIG_REQUEST_BYTES',
                        config_transfer._envelope_size(envelope, 'everything', selected) + 300)
    section = config_transfer.export_config(source, '3.0.0')['listening']['profiles']['owner']
    assert section['omitted'] == ['items', 'sessions'] and 'sessions' not in section and 'libraryId' not in section
    assert section['rollups'] and section['statistics'] and section['countersClosed'] is True


def test_an_import_of_an_export_without_sessions_warns_and_keeps_the_destination_sessions(source, monkeypatch):
    document = json.loads(json.dumps(config_transfer.export_config(source, '3.0.0')))
    section = document['listening']['profiles']['owner']
    del section['sessions']
    section['omitted'] = ['sessions']
    before = snapshot(source)
    preview = restore(source, document, monkeypatch)
    assert preview['warnings'] == ['The export left out the sessions because they were too large. The destination keeps its own.']
    same_except_seq(before, snapshot(source))


def test_a_malformed_session_or_rollup_is_skipped_and_named(source, monkeypatch):
    document = json.loads(json.dumps(config_transfer.export_config(source, '3.0.0')))
    section = document['listening']['profiles']['owner']
    section['sessions'][1] = {**section['sessions'][1], 'endReason': 'crashed'}
    section['rollups'][0] = {**section['rollups'][0], 'month': '2026-13'}
    preview = config_transfer.build_preview(source, document, 'everything')
    assert preview['skippedUnknownSettings'] == ['listening.profiles.owner.sessions[1]', 'listening.profiles.owner.rollups[0]']


def test_an_export_that_cannot_hold_even_the_rollups_is_413(source, monkeypatch):
    monkeypatch.setattr(config_transfer, 'MAX_CONFIG_REQUEST_BYTES', 100)
    with pytest.raises(ConfigTransferError) as raised:
        config_transfer.export_config(source, '3.0.0')
    assert raised.value.status == 413


def test_a_rollup_with_an_impossible_month_mask_or_figure_is_skipped_and_named(source):
    document = json.loads(json.dumps(config_transfer.export_config(source, '3.0.0')))
    section = document['listening']['profiles']['owner']
    base = section['rollups'][0]
    section['rollups'] = [{**base, 'month': '0000-05'}, {**base, 'month': '2026-02', 'daysMask': 1 << 30},
                          {**base, 'listenedMs': 2 ** 62}, {**base, 'sessions': 2 ** 62}, base]
    preview = config_transfer.build_preview(source, document, 'everything')
    assert preview['skippedUnknownSettings'] == [f'listening.profiles.owner.rollups[{i}]' for i in range(4)]


def test_rollups_past_the_row_cap_are_skipped_and_named(source, monkeypatch):
    monkeypatch.setattr(config_transfer, 'MAX_ROLLUP_ROWS', 1)
    document = json.loads(json.dumps(config_transfer.export_config(source, '3.0.0')))
    section = document['listening']['profiles']['owner']
    rows = section['rollups']
    section['rollups'] = [*rows, {**rows[0], 'showKey': 'another-show'}]
    monkeypatch.setattr(config_transfer, 'MAX_ROLLUP_ROWS', len(rows))
    preview = config_transfer.build_preview(source, document, 'everything')
    assert preview['skippedUnknownSettings'] == [f'listening.profiles.owner.rollups[{len(rows)}]']
