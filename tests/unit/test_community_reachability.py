"""Stored reachability: the atomic write, the status classes and the fixed reasons."""
import pytest

import community_client
import community_consent
import community_contract
import community_reachability as reach
from database import Database
from tests.unit.adsieve_fixtures import NOT_READY, READY

R = community_client.Result


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


@pytest.mark.parametrize('result,expected', [
    (R('ok', 200, {}), (True, None)),
    (R('duplicate', 200, {}), (True, None)),
    (R('created', 201, {}), (True, None)),
    (R('error', 200, None, None, 'malformed response'), (True, None)),
    (R('rate_limited', 429), (None, None)),
    (R('not_found', 404), (None, None)),
    (R('cursor_expired', 410), (None, None)),
    (R('rejected', 422), (None, None)),
    (R('refused', 400), (None, None)),
    (R('refused', 413), (None, None)),
    (R('error', 401), (None, None)),
    (R('error', 403), (None, None)),
    (R('error', 405), (None, None)),
    (R('error', 302), (None, None)),
    (R('refused', None, None, None, 'invalid server URL'), (None, None)),
    (R('unavailable', 503, None, None, 'server_error: <private text>'), (False, 'the server answered 503')),
    (R('unavailable', 500), (False, 'the server answered 500')),
    (R('error', None, None, None, 'request failed: ReadTimeout'), (False, 'timed out')),
    (R('error', None, None, None, 'request failed: ConnectionError'), (False, 'could not connect')),
])
def test_classify_every_client_result(result, expected):
    assert reach.classify(result) == expected


@pytest.mark.parametrize('result,expected', [
    (R('ok', 200, READY), (True, None)),
    (R('rate_limited', 429), (None, None)),
    (R('unavailable', 503, NOT_READY), (False, reach.DATABASE_DOWN)),
    (R('unavailable', 503, {'status': 'healthy'}), (False, 'the server answered 503')),
    (R('unavailable', 503), (False, 'the server answered 503')),
    (R('unavailable', 500, NOT_READY), (False, 'the server answered 500')),
    (R('ok', 200, {'status': 'healthy'}), (False, 'the server reports it is not healthy')),
    (R('ok', 200, NOT_READY), (False, 'the server reports it is not healthy')),
    (R('ok', 200, {'version': '1'}), (False, 'unexpected health response')),
    (R('error', 200, None, None, 'malformed response'), (False, 'unexpected health response')),
    (R('error', 401), (None, None)),
    (R('error', 302), (None, None)),
    (R('not_found', 404), (None, None)),
    (R('error', None, None, None, 'request failed: ReadTimeout'), (False, 'timed out')),
    (R('error', None, None, None, 'request failed: ConnectionError'), (False, 'could not connect')),
    (R('refused', None, None, None, 'invalid server URL'), (False, 'the server address is not valid')),
])
def test_the_panel_probe_is_strict(result, expected):
    assert reach.judge_ready(result) == expected


@pytest.mark.parametrize('result,expected', [
    (R('ok', 200, READY), True),
    (R('unavailable', 503, NOT_READY), False),
    (R('rate_limited', 429), None),
    (R('error', 401), None),
])
def test_note_ready_records_only_a_verdict(db, result, expected):
    reach.note_reachable(db, True, '2026-12-03T10:00:00Z')
    assert reach.note_ready(db, result, community_consent.server_url(db)) is expected
    stamped = db.get_setting(reach.CHECKED_AT_KEY) != '2026-12-03T10:00:00Z'
    assert stamped is (expected is not None)
    assert db.get_setting(reach.REACHABLE_KEY) == {True: '1', False: '0', None: '1'}[expected]


@pytest.mark.parametrize('result,recorded', [
    (R('ok', 200, {'status': 'healthy'}), False),
    (R('error', 401), False),
    (R('refused', None, None, None, 'invalid server URL'), False),
    (R('unavailable', 503), True),
    (R('error', None, None, None, 'request failed: ReadTimeout'), True),
])
def test_a_liveness_check_can_only_record_a_failure(db, result, recorded):
    reach.note_reachable(db, True, '2026-12-03T10:00:00Z')
    reach.note_liveness_failure(db, result, community_consent.server_url(db))
    assert db.get_setting(reach.REACHABLE_KEY) == ('0' if recorded else '1')
    assert (db.get_setting(reach.CHECKED_AT_KEY) != '2026-12-03T10:00:00Z') is recorded


def test_reasons_never_carry_server_text(db):
    reach.note_result(db, R('unavailable', 500, None, None, 'oops: https://secret.example.com/x'))
    assert db.get_setting(reach.DETAIL_KEY) == 'the server answered 500'


def test_a_rejected_answer_changes_nothing(db):
    reach.note_reachable(db, False, '2026-12-03T10:00:00Z', reach.DATABASE_DOWN)
    reach.note_result(db, R('rejected', 422))
    assert (db.get_setting(reach.REACHABLE_KEY), db.get_setting(reach.CHECKED_AT_KEY),
            db.get_setting(reach.DETAIL_KEY)) == ('0', '2026-12-03T10:00:00Z', reach.DATABASE_DOWN)


def test_the_three_values_commit_together(db, monkeypatch):
    reach.note_reachable(db, False, '2026-12-03T10:00:00Z', 'timed out')
    seen = []
    real = db.clear_setting

    def spy(key):
        seen.append(db.in_settings_transaction())
        return real(key)

    monkeypatch.setattr(db, 'clear_setting', spy)
    reach.note_reachable(db, True, '2026-12-03T11:00:00Z')
    assert seen == [True]
    assert (db.get_setting(reach.REACHABLE_KEY), db.get_setting(reach.CHECKED_AT_KEY),
            db.get_setting(reach.DETAIL_KEY)) == ('1', '2026-12-03T11:00:00Z', None)


def test_a_write_rolls_back_as_a_whole(db, monkeypatch):
    reach.note_reachable(db, True, '2026-12-03T10:00:00Z')

    def boom(*args, **kwargs):
        raise RuntimeError('disk')

    monkeypatch.setattr(db, 'set_setting', lambda key, value, is_default=False: (
        db._upsert_setting(db.get_connection(), key, value, is_default) if key == reach.REACHABLE_KEY else boom()))
    with pytest.raises(RuntimeError):
        reach.note_reachable(db, False, '2026-12-03T11:00:00Z', 'timed out')
    assert db.get_setting(reach.REACHABLE_KEY) == '1' and db.get_setting(reach.CHECKED_AT_KEY) == '2026-12-03T10:00:00Z'


def test_no_delete_when_there_is_no_stored_reason(db, monkeypatch):
    calls = []
    monkeypatch.setattr(db, 'clear_setting', lambda key: calls.append(key))
    reach.note_reachable(db, True)
    assert calls == []


def test_a_result_for_an_old_server_is_dropped(db):
    reach.note_reachable(db, False, detail='timed out', server='https://old.example.com')
    assert db.get_setting(reach.REACHABLE_KEY) is None


def test_changing_the_server_url_clears_the_reason(db):
    reach.note_reachable(db, False, detail='timed out')
    community_consent.save_server_url(db, 'https://other.example.com')
    assert all(db.get_setting(key) is None for key in (reach.REACHABLE_KEY, reach.CHECKED_AT_KEY, reach.DETAIL_KEY))


def test_a_contract_refresh_stamps_the_contract_without_recording_reachable(db):
    class Client:
        def get_health(self, base_url, timeout=None):
            return R('ok', 200, {'status': 'healthy', 'contract_version': '0.15.2'})

    community_contract.refresh(db, Client(), force=True)
    assert db.get_setting(reach.REACHABLE_KEY) is None and community_contract.stored_contract(db) == '0.15.2'
    server = community_consent.server_url(db)
    community_contract.record_health(db, R('unavailable', 503), server)
    assert db.get_setting(reach.REACHABLE_KEY) == '0' and community_contract.stored_contract(db) == '0.15.2'
