"""POST /settings/models/refresh: per-slot catalog refresh.

The endpoint takes an optional {"slot": ...} body so the reviewer's Refresh models button reaches its own slot;
no body behaves as before slots existed.
"""
import json
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('settings_models_refresh_test_')

import database
import llm_client
from config import DEFAULT_OPENAI_BASE_URL
from llm_client import LLMModel
from main_app import app

PRIMARY_MODELS = [{'id': 'primary-model', 'name': 'Primary Model', 'created': None}]


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def db():
    handle = database.Database()
    previous = handle.get_setting('secondary_provider')
    yield handle
    if previous:
        handle.set_setting('secondary_provider', previous, is_default=False)
    else:
        handle.clear_setting('secondary_provider')


def _post(client, body=None):
    kwargs = {'content_type': 'application/json'}
    if body is not None:
        kwargs['data'] = json.dumps(body)
    return client.post('/api/v1/settings/models/refresh', **kwargs)


def _primary_detector():
    detector = MagicMock()
    detector.get_available_models.return_value = [dict(m) for m in PRIMARY_MODELS]
    return MagicMock(return_value=detector)


def _secondary_client(calls):
    def fake_get_client_for_provider(provider, base_url=None, credential_slot='primary',
                                     force_new=False):
        calls.append((provider, base_url, credential_slot, force_new))
        fake = MagicMock()
        fake.list_models.return_value = [
            LLMModel(id='secondary-model', name='Secondary Model', created=None)]
        return fake
    return fake_get_client_for_provider


class TestRefreshModelsSlot:
    @pytest.mark.parametrize('body', [None, {'slot': 'primary'}])
    def test_primary_is_the_default_slot(self, client, db, body):
        with patch('api.settings.providers.get_llm_client') as get_primary, \
                patch('api.settings.providers.get_effective_provider', return_value='anthropic'), \
                patch('api.settings.providers.AdDetector', _primary_detector()):
            response = _post(client, body)
        assert response.status_code == 200, response.data
        payload = response.get_json()
        assert [m['id'] for m in payload['models']] == ['primary-model']
        assert payload['count'] == 1
        get_primary.assert_called_once_with(force_new=True)

    def test_secondary_slot_rebuilds_that_slots_client(self, client, db):
        db.set_setting('secondary_provider', 'ollama', is_default=False)
        calls = []
        with patch('api.settings.providers.get_client_for_provider', _secondary_client(calls)), \
                patch('api.settings.providers.get_llm_client') as get_primary:
            response = _post(client, {'slot': 'secondary'})
        assert response.status_code == 200, response.data
        body = response.get_json()
        assert [m['id'] for m in body['models']] == ['secondary-model']
        assert body['count'] == 1
        assert calls == [('ollama', DEFAULT_OPENAI_BASE_URL, 'secondary', True)]
        get_primary.assert_not_called()

    def test_secondary_slot_without_a_configured_provider_is_rejected(self, client, db):
        db.clear_setting('secondary_provider')
        response = _post(client, {'slot': 'secondary'})
        assert response.status_code == 400
        assert 'secondary' in response.get_json()['error'].lower()

    @pytest.mark.parametrize('slot', ['bogus', '', None, 3])
    def test_unknown_slot_is_rejected(self, client, db, slot):
        response = _post(client, {'slot': slot})
        assert response.status_code == 400


class TestModelsPreviewKeyIsolation:
    def test_secondary_preview_blocks_saved_key_on_provider_mismatch_or_unconfigured_url(self, client, db):
        db.set_setting('secondary_provider', 'anthropic', is_default=False)
        db.set_setting('secondary_provider_api_key', 'sk-secondary-secret', is_default=False)
        db.set_setting('secondary_provider_base_url', DEFAULT_OPENAI_BASE_URL, is_default=True)
        try:
            with patch('api.settings.providers.create_client_for_provider', return_value=None) as make:
                r = client.get('/api/v1/settings/models?provider=openrouter&slot=secondary')
                assert r.status_code == 200
                assert make.call_args.kwargs.get('api_key_override') == ''

            db.set_setting('secondary_provider', 'openai-compatible', is_default=False)
            with patch('api.settings.providers.create_client_for_provider', return_value=None) as make:
                r = client.get('/api/v1/settings/models?provider=openai-compatible&slot=secondary')
                assert r.status_code == 200
                assert make.call_args.kwargs.get('api_key_override') == ''
        finally:
            db.clear_setting('secondary_provider_api_key')
            db.clear_setting('secondary_provider_base_url')

    def test_typesafe_preview_keeps_its_key_without_a_custom_openai_url(self, client, db, monkeypatch):
        monkeypatch.delenv('OPENAI_BASE_URL', raising=False)
        db.set_setting('openai_api_key', 'sk-oai-secret', is_default=False)
        llm_client.clear_settings_cache()
        try:
            with patch('api.settings.providers.create_client_for_provider', return_value=None) as make:
                r = client.get('/api/v1/settings/models?provider=typesafe')
                assert r.status_code == 200
                assert 'api_key_override' not in make.call_args.kwargs
        finally:
            db.clear_setting('openai_api_key')
            llm_client.clear_settings_cache()

    def test_systemone_compatible_preview_blanks_key_without_configured_url(self, client, db, monkeypatch):
        monkeypatch.delenv('SYSTEMONE_BASE_URL', raising=False)
        db.set_setting('systemone_api_key', 'sk-s1-secret', is_default=False)
        db.clear_setting('systemone_base_url')
        llm_client.clear_settings_cache()
        try:
            with patch('api.settings.providers.create_client_for_provider', return_value=None) as make:
                r = client.get('/api/v1/settings/models?provider=systemone-compatible')
                assert r.status_code == 200
                assert make.call_args.kwargs.get('api_key_override') == ''
        finally:
            db.clear_setting('systemone_api_key')
            llm_client.clear_settings_cache()

    def test_secondary_typesafe_preview_keeps_its_key(self, client, db):
        db.set_setting('secondary_provider', 'typesafe', is_default=False)
        db.set_setting('secondary_provider_api_key', 'sk-secondary-secret', is_default=False)
        db.clear_setting('secondary_provider_base_url')
        try:
            with patch('api.settings.providers.create_client_for_provider', return_value=None) as make:
                r = client.get('/api/v1/settings/models?provider=typesafe&slot=secondary')
                assert r.status_code == 200
                assert 'api_key_override' not in make.call_args.kwargs
        finally:
            db.clear_setting('secondary_provider_api_key')

    def test_build_client_honors_empty_api_key_override_for_all_providers(self, db):
        db.set_setting('anthropic_api_key', 'sk-ant-primary', is_default=False)
        db.set_setting('openrouter_api_key', 'sk-or-primary', is_default=False)
        db.set_setting('openai_api_key', 'sk-oai-primary', is_default=False)
        db.set_setting('ollama_api_key', 'sk-oll-primary', is_default=False)
        db.set_setting('systemone_api_key', 'sk-s1-primary', is_default=False)
        llm_client.clear_settings_cache()
        try:
            ant = llm_client._build_client('anthropic', api_key_override='')
            assert ant.api_key == ''
            openrouter = llm_client._build_client('openrouter', api_key_override='')
            assert openrouter.api_key == 'not-needed'
            oai = llm_client._build_client('openai-compatible', base_url='http://127.0.0.1:8000/v1', api_key_override='')
            assert oai.api_key == 'not-needed'
            oll = llm_client._build_client('ollama', base_url='http://127.0.0.1:11434/v1', api_key_override='')
            assert oll.api_key == 'not-needed'
            s1 = llm_client._build_client('systemone-compatible', base_url='http://127.0.0.1:8000/v1', api_key_override='')
            assert s1.api_key == ''
        finally:
            for key in ('anthropic_api_key', 'openrouter_api_key', 'openai_api_key',
                        'ollama_api_key', 'systemone_api_key'):
                db.clear_setting(key)
            llm_client.clear_settings_cache()
