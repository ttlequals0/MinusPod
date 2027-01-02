"""Media address settings routes: save, validate, environment override, session-only writes, the test and export rules."""
from unittest.mock import patch

import pytest
import requests
from werkzeug.security import generate_password_hash

import media_address
from api import get_database, limiter
from tests.integration.fingerprint_helpers import csrf
from tests.integration.openapi_conformance import assert_response_conforms
from utils.episode_paths import episode_relative_path
from utils.safe_http import URLTrust
from utils.url import SSRFError

URL = '/api/v1/settings/media-address'
SLUG = 'media-settings-feed'
EP = 'a1b2c3d4e5f6'
KEY = 'c' * 64
A = 'https://media.example.com'
B = 'https://cdn.example.org'


@pytest.fixture
def db(app_client, monkeypatch):
    monkeypatch.delenv('MEDIA_BASE_URL', raising=False)
    database = get_database()
    limiter.enabled = False
    saved = {k: database.get_setting(k) for k in ('media_base_url', 'media_send_feed_keys', 'base_url',
                                                  'feed_auth_enabled', 'feed_auth_key')}
    yield database
    for key, value in saved.items():
        database.set_setting(key, value or '', is_default=value is None)
    if database.get_podcast_row(SLUG):
        database.delete_podcast(SLUG)
    limiter.enabled = True


def _put(client, body):
    return client.put(URL, json=body, headers=csrf(client))


def test_get_defaults_and_conformance(app_client, db):
    resp = app_client.get(URL)
    assert_response_conforms('get', '/settings/media-address', resp)
    assert resp.get_json() == {'mediaAddress': {'value': None, 'source': 'none'}, 'sendFeedKeys': False}


def test_put_round_trip_saves_normalizes_and_clears(app_client, db):
    resp = _put(app_client, {'mediaAddress': 'https://media.example.com/', 'sendFeedKeys': True})
    assert_response_conforms('put', '/settings/media-address', resp)
    assert resp.get_json() == {'mediaAddress': {'value': 'https://media.example.com', 'source': 'saved'},
                               'sendFeedKeys': True}
    assert db.get_setting('media_base_url') == 'https://media.example.com'
    assert app_client.get(URL).get_json()['mediaAddress']['value'] == 'https://media.example.com'
    only_switch = _put(app_client, {'sendFeedKeys': False})
    assert only_switch.get_json() == {'mediaAddress': {'value': 'https://media.example.com', 'source': 'saved'},
                                      'sendFeedKeys': False}
    for cleared in (None, '', '  '):
        _put(app_client, {'mediaAddress': 'https://media.example.com'})
        resp = _put(app_client, {'mediaAddress': cleared})
        assert resp.get_json()['mediaAddress'] == {'value': None, 'source': 'none'}
        assert db.get_setting('media_base_url') == ''


@pytest.mark.parametrize('body', [
    {}, [], {'other': 1}, {'mediaAddress': 5}, {'mediaAddress': 'ftp://x.example.com'},
    {'mediaAddress': 'http://media.example.com'}, {'mediaAddress': 'https://u:p@media.example.com'},
    {'mediaAddress': 'https://media.example.com?x=1'}, {'mediaAddress': 'https://media.example.com/../a'},
    {'mediaAddress': 'https://media.example.com/a/%2e%2e/b'}, {'sendFeedKeys': 'yes'}, {'sendFeedKeys': 1}])
def test_put_rejects_bad_input_and_saves_nothing(app_client, db, body):
    before = (db.get_setting('media_base_url'), db.get_setting('media_send_feed_keys'))
    resp = _put(app_client, body)
    assert resp.status_code == 400
    assert_response_conforms('put', '/settings/media-address', resp, 400)
    assert (db.get_setting('media_base_url'), db.get_setting('media_send_feed_keys')) == before


def test_a_bad_switch_does_not_save_the_address_sent_with_it(app_client, db):
    db.set_setting('media_base_url', '', is_default=False)
    assert _put(app_client, {'mediaAddress': 'https://media.example.com', 'sendFeedKeys': 'no'}).status_code == 400
    assert db.get_setting('media_base_url') == ''


def test_the_environment_variable_wins_and_the_address_cannot_be_saved(app_client, db, monkeypatch):
    db.set_setting('media_base_url', 'https://saved.example.com', is_default=False)
    monkeypatch.setenv('MEDIA_BASE_URL', 'https://env.example.com/')
    assert app_client.get(URL).get_json()['mediaAddress'] == {'value': 'https://env.example.com', 'source': 'env'}
    resp = _put(app_client, {'mediaAddress': 'https://other.example.com'})
    assert resp.status_code == 409
    assert_response_conforms('put', '/settings/media-address', resp, 409)
    assert db.get_setting('media_base_url') == 'https://saved.example.com'
    assert _put(app_client, {'sendFeedKeys': True}).status_code == 200  # the switch is not set by the variable


def test_writes_are_session_only(app_client, db):
    db.set_setting('app_password', generate_password_hash('correct-password-123456'))
    try:
        token = db.create_api_token('media-address')['token']
        headers = {'Authorization': f'Bearer {token}'}
        with app_client.application.test_client() as bare:
            assert bare.put(URL, json={'sendFeedKeys': True}, headers=headers).status_code == 403
        assert db.get_setting('media_send_feed_keys') != 'true'
    finally:
        db.get_connection().execute("DELETE FROM settings WHERE key = 'app_password'")
        db.get_connection().commit()


def test_the_change_is_logged_without_any_key(app_client, db, caplog):
    import logging
    with caplog.at_level(logging.INFO, logger='podcast.api'):
        _put(app_client, {'mediaAddress': 'https://media.example.com', 'sendFeedKeys': True})
    assert 'Media address changed' in caplog.text and 'https://media.example.com' in caplog.text
    assert KEY not in caplog.text


def test_the_settings_are_not_exported_and_the_feed_override_is():
    import config_transfer
    assert {'media_base_url', 'media_send_feed_keys'} <= config_transfer.EXCLUDED_SETTINGS
    assert not {'media_base_url', 'media_send_feed_keys'} & config_transfer.PORTABLE_SETTINGS
    assert 'media_address_override' in config_transfer.FEED_COLUMNS
    assert 'media_address_override' in config_transfer.FEED_BOOL_COLUMNS


def test_the_per_feed_override_round_trips_through_the_feed_api(app_client, db):
    _feed_with_vtt(db)
    path = f'/api/v1/feeds/{SLUG}'
    assert app_client.get(path).get_json()['mediaAddressOverride'] is None
    for value in (False, True, None):
        resp = app_client.patch(path, json={'mediaAddressOverride': value}, headers=csrf(app_client))
        assert resp.status_code == 200, resp.get_data(as_text=True)
        got = app_client.get(path)
        assert_response_conforms('get', '/feeds/{slug}', got)
        assert got.get_json()['mediaAddressOverride'] is value
    assert app_client.patch(path, json={'mediaAddressOverride': 'yes'}, headers=csrf(app_client)).status_code == 400


# ---- the test action ----

def _feed_with_vtt(db):
    from main_app import storage
    db.create_podcast(SLUG, f'local://{SLUG}', title='Show', feed_type='local')
    db.upsert_episode(SLUG, EP, original_url=f'local://{EP}', status='discovered', title='Episode')
    db.upsert_episode(SLUG, EP, status='processed', processed_version=1, processed_file=episode_relative_path(EP, 1),
                      published_at='2026-01-01T00:00:00Z')
    storage.save_transcript_vtt(SLUG, EP, 'WEBVTT\n\n00:00.000 --> 00:01.000\nhello\n')


class _Head:
    def __init__(self, status=200, type_='text/vtt; charset=utf-8', length='40'):
        self.status_code = status
        self.headers = {'Content-Type': type_, 'Content-Length': length}


def _post_test(client):
    return client.post(URL + '/test', headers=csrf(client))


def test_test_without_an_address_or_a_file(app_client, db):
    resp = _post_test(app_client)
    assert_response_conforms('post', '/settings/media-address/test', resp)
    assert resp.get_json() == {'result': 'not_set'}
    db.set_setting('media_base_url', 'https://media.example.com', is_default=False)
    if db.get_podcast_row(SLUG):
        db.delete_podcast(SLUG)
    with patch('api.settings.media_address_routes._test_path', return_value=None):
        assert _post_test(app_client).get_json() == {'result': 'no_file'}


def test_test_compares_status_type_and_length_and_sends_no_key_by_default(app_client, db):
    _feed_with_vtt(db)
    db.set_setting('base_url', 'https://pods.example.com', is_default=False)
    db.set_setting('media_base_url', 'https://media.example.com', is_default=False)
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', KEY, is_default=False)
    seen = []

    def head(url, trust, **kwargs):
        seen.append((url, trust))
        return _Head()

    with patch('api.settings.media_address_routes.safe_head', head):
        resp = _post_test(app_client)
    assert_response_conforms('post', '/settings/media-address/test', resp)
    assert resp.get_json()['result'] == 'ok' and resp.get_json()['differs'] == []
    assert [u for u, _ in seen] == [f'https://media.example.com/episodes/{SLUG}/{EP}.vtt',
                                    f'https://pods.example.com/episodes/{SLUG}/{EP}.vtt']
    assert all(trust is URLTrust.OPERATOR_CONFIGURED for _, trust in seen)
    media_address.record_keys_consent(db, True, 'https://media.example.com')
    seen.clear()
    with patch('api.settings.media_address_routes.safe_head', head):
        _post_test(app_client)
    assert all(u.endswith(f'?key={KEY}') for u, _ in seen)


def test_an_address_equal_to_the_feed_address_is_accepted_and_its_test_passes(app_client, db):
    _feed_with_vtt(db)
    db.set_setting('base_url', 'https://pods.example.com', is_default=False)
    assert _put(app_client, {'mediaAddress': 'https://pods.example.com'}).status_code == 200
    with patch('api.settings.media_address_routes.safe_head', lambda *a, **k: _Head()):
        assert _post_test(app_client).get_json()['result'] == 'ok'


def test_test_reports_a_mismatch_and_which_values_differ(app_client, db):
    _feed_with_vtt(db)
    db.set_setting('media_base_url', 'https://media.example.com', is_default=False)
    answers = iter([_Head(404, 'text/html', '10'), _Head()])
    with patch('api.settings.media_address_routes.safe_head', lambda *a, **k: next(answers)):
        resp = _post_test(app_client)
    assert_response_conforms('post', '/settings/media-address/test', resp)
    body = resp.get_json()
    assert body['result'] == 'mismatch' and body['differs'] == ['status', 'type', 'length']
    assert body['media'] == {'status': 404, 'type': 'text/html', 'length': '10'}
    assert set(body) == {'result', 'differs', 'media', 'server'}


@pytest.mark.parametrize('first,expect', [(requests.ConnectionError('boom https://x?key=' + KEY), 'media'),
                                          (SSRFError('blocked'), 'media')])
def test_test_reports_an_unreachable_host_without_the_error_text(app_client, db, first, expect):
    _feed_with_vtt(db)
    db.set_setting('media_base_url', 'https://media.example.com', is_default=False)

    def head(*args, **kwargs):
        raise first

    with patch('api.settings.media_address_routes.safe_head', head):
        resp = _post_test(app_client)
    assert resp.get_json() == {'result': 'unreachable', 'unreachable': expect}
    assert KEY not in resp.get_data(as_text=True)


def test_test_reports_an_unreachable_server_address(app_client, db):
    _feed_with_vtt(db)
    db.set_setting('media_base_url', 'https://media.example.com', is_default=False)
    answers = iter([_Head(), requests.ConnectionError('down')])

    def head(*args, **kwargs):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    with patch('api.settings.media_address_routes.safe_head', head):
        assert _post_test(app_client).get_json() == {'result': 'unreachable', 'unreachable': 'server'}


def test_test_never_fetches_a_metadata_address(app_client, db):
    _feed_with_vtt(db)
    db.set_setting('media_base_url', 'http://169.254.169.254', is_default=False)
    with patch('utils.safe_http._RevalidatingSession.head', side_effect=AssertionError('sent a request')):
        assert _post_test(app_client).get_json() == {'result': 'unreachable', 'unreachable': 'media'}


# ---- consent to send feed keys is bound to the origin it was given for ----

def _state(client):
    return client.get(URL).get_json()


def _consented(client):
    assert _put(client, {'mediaAddress': A, 'sendFeedKeys': True}).get_json()['sendFeedKeys'] is True


def test_changing_the_origin_without_an_explicit_switch_turns_keys_off(app_client, db):
    _consented(app_client)
    resp = _put(app_client, {'mediaAddress': B})
    assert resp.get_json() == {'mediaAddress': {'value': B, 'source': 'saved'}, 'sendFeedKeys': False}
    assert db.get_setting('media_send_feed_keys') == 'false'
    assert _state(app_client)['sendFeedKeys'] is False


def test_an_explicit_true_with_the_new_origin_keeps_keys_on(app_client, db):
    _consented(app_client)
    assert _put(app_client, {'mediaAddress': B, 'sendFeedKeys': True}).get_json()['sendFeedKeys'] is True
    assert _state(app_client)['sendFeedKeys'] is True
    # The consent now belongs to the new host: moving back without a decision turns keys off.
    assert _put(app_client, {'mediaAddress': A}).get_json()['sendFeedKeys'] is False


@pytest.mark.parametrize('same', [A + '/cdn', A + '/', 'HTTPS://MEDIA.EXAMPLE.COM', 'https://media.example.com:443'])
def test_a_path_or_spelling_change_keeps_the_origin_and_the_consent(app_client, db, same):
    _consented(app_client)
    resp = _put(app_client, {'mediaAddress': same})
    assert resp.status_code == 200 and resp.get_json()['sendFeedKeys'] is True


@pytest.mark.parametrize('other', ['http://media.local', 'https://media.example.com:8443', 'https://media2.example.com'])
def test_scheme_host_or_port_is_a_new_origin(app_client, db, other):
    _consented(app_client)
    assert _put(app_client, {'mediaAddress': other}).get_json()['sendFeedKeys'] is False


def test_clearing_the_address_turns_keys_off(app_client, db):
    _consented(app_client)
    resp = _put(app_client, {'mediaAddress': None})
    assert resp.get_json() == {'mediaAddress': {'value': None, 'source': 'none'}, 'sendFeedKeys': False}
    assert _put(app_client, {'mediaAddress': A}).get_json()['sendFeedKeys'] is False  # the old consent is gone


def test_keys_cannot_be_turned_on_without_an_address(app_client, db):
    assert _put(app_client, {'sendFeedKeys': True}).status_code == 400
    assert db.get_setting('media_send_feed_keys') != 'true'


def test_an_explicit_false_with_a_new_address_is_kept_off(app_client, db):
    _consented(app_client)
    assert _put(app_client, {'mediaAddress': B, 'sendFeedKeys': False}).get_json()['sendFeedKeys'] is False


def test_a_consent_does_not_follow_an_environment_address_that_changes(app_client, db, monkeypatch):
    _consented(app_client)
    monkeypatch.setenv('MEDIA_BASE_URL', B)
    assert _state(app_client)['sendFeedKeys'] is False
    assert media_address.load_media_links(db).send_keys is False
    assert db.get_setting('media_send_feed_keys') == 'true'  # a read does not reset it
    media_address.reset_stale_keys_consent(db)  # the next start
    assert db.get_setting('media_send_feed_keys') == 'false'
    monkeypatch.delenv('MEDIA_BASE_URL')
    assert _state(app_client)['sendFeedKeys'] is False  # returning to the old host does not bring it back
    monkeypatch.setenv('MEDIA_BASE_URL', A)
    assert _state(app_client)['sendFeedKeys'] is False


def test_reads_with_a_mismatched_origin_write_nothing(app_client, db, monkeypatch):
    _consented(app_client)
    monkeypatch.setenv('MEDIA_BASE_URL', B)
    conn = db.get_connection()
    before = (conn.total_changes, db.get_setting('media_send_feed_keys'), db.get_setting('media_keys_origin'))
    assert _state(app_client)['sendFeedKeys'] is False
    assert media_address.load_media_links(db).send_keys is False
    assert (conn.total_changes, db.get_setting('media_send_feed_keys'), db.get_setting('media_keys_origin')) == before


def test_a_put_records_the_reset_of_a_mismatched_consent(app_client, db, monkeypatch):
    _consented(app_client)
    monkeypatch.setenv('MEDIA_BASE_URL', B)
    assert _put(app_client, {'sendFeedKeys': False}).get_json()['sendFeedKeys'] is False
    assert db.get_setting('media_send_feed_keys') == 'false'


def test_an_environment_address_with_a_matching_consent_keeps_keys_on(app_client, db, monkeypatch):
    _consented(app_client)
    monkeypatch.setenv('MEDIA_BASE_URL', A + '/')
    assert _state(app_client)['sendFeedKeys'] is True
    assert _put(app_client, {'sendFeedKeys': False}).get_json()['sendFeedKeys'] is False


def test_an_import_cannot_set_the_address_the_switch_or_the_consent():
    import config_transfer
    for key in ('media_base_url', 'media_send_feed_keys', 'media_keys_origin'):
        assert key in config_transfer.EXCLUDED_SETTINGS
        doc = {'format': config_transfer.FORMAT, 'formatVersion': config_transfer.FORMAT_VERSION, 'settings': {key: 'true'}}
        with pytest.raises(config_transfer.ConfigTransferError, match='non-transferable'):
            config_transfer._validate_document(doc)
