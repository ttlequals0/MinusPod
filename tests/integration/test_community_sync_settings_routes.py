"""AdSieve consent, identity and server settings routes."""
import hashlib
import logging
import re

import pytest
from werkzeug.security import generate_password_hash

import community_contract
import secrets_crypto
from api import get_database
from tests.integration.fingerprint_helpers import csrf
from tests.integration.openapi_conformance import assert_response_conforms

URL = '/api/v1/settings/community-sync'
REVEAL = '/api/v1/settings/community-sync/instance-id'
PASTED = 'AB' * 32
STATE_KEYS = (
    'community_consent', 'community_sync_cursor', 'community_sync_full_pending', 'community_sync_slot',
    'community_sync_last_run', 'community_sync_categories', 'community_server_url', 'community_sync_frequency',
    'community_ad_scopes_version', 'community_server_contract', 'community_server_contract_checked_at',
    'community_server_changed',
)


@pytest.fixture
def db(app_client, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-community')
    secrets_crypto.reset_cache()
    database = get_database()

    def reset():
        for key in STATE_KEYS:
            database.clear_setting(key)
        database.clear_secret('community_instance_id')
        database.discard_pending_outbox()
        database.delete_all_community_patterns()

    reset()
    yield database
    reset()
    secrets_crypto.reset_cache()


def _put(client, body):
    return client.put(URL, json=body, headers=csrf(client))


def test_no_consent_reads_as_null_and_prompt_flag_follows_d7_rule(app_client, db):
    body = app_client.get(URL).get_json()
    assert body['consent'] is None and body['enabled'] is False and body['consentPromptMoved'] is False
    assert body['nextSyncAt'] is None and body['instanceIdSet'] is False and body['publicSubmitterId'] is None
    assert 'cron' not in body and 'manifestVersion' not in body
    db.set_setting('community_sync_last_run', '2026-01-01T00:00:00Z')
    assert app_client.get(URL).get_json()['consentPromptMoved'] is True
    db.clear_setting('community_sync_last_run')
    pid = db.create_ad_pattern(scope='global', text_template='community text for acme dot com promo body',
                               source='community', community_id='a1b2c3d4-0000-4000-8000-000000000001')
    try:
        assert app_client.get(URL).get_json()['consentPromptMoved'] is True
    finally:
        db.get_connection().execute('DELETE FROM ad_patterns WHERE id = ?', (pid,))
        db.get_connection().commit()
    assert app_client.get(URL).get_json()['consentPromptMoved'] is False


def test_get_conforms_to_the_spec(app_client, db):
    assert_response_conforms('get', '/settings/community-sync', app_client.get(URL))
    _put(app_client, {'consent': 'receive'})
    assert_response_conforms('get', '/settings/community-sync', app_client.get(URL))


def test_contribute_generates_a_64_hex_id_once_and_keeps_it_across_receive_and_back(app_client, db):
    assert _put(app_client, {'consent': 'contribute'}).status_code == 200
    first = db.get_secret('community_instance_id')
    assert re.fullmatch(r'[0-9a-f]{64}', first)
    body = app_client.get(URL).get_json()
    assert body['instanceIdSet'] is True and body['consent'] == 'contribute' and body['enabled'] is True
    assert body['publicSubmitterId'] == hashlib.sha256(first.encode('ascii')).hexdigest()
    assert first not in str(body)
    _put(app_client, {'consent': 'receive'})
    assert db.get_secret('community_instance_id') == first
    _put(app_client, {'consent': 'contribute'})
    assert db.get_secret('community_instance_id') == first
    assert db.get_setting('community_instance_id') != first  # stored encrypted


def test_contribute_without_crypto_is_409_and_consent_unchanged(app_client, db, monkeypatch):
    monkeypatch.delenv('MINUSPOD_MASTER_PASSPHRASE', raising=False)
    secrets_crypto.reset_cache()
    resp = _put(app_client, {'consent': 'contribute', 'frequency': 'weekly'})
    assert resp.status_code == 409 and resp.get_json()['error'] == 'provider_crypto_unavailable'
    assert db.get_setting('community_consent') is None and db.get_setting('community_sync_frequency') in (None, 'daily')
    assert _put(app_client, {'consent': 'receive'}).status_code == 200


def test_leaving_contribute_discards_pending_outbox_and_keeps_the_id(app_client, db):
    _put(app_client, {'consent': 'contribute'})
    stored = db.get_secret('community_instance_id')
    db.enqueue_outbox('vote', '{"vote": "up"}', community_id='a1b2c3d4-0000-4000-8000-000000000001')
    assert db.count_pending_outbox() == 1
    _put(app_client, {'consent': 'receive'})
    assert db.count_pending_outbox() == 0 and db.get_secret('community_instance_id') == stored
    db.enqueue_outbox('vote', '{"vote": "up"}', community_id='a1b2c3d4-0000-4000-8000-000000000002')
    _put(app_client, {'consent': 'contribute'})
    assert db.count_pending_outbox() == 1


def test_neither_to_receive_requests_full_sync(app_client, db):
    db.set_setting('community_sync_cursor', '55', is_default=False)
    _put(app_client, {'consent': 'neither'})
    assert db.get_setting('community_sync_cursor') == '55' and db.get_setting('community_sync_full_pending') is None
    assert db.get_setting('community_sync_slot') is None
    _put(app_client, {'consent': 'receive'})
    assert db.get_setting('community_sync_cursor') == '0' and db.get_setting('community_sync_full_pending') == '1'
    slot = db.get_setting('community_sync_slot')
    assert 0 <= int(slot) <= 10079
    body = app_client.get(URL).get_json()
    assert body['nextSyncAt'] and body['cursor'] == 0
    db.set_setting('community_sync_cursor', '9', is_default=False)
    _put(app_client, {'consent': 'contribute'})
    assert db.get_setting('community_sync_cursor') == '9'
    _put(app_client, {'consent': 'neither'})
    _put(app_client, {'consent': 'receive'})
    assert db.get_setting('community_sync_slot') == slot and body['nextSyncAt'] is not None


def test_pasted_id_is_lowercased_and_bad_id_is_400(app_client, db):
    assert _put(app_client, {'instanceId': PASTED}).status_code == 200
    assert db.get_secret('community_instance_id') == PASTED.lower()
    _put(app_client, {'consent': 'contribute'})
    assert db.get_secret('community_instance_id') == PASTED.lower()
    for bad in ('short', 'g' * 64, None, 5, PASTED + 'a'):
        assert _put(app_client, {'instanceId': bad}).status_code == 400
    assert db.get_secret('community_instance_id') == PASTED.lower()


def test_reveal_returns_the_id_or_404(app_client, db):
    csrf(app_client)
    resp = app_client.get(REVEAL)
    assert resp.status_code == 404 and resp.get_json()['error'] == 'not_configured'
    _put(app_client, {'instanceId': PASTED})
    resp = app_client.get(REVEAL)
    assert_response_conforms('get', '/settings/community-sync/instance-id', resp)
    assert resp.get_json() == {'instanceId': PASTED.lower()}


def test_changing_categories_requests_full_sync(app_client, db):
    _put(app_client, {'categories': ['sponsor']})
    assert db.get_setting('community_sync_full_pending') == '1'
    db.clear_setting('community_sync_full_pending')
    _put(app_client, {'categories': ['sponsor']})
    assert db.get_setting('community_sync_full_pending') is None
    _put(app_client, {'categories': []})
    assert db.get_setting('community_sync_full_pending') == '1'
    db.clear_setting('community_sync_full_pending')
    _put(app_client, {'categories': ['sponsor', 'intro']})
    assert db.get_setting('community_sync_full_pending') == '1'


def test_server_url_change_resets_the_cursor_and_server_state(app_client, db):
    db.set_setting('community_sync_cursor', '77', is_default=False)
    db.set_setting('community_ad_scopes_version', '3', is_default=False)
    community_contract.store_contract(db, '0.19.0')
    community_contract.store_checked(db, '2026-12-03T10:00:00Z')
    same = app_client.get(URL).get_json()['serverUrl']
    _put(app_client, {'serverUrl': same})
    assert db.get_setting('community_sync_cursor') == '77'
    resp = _put(app_client, {'serverUrl': 'https://pattern.example.com'})
    assert resp.get_json()['serverUrl'] == 'https://pattern.example.com'
    assert db.get_setting('community_sync_cursor') == '0' and db.get_setting('community_sync_full_pending') == '1'
    assert db.get_setting('community_ad_scopes_version') is None and db.get_setting('community_server_contract') is None
    assert db.get_setting('community_server_contract_checked_at') is None


@pytest.mark.parametrize('body', [
    {'consent': 'maybe'}, {'consent': None}, {'serverUrl': 'ftp://example.com'}, {'serverUrl': 'https://example.com/?a=1'},
    {'frequency': 'hourly'}, {'categories': ['nope']}, {'communitySnapshotsKeep': 9},
    {'communityPatternsMatchingEnabled': 'yes'},
])
def test_invalid_fields_are_400_and_write_nothing(app_client, db, body):
    before = app_client.get(URL).get_json()
    assert _put(app_client, {'consent': 'receive', **body}).status_code == 400
    assert app_client.get(URL).get_json() == before
    assert db.get_setting('community_consent') is None


def test_enabled_and_cron_are_refused_with_codes(app_client, db):
    for body, code in (({'enabled': True}, 'use_consent'), ({'enabled': False}, 'use_consent'),
                       ({'cron': '0 3 * * 0'}, 'cron_retired')):
        resp = _put(app_client, {**body, 'communitySnapshotsKeep': 1})
        assert resp.status_code == 400 and resp.get_json()['code'] == code
    assert app_client.get(URL).get_json()['communitySnapshotsKeep'] == 3


def test_frequency_and_put_response_conform(app_client, db):
    resp = _put(app_client, {'consent': 'receive', 'frequency': 'weekly'})
    assert resp.status_code == 200 and resp.get_json()['frequency'] == 'weekly'
    assert_response_conforms('put', '/settings/community-sync', resp)


def test_instance_id_never_in_logs(app_client, db, caplog):
    caplog.set_level(logging.DEBUG)
    _put(app_client, {'instanceId': PASTED})
    _put(app_client, {'consent': 'contribute'})
    generated = db.get_secret('community_instance_id')
    app_client.get(URL)
    app_client.get(REVEAL)
    _put(app_client, {'consent': 'receive'})
    assert generated not in caplog.text and PASTED.lower() not in caplog.text and PASTED not in caplog.text


@pytest.fixture
def bearer(app_client, db):
    db.set_setting('app_password', generate_password_hash('token-test-password-1', method='scrypt'))
    login = app_client.application.test_client()
    assert login.post('/api/v1/auth/login', json={'password': 'token-test-password-1'}).status_code == 200
    csrf_token = login.get_cookie('minuspod_csrf').value
    created = login.post('/api/v1/auth/tokens', json={'name': 'sync-test'}, headers={'X-CSRF-Token': csrf_token})
    yield {'Authorization': f"Bearer {created.get_json()['token']}"}
    db.set_setting('app_password', '')
    db.get_connection().execute('DELETE FROM api_tokens')
    db.get_connection().commit()


@pytest.mark.parametrize('body', [
    {'serverUrl': 'https://other.example.com'}, {'instanceId': 'ab' * 32},
    {'serverUrl': 'https://other.example.com', 'frequency': 'weekly', 'consent': 'receive'},
])
def test_api_token_cannot_set_server_url_or_instance_id(app_client, db, bearer, body):
    before = {k: db.get_setting(k) for k in STATE_KEYS}
    resp = app_client.application.test_client().put(URL, json=body, headers=bearer)
    assert resp.status_code == 403 and resp.get_json()['code'] == 'session_only_field'
    assert {k: db.get_setting(k) for k in STATE_KEYS} == before  # nothing else in the body was written
    assert db.get_secret('community_instance_id') is None
    assert_response_conforms('put', '/settings/community-sync', resp, 403)


def test_api_token_can_still_set_other_fields(app_client, db, bearer):
    resp = app_client.application.test_client().put(URL, json={'frequency': 'weekly'}, headers=bearer)
    assert resp.status_code == 200 and resp.get_json()['frequency'] == 'weekly'


def test_session_caller_can_set_server_url_and_instance_id(app_client, db):
    assert _put(app_client, {'serverUrl': 'https://other.example.com', 'instanceId': PASTED}).status_code == 200
    assert db.get_setting('community_server_url') == 'https://other.example.com'


def test_changing_host_discards_queued_outbox_rows_but_a_path_change_keeps_them(app_client, db):
    db.enqueue_outbox('vote', '{"vote": "up"}', community_id='a1b2c3d4-0000-4000-8000-000000000001')
    assert _put(app_client, {'serverUrl': 'https://example.com/v2'}).status_code == 200
    assert db.count_pending_outbox() == 0
    db.enqueue_outbox('vote', '{"vote": "up"}', community_id='a1b2c3d4-0000-4000-8000-000000000001')
    assert _put(app_client, {'serverUrl': 'https://example.com/v3'}).status_code == 200
    assert db.count_pending_outbox() == 1
    assert _put(app_client, {'serverUrl': 'https://other.example.com/v3'}).status_code == 200
    assert db.count_pending_outbox() == 0


def test_host_change_marks_the_server_changed_but_a_path_change_does_not(app_client, db):
    assert _put(app_client, {'serverUrl': 'https://other.example.com/v1'}).status_code == 200
    assert db.get_setting('community_server_changed') == '1'
    db.clear_setting('community_server_changed')
    assert _put(app_client, {'serverUrl': 'https://other.example.com/v2'}).status_code == 200
    assert db.get_setting('community_server_changed') is None


def test_settings_reports_writes_paused_only_for_a_known_mismatch(app_client, db):
    db.set_setting('community_consent', 'contribute', is_default=False)
    assert app_client.get(URL).get_json()['writesPaused'] is None
    community_contract.store_contract(db, '0.19.0')
    assert app_client.get(URL).get_json()['writesPaused'] is None
    community_contract.store_contract(db, '0.17.2')
    resp = app_client.get(URL)
    assert resp.get_json()['writesPaused'] == {'reason': 'contract_mismatch', 'server': '0.17.2', 'pinned': '0.19.0'}
    assert_response_conforms('get', '/settings/community-sync', resp)


@pytest.mark.parametrize('consent', ['neither', 'receive'])
def test_settings_hides_the_pause_unless_contributing(app_client, db, consent):
    db.set_setting('community_consent', 'contribute', is_default=False)
    community_contract.store_contract(db, '0.17.2')
    assert app_client.get(URL).get_json()['writesPaused'] is not None
    db.set_setting('community_consent', consent, is_default=False)
    assert app_client.get(URL).get_json()['writesPaused'] is None


def test_host_change_drops_contribute_and_clears_the_id_unless_the_same_request_opts_in(app_client, db):
    assert _put(app_client, {'consent': 'contribute'}).status_code == 200
    old_id = db.get_secret('community_instance_id')
    assert old_id
    assert _put(app_client, {'serverUrl': 'https://other.example.com'}).get_json()['consent'] == 'receive'
    assert db.get_secret('community_instance_id') is None
    resp = _put(app_client, {'serverUrl': 'https://third.example.com', 'consent': 'contribute'})
    assert resp.get_json()['consent'] == 'contribute'
    assert db.get_secret('community_instance_id') not in (None, old_id)
