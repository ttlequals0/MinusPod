"""Stored reachability: the atomic write, the status classes and the fixed reasons."""
import json
from pathlib import Path

import pytest

import community_client
import community_consent
import community_contract
import community_reachability as reach
from database import Database

R = community_client.Result
FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures' / 'adsieve'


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
    (R('rate_limited', 429), (True, None)),
    (R('not_found', 404), (True, None)),
    (R('cursor_expired', 410), (True, None)),
    (R('rejected', 422), (True, None)),
    (R('refused', 400), (True, None)),
    (R('refused', 413), (True, None)),
    (R('refused', None, None, None, 'invalid server URL'), (None, None)),
    (R('unavailable', 503, None, None, 'server_error: <private text>'), (False, 'the server answered 503')),
    (R('error', 401), (True, None)),
    (R('error', 403), (True, None)),
    (R('error', 405), (True, None)),
    (R('error', 302), (True, None)),
    (R('error', 200, None, None, 'malformed response'), (True, None)),
    (R('error', None, None, None, 'request failed: ReadTimeout'), (False, 'timed out')),
    (R('error', None, None, None, 'request failed: ConnectionError'), (False, 'could not connect')),
])
def test_classify_every_client_result(result, expected):
    assert reach.classify(result) == expected


READY = json.loads((FIXTURES / 'get_health_ready' / '200_ready.response.json').read_text())['body']
NOT_READY = json.loads((FIXTURES / 'get_health_ready' / '503_not_ready.response.json').read_text())['body']


@pytest.mark.parametrize('result,expected', [
    (R('ok', 200, READY), (True, None)),
    (R('rate_limited', 429), (True, None)),
    (R('unavailable', 503, NOT_READY), (False, reach.DATABASE_DOWN)),
    (R('unavailable', 503, {'status': 'healthy'}), (False, 'the server answered 503')),
    (R('unavailable', 503), (False, 'the server answered 503')),
    (R('unavailable', 500, NOT_READY), (False, 'the server answered 500')),
    (R('ok', 200, {'status': 'healthy'}), (False, 'the server reports it is not healthy')),
    (R('ok', 200, NOT_READY), (False, 'the server reports it is not healthy')),
    (R('ok', 200, {'version': '1'}), (False, 'unexpected health response')),
    (R('error', 200, None, None, 'malformed response'), (False, 'unexpected health response')),
    (R('error', 401), (False, 'the server answered 401')),
    (R('error', 302), (False, 'the server answered 302')),
    (R('not_found', 404), (False, 'the server answered 404')),
    (R('error', None, None, None, 'request failed: ReadTimeout'), (False, 'timed out')),
    (R('error', None, None, None, 'request failed: ConnectionError'), (False, 'could not connect')),
    (R('refused', None, None, None, 'invalid server URL'), (False, 'the server address is not valid')),
])
def test_the_panel_probe_is_strict(result, expected):
    assert reach.judge_health(result, 'ready') == expected


def test_reasons_never_carry_server_text(db):
    reach.note_result(db, R('unavailable', 500, None, None, 'oops: https://secret.example.com/x'))
    assert db.get_setting(reach.DETAIL_KEY) == 'the server answered 500'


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


def test_a_contract_refresh_records_reachability_and_a_probe_stamps_the_contract(db):
    class Client:
        def get_health(self, base_url, timeout=None):
            return R('ok', 200, {'status': 'healthy', 'contract_version': '0.15.2'})

    community_contract.refresh(db, Client(), force=True)
    assert db.get_setting(reach.REACHABLE_KEY) == '1' and community_contract.stored_contract(db) == '0.15.2'
    server = community_consent.server_url(db)
    community_contract.record_health(db, R('unavailable', 503), server)
    assert db.get_setting(reach.REACHABLE_KEY) == '0' and community_contract.stored_contract(db) == '0.15.2'
