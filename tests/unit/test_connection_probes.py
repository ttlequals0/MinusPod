"""Tests for the LLM provider and PodcastIndex connection tests (#544).

Covers the /models probe behind /settings/providers/{openai,ollama}/test-connection and
/settings/podcast-index/test; the whisper probe is in test_whisper_connection_test.py."""
import hashlib
import json
from unittest.mock import patch, MagicMock

import pytest
import requests as requests_lib

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('conn_probes_test_', passphrase='conn-probes-test-pass')

from main_app import app  # noqa: E402
from config import DEFAULT_OPENAI_BASE_URL  # noqa: E402
from api.providers import _probe_models_endpoint, _same_server  # noqa: E402
from api.podcast_search import _podcast_index_headers  # noqa: E402
from llm_client import invalidate_provider_cache  # noqa: E402
from provider_probe import MODELS_PROBE_CAP_BYTES, probe_systemone_connection  # noqa: E402
from utils.connection_probe import PROBE_RESPONSE_CAP_BYTES  # noqa: E402
from utils.safe_http import IncompleteResponseError  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for var in ('OPENAI_BASE_URL', 'OPENAI_API_KEY', 'OLLAMA_API_KEY',
                'ANTHROPIC_API_KEY', 'OPENROUTER_API_KEY',
                'PODCAST_INDEX_API_KEY', 'PODCAST_INDEX_API_SECRET'):
        monkeypatch.delenv(var, raising=False)
    # get_effective_base_url reads through a 5s TTL cache; drop it so each
    # test sees the DB values it just wrote (the real save path invalidates
    # this cache on every provider PUT).
    invalidate_provider_cache()


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _response(status, body=b'', json_body=None):
    if json_body is not None:
        body = json.dumps(json_body).encode()
    r = MagicMock()
    r.status_code = status
    r.iter_content = lambda chunk_size: iter([body])
    return r


class TestProbeModelsEndpoint:
    def test_success(self):
        with patch('provider_probe.safe_get',
                   return_value=_response(200, json_body={'data': []})) as sg:
            result = _probe_models_endpoint('http://localhost:11434/v1', 'sk-x')
        assert result['ok'] is True
        assert result['status'] == 200
        assert sg.call_args[0][0] == 'http://localhost:11434/v1/models'
        assert sg.call_args[1]['headers']['Authorization'] == 'Bearer sk-x'

    def test_catalog_over_old_64k_cap_is_ok(self):
        body = {'data': [{'id': f'model-{i}', 'object': 'model'} for i in range(3000)]}
        assert PROBE_RESPONSE_CAP_BYTES < len(json.dumps(body)) < MODELS_PROBE_CAP_BYTES
        with patch('provider_probe.safe_get', return_value=_response(200, json_body=body)):
            result = _probe_models_endpoint('http://localhost:11434/v1', 'sk-x')
        assert result['ok'] is True

    def test_catalog_over_cap_is_reported_as_too_large(self):
        body = b'x' * (MODELS_PROBE_CAP_BYTES + 1)
        with patch('provider_probe.safe_get', return_value=_response(200, body)):
            result = _probe_models_endpoint('http://localhost:11434/v1', 'sk-x')
        assert result['ok'] is False
        assert result['reachable'] is True
        assert result['status'] == 200
        assert 'larger than 4 MB' in result['detail']

    def test_truncated_body_is_reported_as_closed_early(self):
        with patch('provider_probe.safe_get', return_value=_response(200, b'{}')), \
                patch('utils.connection_probe.read_response_capped',
                      side_effect=IncompleteResponseError('short')):
            result = _probe_models_endpoint('http://localhost:11434/v1', 'sk-x')
        assert result['ok'] is False
        assert result['reachable'] is True
        assert result['status'] == 200
        assert 'closed before the full reply' in result['detail']

    def test_no_key_sends_no_auth_header(self):
        with patch('provider_probe.safe_get',
                   return_value=_response(200, json_body={'data': []})) as sg:
            _probe_models_endpoint('http://localhost:11434/v1', '')
        assert 'Authorization' not in sg.call_args[1]['headers']

    def test_404_points_at_path(self):
        with patch('provider_probe.safe_get', return_value=_response(404)):
            result = _probe_models_endpoint('http://localhost:11434', '')
        assert result['ok'] is False
        assert result['reachable'] is True
        assert '/v1' in result['detail']

    def test_401_points_at_key(self):
        with patch('provider_probe.safe_get', return_value=_response(401)):
            result = _probe_models_endpoint('http://server:8000/v1', '')
        assert result['reachable'] is True
        assert 'API key' in result['detail']

    def test_200_non_json_is_not_ok(self):
        with patch('provider_probe.safe_get',
                   return_value=_response(200, body=b'<html>')):
            result = _probe_models_endpoint('http://some-web-server', '')
        assert result['ok'] is False
        assert 'OpenAI-compatible' in result['detail']

    def test_200_json_without_data_list_is_not_ok(self):
        # The real client reads response.data; JSON without it means
        # discovery would fail despite the 200.
        with patch('provider_probe.safe_get',
                   return_value=_response(200, json_body={'error': 'nope'})):
            result = _probe_models_endpoint('http://server:8000/v1', '')
        assert result['ok'] is False
        assert 'model list' in result['detail']

    def test_401_with_key_names_saved_key(self):
        with patch('provider_probe.safe_get', return_value=_response(401)):
            result = _probe_models_endpoint('http://server:8000/v1', 'sk-x')
        assert 'rejected the saved API key' in result['detail']

    def test_connection_error_unreachable(self):
        with patch('provider_probe.safe_get',
                   side_effect=requests_lib.ConnectionError('refused')):
            result = _probe_models_endpoint('http://server:8000/v1', '')
        assert result['ok'] is False
        assert result['reachable'] is False


class TestLlmConnectionEndpoint:
    def _post(self, client, provider, body=None):
        return client.post(f'/api/v1/settings/providers/{provider}/test-connection',
                           data=json.dumps(body if body is not None else {}),
                           content_type='application/json')

    def test_unknown_provider_404(self, client):
        assert self._post(client, 'bogus').status_code == 404

    def test_ollama_base_url_normalized_to_v1(self, client):
        # The real client appends /v1 for Ollama; the probe must match.
        with patch('api.providers._probe_models_endpoint',
                   return_value={'ok': True, 'reachable': True,
                                 'status': 200, 'detail': 'Connected.'}) as probe:
            r = self._post(client, 'ollama',
                           {'baseUrl': 'http://localhost:11434'})
        assert r.status_code == 200
        assert probe.call_args[0][0] == 'http://localhost:11434/v1'

    def test_openai_base_url_not_normalized(self, client):
        with patch('api.providers._probe_models_endpoint',
                   return_value={'ok': True, 'reachable': True,
                                 'status': 200, 'detail': 'Connected.'}) as probe:
            self._post(client, 'openai', {'baseUrl': 'http://server:8000/v1'})
        assert probe.call_args[0][0] == 'http://server:8000/v1'

    def test_saved_key_withheld_from_other_server(self, client, temp_db):
        temp_db.set_secret('openai_api_key', 'sk-openai-saved')
        temp_db.set_setting('openai_base_url', 'http://server:8000/v1')
        with patch('api.providers._probe_models_endpoint',
                   return_value={'ok': True, 'reachable': True,
                                 'status': 200, 'detail': 'Connected.'}) as probe:
            self._post(client, 'openai', {'baseUrl': 'http://evil.example.com/v1'})
        assert probe.call_args[0][1] == ''

    def test_saved_key_sent_to_saved_server(self, client, temp_db):
        temp_db.set_secret('openai_api_key', 'sk-openai-saved')
        temp_db.set_setting('openai_base_url', 'http://server:8000/v1')
        with patch('api.providers._probe_models_endpoint',
                   return_value={'ok': True, 'reachable': True,
                                 'status': 200, 'detail': 'Connected.'}) as probe:
            self._post(client, 'openai', {'baseUrl': 'http://server:8000/v1'})
        assert probe.call_args[0][1] == 'sk-openai-saved'

    def test_empty_body_base_url_is_error(self, client):
        r = self._post(client, 'openai', {'baseUrl': ''})
        assert r.status_code == 200
        assert 'base URL' in r.get_json()['detail']

    def test_non_string_base_url_rejected(self, client):
        assert self._post(client, 'openai', {'baseUrl': 5}).status_code == 400

    def test_key_withheld_when_no_base_url_ever_saved(self, client, temp_db):
        # get_effective_base_url falls back to a hardcoded default; the key
        # gate must not treat that default as an operator-designated server.
        temp_db.set_secret('openai_api_key', 'sk-openai-saved')
        with patch('api.providers._probe_models_endpoint',
                   return_value={'ok': True, 'reachable': True,
                                 'status': 200, 'detail': 'Connected.'}) as probe:
            self._post(client, 'openai',
                       {'baseUrl': 'http://localhost:8000/v1'})
        assert probe.call_args[0][1] == ''

    def test_malformed_port_returns_staged_result_not_500(self, client):
        with patch('api.providers._probe_models_endpoint',
                   return_value={'ok': False, 'reachable': False,
                                 'detail': 'x'}):
            r = self._post(client, 'openai', {'baseUrl': 'http://host:99999999/v1'})
        assert r.status_code == 200

    def test_userinfo_base_url_rejected(self, client):
        r = self._post(client, 'openai',
                       {'baseUrl': 'http://user:pass@server:8000/v1'})
        assert r.status_code == 400
        assert 'credentials' in r.get_json()['error']

    def test_same_server_malformed_port_is_false(self):
        assert _same_server('http://host:notaport/v1',
                            'http://host:8000/v1') is False


class TestFixedProviderConnection:
    def _post(self, client, provider, body=None):
        return client.post(f'/api/v1/settings/providers/{provider}/test-connection',
                           data=json.dumps(body if body is not None else {}),
                           content_type='application/json')

    def test_anthropic_probes_fixed_url(self, client):
        with patch('provider_probe.safe_get',
                   return_value=_response(200, json_body={
                       'data': [{'type': 'model', 'id': 'claude-example'}],
                   })) as sg:
            r = self._post(client, 'anthropic')
        assert r.status_code == 200
        assert r.get_json()['ok'] is True
        assert sg.call_args[0][0] == 'https://api.anthropic.com/v1/models'

    def test_openrouter_probes_fixed_url(self, client):
        with patch('provider_probe.safe_get',
                   return_value=_response(200, json_body={
                       'data': {'label': 'test-key', 'usage': 0},
                   })) as sg:
            r = self._post(client, 'openrouter')
        assert r.get_json()['ok'] is True
        assert sg.call_args[0][0] == 'https://openrouter.ai/api/v1/key'

    @pytest.mark.parametrize(('provider', 'body'), [
        ('anthropic', {'data': [{}]}),
        ('anthropic', {'data': 'not-a-list'}),
        ('openrouter', {'data': {}}),
        ('openrouter', {'error': {'message': 'invalid key'}}),
    ])
    def test_malformed_fixed_provider_response_is_not_healthy(self, client, provider, body):
        with patch('provider_probe.safe_get',
                   return_value=_response(200, json_body=body)):
            result = self._post(client, provider).get_json()
        assert result['ok'] is False
        assert result['reachable'] is True

    def test_body_base_url_ignored_for_fixed_provider(self, client):
        # No baseUrl input exists for fixed providers; a body value must
        # never redirect the probe (or the saved key) anywhere else.
        with patch('provider_probe.safe_get',
                   return_value=_response(200, json_body={
                       'data': [{'id': 'claude-example'}],
                   })) as sg:
            self._post(client, 'anthropic',
                       {'baseUrl': 'http://evil.example.com'})
        assert sg.call_args[0][0] == 'https://api.anthropic.com/v1/models'

    def test_401_without_key(self, client):
        with patch('provider_probe.safe_get', return_value=_response(401)):
            r = self._post(client, 'anthropic')
        data = r.get_json()
        assert data['ok'] is False
        assert data['reachable'] is True
        assert 'Save an API key' in data['detail']

    def test_401_with_saved_key(self, client, temp_db):
        temp_db.set_secret('anthropic_api_key', 'sk-ant-bad')
        with patch('provider_probe.safe_get', return_value=_response(401)) as sg:
            r = self._post(client, 'anthropic')
        data = r.get_json()
        assert 'rejected the saved key' in data['detail']
        assert sg.call_args[1]['headers']['x-api-key'] == 'sk-ant-bad'

    def test_unreachable(self, client):
        with patch('provider_probe.safe_get',
                   side_effect=requests_lib.ConnectionError('no route')):
            r = self._post(client, 'openrouter')
        data = r.get_json()
        assert data['ok'] is False
        assert data['reachable'] is False


class TestSecondaryProviderConnection:
    """/settings/providers/secondary/test-connection: the same staged
    probe as the primary routes above, but targeting the
    secondary_provider_* settings and secondary_provider_api_key secret."""

    def _post(self, client, body=None):
        return client.post('/api/v1/settings/providers/secondary/test-connection',
                           data=json.dumps(body if body is not None else {}),
                           content_type='application/json')

    def test_not_configured(self, client, temp_db):
        temp_db.clear_setting('secondary_provider')
        r = self._post(client)
        assert r.status_code == 200
        data = r.get_json()
        assert data['ok'] is False
        assert 'secondary provider type' in data['detail'].lower()

    def test_fixed_endpoint_type_uses_secondary_key(self, client, temp_db):
        temp_db.set_setting('secondary_provider', 'anthropic', is_default=False)
        temp_db.set_secret('secondary_provider_api_key', 'sk-ant-secondary')
        temp_db.set_secret('anthropic_api_key', 'sk-ant-primary')
        with patch('provider_probe.safe_get', return_value=_response(200, json_body={
            'data': [{'id': 'claude-example'}],
        })) as sg:
            r = self._post(client)
        assert r.status_code == 200
        assert r.get_json()['ok'] is True
        assert sg.call_args[0][0] == 'https://api.anthropic.com/v1/models'
        assert sg.call_args[1]['headers']['x-api-key'] == 'sk-ant-secondary'

    def test_openai_compatible_type_uses_secondary_base_and_key(self, client, temp_db):
        temp_db.set_setting('secondary_provider', 'openai-compatible', is_default=False)
        temp_db.set_setting('secondary_provider_base_url', 'http://server:8000/v1')
        temp_db.set_secret('secondary_provider_api_key', 'sk-secondary-saved')
        with patch('api.providers._probe_models_endpoint',
                   return_value={'ok': True, 'reachable': True,
                                 'status': 200, 'detail': 'Connected.'}) as probe:
            r = self._post(client, {'baseUrl': 'http://server:8000/v1'})
        assert r.status_code == 200
        assert probe.call_args[0][0] == 'http://server:8000/v1'
        assert probe.call_args[0][1] == 'sk-secondary-saved'

    def test_key_withheld_from_other_server(self, client, temp_db):
        temp_db.set_setting('secondary_provider', 'openai-compatible', is_default=False)
        temp_db.set_setting('secondary_provider_base_url', 'http://server:8000/v1')
        temp_db.set_secret('secondary_provider_api_key', 'sk-secondary-saved')
        with patch('api.providers._probe_models_endpoint',
                   return_value={'ok': True, 'reachable': True,
                                 'status': 200, 'detail': 'Connected.'}) as probe:
            self._post(client, {'baseUrl': 'http://evil.example.com/v1'})
        assert probe.call_args[0][1] == ''

    def test_ollama_type_base_url_normalized_to_v1(self, client, temp_db):
        temp_db.set_setting('secondary_provider', 'ollama', is_default=False)
        temp_db.set_setting('secondary_provider_base_url', 'http://localhost:11434')
        with patch('api.providers._probe_models_endpoint',
                   return_value={'ok': True, 'reachable': True,
                                 'status': 200, 'detail': 'Connected.'}) as probe:
            r = self._post(client, {'baseUrl': 'http://localhost:11434'})
        assert r.status_code == 200
        assert probe.call_args[0][0] == 'http://localhost:11434/v1'

    def test_empty_base_url_is_error(self, client, temp_db):
        temp_db.set_setting('secondary_provider', 'openai-compatible', is_default=False)
        r = self._post(client, {'baseUrl': ''})
        assert r.status_code == 200
        assert 'base URL' in r.get_json()['detail']

    def test_non_string_base_url_rejected(self, client, temp_db):
        temp_db.set_setting('secondary_provider', 'openai-compatible', is_default=False)
        assert self._post(client, {'baseUrl': 5}).status_code == 400

    def test_draft_provider_overrides_saved_type(self, client, temp_db):
        """A `provider` in the body probes the form's current (unsaved)
        selection, not the last-saved secondary_provider setting."""
        temp_db.set_setting('secondary_provider', 'ollama', is_default=False)
        temp_db.set_secret('secondary_provider_api_key', 'sk-ollama-secondary')
        with patch('provider_probe.safe_get', return_value=_response(200, json_body={
            'data': [{'id': 'claude-example'}],
        })) as sg:
            r = self._post(client, {'provider': 'anthropic'})
        assert r.status_code == 200
        assert r.get_json()['ok'] is True
        assert sg.call_args[0][0] == 'https://api.anthropic.com/v1/models'

    def test_draft_provider_withholds_key_saved_for_another_type(self, client, temp_db):
        """The stored key was entered for the saved type, so a fixed-endpoint
        probe of an unsaved type override must not send it."""
        temp_db.set_setting('secondary_provider', 'ollama', is_default=False)
        temp_db.set_secret('secondary_provider_api_key', 'sk-ollama-secondary')
        with patch('provider_probe.safe_get', return_value=_response(401)) as sg:
            r = self._post(client, {'provider': 'anthropic'})
        assert r.status_code == 200
        assert 'x-api-key' not in sg.call_args[1]['headers']
        assert 'Save an API key' in r.get_json()['detail']

    def test_draft_provider_withholds_key_for_configurable_type(self, client, temp_db):
        temp_db.set_setting('secondary_provider', 'anthropic', is_default=False)
        temp_db.set_setting('secondary_provider_base_url', 'http://server:8000/v1')
        temp_db.set_secret('secondary_provider_api_key', 'sk-ant-secondary')
        with patch('api.providers._probe_models_endpoint',
                   return_value={'ok': True, 'reachable': True,
                                 'status': 200, 'detail': 'Connected.'}) as probe:
            self._post(client, {'provider': 'openai-compatible',
                                'baseUrl': 'http://server:8000/v1'})
        assert probe.call_args[0][1] == ''

    def test_key_withheld_when_no_base_url_ever_saved(self, client, temp_db):
        """The default endpoint is not an operator-designated server, so it
        must not pass the saved-URL gate."""
        temp_db.set_setting('secondary_provider', 'openai-compatible', is_default=False)
        temp_db.clear_setting('secondary_provider_base_url')
        temp_db.set_secret('secondary_provider_api_key', 'sk-secondary-saved')
        with patch('api.providers._probe_models_endpoint',
                   return_value={'ok': True, 'reachable': True,
                                 'status': 200, 'detail': 'Connected.'}) as probe:
            r = self._post(client)
        assert r.status_code == 200
        assert probe.call_args[0][0] == DEFAULT_OPENAI_BASE_URL
        assert probe.call_args[0][1] == ''

    def test_userinfo_base_url_rejected(self, client, temp_db):
        temp_db.set_setting('secondary_provider', 'openai-compatible', is_default=False)
        r = self._post(client, {'baseUrl': 'http://user:pass@server:8000/v1'})
        assert r.status_code == 400
        assert 'credentials' in r.get_json()['error']

    def test_draft_provider_and_base_url_used_together(self, client, temp_db):
        """A type change and a base URL edit made in the same unsaved form
        state are both honored, not just whichever was saved last."""
        temp_db.set_setting('secondary_provider', 'anthropic', is_default=False)
        temp_db.set_setting('secondary_provider_base_url', 'http://saved-host:8000/v1')
        temp_db.set_secret('secondary_provider_api_key', 'sk-secondary-saved')
        with patch('api.providers._probe_models_endpoint',
                   return_value={'ok': True, 'reachable': True,
                                 'status': 200, 'detail': 'Connected.'}) as probe:
            r = self._post(client, {
                'provider': 'openai-compatible',
                'baseUrl': 'http://draft-host:8000/v1',
            })
        assert r.status_code == 200
        assert probe.call_args[0][0] == 'http://draft-host:8000/v1'
        # The draft base URL does not match the saved one, so the gate
        # withholds the key even though a key is configured.
        assert probe.call_args[0][1] == ''

    def test_invalid_draft_provider_rejected(self, client, temp_db):
        temp_db.set_setting('secondary_provider', 'anthropic', is_default=False)
        assert self._post(client, {'provider': 'bogus'}).status_code == 400


class TestLegacyKeyTestOllamaNormalization:
    def test_test_route_normalizes_ollama_to_v1(self, client, temp_db):
        temp_db.set_secret('ollama_api_key', 'sk-ollama')
        temp_db.set_setting('openai_base_url', 'http://localhost:11434')
        with patch('api.providers.safe_get',
                   return_value=_response(200, json_body={'data': []})) as sg:
            r = client.post('/api/v1/settings/providers/ollama/test')
        assert r.status_code == 200
        assert sg.call_args[0][0] == 'http://localhost:11434/v1/models'


class TestSystemOneProbeUrl:
    @pytest.mark.parametrize('base_url, expected', [
        ('https://openrouter.ai/api/v1', 'https://openrouter.ai/api/v1/models?output_modalities=decisions'),
        ('https://example.com/v1', 'https://example.com/v1/models'),
    ])
    def test_probe_uses_the_discovery_url(self, base_url, expected):
        with patch('provider_probe.safe_get', return_value=_response(200, json_body={'data': []})) as get:
            result = probe_systemone_connection('systemone-compatible', base_url, 'k')
        assert result['ok'] is True
        assert get.call_args[0][0] == expected


class TestNativeProviderConnection:
    @pytest.mark.parametrize('provider', ['typesafe', 'systemone-compatible'])
    @pytest.mark.parametrize('slot, action', [
        ('primary', 'test'), ('primary', 'test-connection'), ('secondary', 'test-connection'),
    ])
    def test_save_and_test_without_stage_models(self, client, temp_db, provider, slot, action):
        for key in ('claude_model', 'verification_model', 'review_model'):
            temp_db.set_setting(key, '', is_default=False)
        base = 'http://localhost:8000/v1'
        secret = 'sk-secondary-saved' if slot == 'secondary' else 'sk-openai-saved'
        with patch('provider_probe.safe_get', return_value=_response(200, json_body={'data': []})) as get, \
                patch('provider_probe.llm_client.create_client_for_provider',
                      side_effect=AssertionError('manual connection must not run inference')):
            if slot == 'primary':
                saved = client.put(f'/api/v1/settings/providers/{provider}',
                                   json={'apiKey': secret, 'baseUrl': base})
                path = f'/api/v1/settings/providers/{provider}/{action}'
                body = {}
            else:
                saved = client.put('/api/v1/settings/ad-detection', json={
                    'secondaryProvider': provider, 'secondaryProviderApiKey': secret,
                    'secondaryProviderBaseUrl': base,
                })
                path = '/api/v1/settings/providers/secondary/test-connection'
                body = {'provider': provider}
            assert saved.status_code == 200, saved.get_json()
            response = client.post(path, json=body)
        assert response.status_code == 200
        result = response.get_json()
        assert result['ok'] is True and result['reachable'] is True
        assert result['validation'] == 'model_catalog' and result['inferenceChecked'] is False
        assert result['detail'] == 'Connection successful. Inference not tested.'
        assert get.call_count == 1
        assert get.call_args[0][0] == (
            'https://api.typesafe.ai/v1/models' if provider == 'typesafe' else f'{base}/models')
        assert get.call_args.kwargs['headers']['Authorization'] == f'Bearer {secret}'
        assert temp_db.get_connection().execute('SELECT COUNT(*) FROM llm_call_usage').fetchone()[0] == 0
        for key in ('claude_model', 'verification_model', 'review_model'):
            assert not temp_db.get_setting(key)

    @pytest.mark.parametrize('slot', ['primary', 'secondary'])
    def test_compatible_draft_url_withholds_saved_key(self, client, temp_db, slot):
        if slot == 'primary':
            temp_db.set_setting('systemone_base_url', 'http://server:8000/v1')
            temp_db.set_secret('systemone_api_key', 'sk-openai-saved')
            path = '/api/v1/settings/providers/systemone-compatible/test-connection'
        else:
            temp_db.set_setting('secondary_provider', 'systemone-compatible', is_default=False)
            temp_db.set_setting('secondary_provider_base_url', 'http://server:8000/v1')
            temp_db.set_secret('secondary_provider_api_key', 'sk-secondary-saved')
            path = '/api/v1/settings/providers/secondary/test-connection'
        with patch('provider_probe.safe_get', return_value=_response(200, json_body={'data': []})) as get:
            result = client.post(path, json={'baseUrl': 'http://evil.example.com/v1'}).get_json()
        assert result['ok'] is True and result['inferenceChecked'] is False
        assert 'Authorization' not in get.call_args.kwargs['headers']

    def test_draft_type_withholds_secondary_key(self, client, temp_db):
        temp_db.set_setting('secondary_provider', 'anthropic', is_default=False)
        temp_db.set_secret('secondary_provider_api_key', 'sk-secondary-saved')
        with patch('provider_probe.safe_get', return_value=_response(200, json_body={'data': []})) as get:
            result = client.post('/api/v1/settings/providers/secondary/test-connection', json={
                'provider': 'systemone-compatible', 'baseUrl': 'http://localhost:8000/v1',
            }).get_json()
        assert result['ok'] is True and result['inferenceChecked'] is False
        assert 'Authorization' not in get.call_args.kwargs['headers']

    @pytest.mark.parametrize('slot', ['primary', 'secondary'])
    def test_typesafe_missing_key_never_sends(self, client, temp_db, monkeypatch, slot):
        monkeypatch.delenv('TYPESAFE_API_KEY', raising=False)
        if slot == 'primary':
            path = '/api/v1/settings/providers/typesafe/test-connection'
        else:
            temp_db.set_setting('secondary_provider', 'typesafe', is_default=False)
            path = '/api/v1/settings/providers/secondary/test-connection'
        with patch('provider_probe.safe_get') as get:
            result = client.post(path, json={}).get_json()
        assert result['ok'] is False and result['reachable'] is False
        assert result['inferenceChecked'] is False
        get.assert_not_called()

    @pytest.mark.parametrize('slot', ['primary', 'secondary'])
    def test_compatible_invalid_url_never_sends(self, client, temp_db, slot):
        if slot == 'primary':
            path = '/api/v1/settings/providers/systemone-compatible/test-connection'
        else:
            temp_db.set_setting('secondary_provider', 'systemone-compatible', is_default=False)
            path = '/api/v1/settings/providers/secondary/test-connection'
        with patch('provider_probe.safe_get') as get:
            assert client.post(path, json={'baseUrl': 'http://user:pass@server:8000/v1'}).status_code == 400
            result = client.post(path, json={'baseUrl': 'http://169.254.169.254/latest'}).get_json()
        assert result['ok'] is False and result['reachable'] is False
        get.assert_not_called()

    def test_explicit_model_does_not_change_manual_probe(self, client, temp_db):
        temp_db.set_setting('systemone_base_url', 'http://localhost:8000/v1')
        with patch('provider_probe.safe_get', return_value=_response(200, json_body={'data': []})) as get:
            result = client.post('/api/v1/settings/providers/systemone-compatible/test-connection',
                                 json={'model': 'selected-model'}).get_json()
        assert result['ok'] is True and result['inferenceChecked'] is False
        assert get.call_count == 1 and get.call_args[0][0].endswith('/models')

    @pytest.mark.parametrize('status', [401, 403])
    @pytest.mark.parametrize('provider', ['typesafe', 'systemone-compatible'])
    def test_auth_denial_is_not_connection_success(self, client, temp_db, provider, status):
        temp_db.set_secret('typesafe_api_key' if provider == 'typesafe' else 'systemone_api_key', 'sk-openai-saved')
        temp_db.set_setting('systemone_base_url', 'http://localhost:8000/v1')
        with patch('provider_probe.safe_get', return_value=_response(status)):
            result = client.post(f'/api/v1/settings/providers/{provider}/test').get_json()
        assert result['ok'] is False and result['reachable'] is True
        assert result['status'] == status and result['inferenceChecked'] is False
        assert 'rejected the saved API key' in result['detail']

    @pytest.mark.parametrize('body', [{'models': []}, {'models': [{'name': 'claude-example'}]}])
    def test_native_catalog_alternative_shape(self, client, temp_db, body):
        temp_db.set_setting('systemone_base_url', 'http://localhost:8000/v1')
        with patch('provider_probe.safe_get', return_value=_response(200, json_body=body)):
            result = client.post('/api/v1/settings/providers/systemone-compatible/test').get_json()
        assert result['ok'] is True and result['inferenceChecked'] is False

    @pytest.mark.parametrize('status, body', [(200, {'error': 'nope'}), (200, {'data': [{}]}), (404, {})])
    def test_unusable_catalog_does_not_claim_inference_failure(self, client, temp_db, status, body):
        temp_db.set_setting('systemone_base_url', 'http://localhost:8000/v1')
        with patch('provider_probe.safe_get', return_value=_response(status, json_body=body)):
            result = client.post('/api/v1/settings/providers/systemone-compatible/test').get_json()
        assert result['ok'] is False and result['reachable'] is True
        assert result['inferenceChecked'] is False
        assert result['detail'] == (
            'The model list endpoint was not found (HTTP 404).'
            if status == 404 else 'The server did not return a model list.')

    def test_network_failure_never_uses_cached_models(self, client, temp_db):
        temp_db.set_setting('systemone_base_url', 'http://localhost:8000/v1')
        with patch('provider_probe.safe_get', side_effect=requests_lib.ConnectionError('refused')), \
                patch('llm_client.SystemOneClient.list_models', return_value=[{'id': 'claude-example'}]) as cached:
            result = client.post('/api/v1/settings/providers/systemone-compatible/test').get_json()
        assert result['ok'] is False and result['reachable'] is False
        assert result['inferenceChecked'] is False
        cached.assert_not_called()


class TestPodcastIndexHeaders:
    def test_signature_shape(self):
        headers = _podcast_index_headers('key123', 'secret456')
        assert headers['X-Auth-Key'] == 'key123'
        expected = hashlib.sha1(
            ('key123' + 'secret456' + headers['X-Auth-Date']).encode()
        ).hexdigest()  # nosec B324 - mirrors the PodcastIndex contract
        assert headers['Authorization'] == expected


class TestPodcastIndexEndpoint:
    def _post(self, client):
        return client.post('/api/v1/settings/podcast-index/test')

    def test_no_credentials(self, client):
        r = self._post(client)
        assert r.status_code == 200
        data = r.get_json()
        assert data['ok'] is False
        assert 'save' in data['detail'].lower()

    def test_bad_credentials_401(self, client):
        with patch('api.podcast_search._get_podcast_index_credentials',
                   return_value=('k', 's')), \
             patch('api.podcast_search.safe_get',
                   return_value=_response(401, json_body={'status': 'false'})):
            r = self._post(client)
        data = r.get_json()
        assert data['ok'] is False
        assert data['reachable'] is True
        assert 'credentials' in data['detail']

    def test_valid_credentials(self, client):
        with patch('api.podcast_search._get_podcast_index_credentials',
                   return_value=('k', 's')), \
             patch('api.podcast_search.safe_get',
                   return_value=_response(200, json_body={'status': 'true',
                                                          'feeds': []})) as sg:
            r = self._post(client)
        data = r.get_json()
        assert data['ok'] is True
        assert data['status'] == 200
        assert sg.call_args[1]['headers']['X-Auth-Key'] == 'k'

    def test_unreachable(self, client):
        with patch('api.podcast_search._get_podcast_index_credentials',
                   return_value=('k', 's')), \
             patch('api.podcast_search.safe_get',
                   side_effect=requests_lib.ConnectionError('down')):
            r = self._post(client)
        data = r.get_json()
        assert data['ok'] is False
        assert data['reachable'] is False
