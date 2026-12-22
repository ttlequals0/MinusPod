"""Reviewer audio settings and API: GET fields, PUT validation, env seeding, the probe route."""
import json
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap
_test_data_dir = bootstrap('reviewer_audio_settings_test_')

import config
import reviewer_audio
from database import Database
from main_app import app
from scripts.demo.export_allowlist import DEMO_SETTINGS_ALLOW, DEMO_SETTINGS_EXCLUDE
from tests.integration.openapi_conformance import assert_response_conforms

BASE = '/api/v1/settings'
PUT = f'{BASE}/ad-detection'
TEST = f'{BASE}/reviewer-audio/test'
KEYS = ('reviewer_audio_enabled', 'reviewer_audio_padding_seconds', reviewer_audio.PROBE_SETTING)


@pytest.fixture
def client(preserve_setting):
    for key in KEYS:
        preserve_setting(key)
    app.config['TESTING'] = True
    db = Database()
    db.set_setting('app_password', '')
    db.reset_setting('reviewer_audio_enabled')
    db.reset_setting('reviewer_audio_padding_seconds')
    db.clear_setting(reviewer_audio.PROBE_SETTING)
    with app.test_client() as c:
        yield c


def _put(client, payload):
    return client.put(PUT, data=json.dumps(payload), content_type='application/json')


def test_defaults_are_off_and_30_seconds(client):
    body = client.get(BASE).get_json()
    assert body['reviewerAudioEnabled']['value'] is False
    assert body['reviewerAudioEnabled']['isDefault'] is True
    assert body['reviewerAudioPaddingSeconds']['value'] == 30
    assert (body['reviewerAudioPaddingSeconds']['min'], body['reviewerAudioPaddingSeconds']['max']) == (5, 60)
    assert body['defaults']['reviewerAudioEnabled'] is False
    assert body['defaults']['reviewerAudioPaddingSeconds'] == 30


def test_env_seeds_the_defaults(monkeypatch):
    monkeypatch.setenv('REVIEWER_AUDIO_ENABLED', 'true')
    monkeypatch.setenv('REVIEWER_AUDIO_PADDING_SECONDS', '45')
    assert config.resolve_env_backed_default('reviewer_audio_enabled') == 'true'
    assert config.resolve_env_backed_default('reviewer_audio_padding_seconds') == '45'
    monkeypatch.setenv('REVIEWER_AUDIO_PADDING_SECONDS', '999')
    assert config.resolve_env_backed_default('reviewer_audio_padding_seconds') == '30'


def test_put_saves_and_get_reports_both(client):
    assert _put(client, {'reviewerAudioEnabled': True, 'reviewerAudioPaddingSeconds': 45}).status_code == 200
    body = client.get(BASE).get_json()
    assert body['reviewerAudioEnabled'] == {'value': True, 'isDefault': False}
    assert body['reviewerAudioPaddingSeconds']['value'] == 45
    assert config.reviewer_audio_enabled() is True
    assert config.reviewer_audio_padding_seconds() == 45
    assert_response_conforms('get', '/settings', client.get(BASE))


@pytest.mark.parametrize('padding', [5, 60])
def test_padding_bounds_are_accepted(client, padding):
    assert _put(client, {'reviewerAudioPaddingSeconds': padding}).status_code == 200


@pytest.mark.parametrize('payload', [
    {'reviewerAudioPaddingSeconds': 4}, {'reviewerAudioPaddingSeconds': 61},
    {'reviewerAudioPaddingSeconds': 'wide'}, {'reviewerAudioPaddingSeconds': 12.5},
    {'reviewerAudioPaddingSeconds': True}, {'reviewerAudioEnabled': 'yes'},
    {'reviewerAudioEnabled': 1},
])
def test_invalid_values_are_a_400_and_change_nothing(client, payload):
    assert _put(client, payload).status_code == 400
    body = client.get(BASE).get_json()
    assert body['reviewerAudioEnabled']['value'] is False
    assert body['reviewerAudioPaddingSeconds']['value'] == 30


def test_get_carries_the_read_only_probe_object(client):
    with patch('reviewer_audio.current_review_route') as route:
        route.return_value = _route()
        body = client.get(BASE).get_json()
    assert body['reviewerAudioProbe'] == {
        'state': 'untested', 'checkedAt': None, 'provider': 'openrouter', 'model': 'audio-model',
        'message': None}


def _route():
    from llm_route import Route
    return Route(phase='review', provider_key='openrouter', model_id='audio-model', base_url=None,
                 slot='primary', credential_slot='primary', account_id=None)


def test_the_test_route_runs_the_probe_and_returns_the_object(client):
    probed = {'state': 'heard', 'checkedAt': '2026-12-21T10:00:00+00:00', 'provider': 'openrouter',
              'model': 'audio-model', 'message': None}
    with patch('reviewer_audio.run_probe', return_value=probed) as run:
        resp = client.post(TEST)
    assert resp.status_code == 200 and resp.get_json() == probed
    run.assert_called_once()
    assert_response_conforms('post', '/settings/reviewer-audio/test', resp)


@pytest.mark.parametrize('state', ['rejected', 'deaf', 'error'])
def test_every_probe_state_is_a_200(client, state):
    probed = reviewer_audio.probe_view(state, 'openrouter', 'audio-model', '2026-12-21T10:00:00+00:00', 'why')
    with patch('reviewer_audio.run_probe', return_value=probed):
        resp = client.post(TEST)
    assert resp.status_code == 200 and resp.get_json()['state'] == state
    assert_response_conforms('post', '/settings/reviewer-audio/test', resp)


def test_a_route_that_cannot_be_resolved_returns_an_error_state_not_a_500(client):
    with patch('reviewer_audio.current_review_route', side_effect=RuntimeError('no route for sk-secret')):
        resp = client.post(TEST)
    body = resp.get_json()
    assert resp.status_code == 200 and body['state'] == 'error'
    assert body['provider'] is None and body['checkedAt']


def test_a_stored_probe_shows_in_get_and_a_key_change_makes_it_untested(client):
    db = Database()
    with patch('reviewer_audio.current_review_route', return_value=_route()):
        reviewer_audio.mark_rejected(db, _route(), 'refused')
        assert client.get(BASE).get_json()['reviewerAudioProbe']['state'] == 'rejected'
    other = _route()
    other = type(other)(**{**other.__dict__, 'model_id': 'another-model'})
    with patch('reviewer_audio.current_review_route', return_value=other):
        assert client.get(BASE).get_json()['reviewerAudioProbe']['state'] == 'untested'


def test_the_probe_row_is_not_portable():
    import config_transfer
    assert reviewer_audio.PROBE_SETTING not in config_transfer.PORTABLE_SETTINGS
    assert {'reviewer_audio_enabled', 'reviewer_audio_padding_seconds'} <= config_transfer.PORTABLE_SETTINGS


def test_the_demo_snapshot_never_exports_the_audio_switch_or_the_probe():
    assert 'reviewer_audio_enabled' in DEMO_SETTINGS_EXCLUDE
    assert 'reviewer_audio_padding_seconds' in DEMO_SETTINGS_EXCLUDE
    assert not ({'reviewer_audio_enabled', 'reviewer_audio_padding_seconds',
                 reviewer_audio.PROBE_SETTING} & DEMO_SETTINGS_ALLOW)
