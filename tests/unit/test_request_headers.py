"""Custom request headers per provider key set: validation, storage, sending, isolation, redaction."""
import json
from unittest.mock import MagicMock, patch

import httpx
import pytest
import requests

from tests.app_bootstrap import bootstrap

bootstrap('request_headers_test_', passphrase='request-headers-test-pass')

import config_transfer  # noqa: E402
import llm_client  # noqa: E402
import request_headers as rh  # noqa: E402
from database import Database  # noqa: E402
from main_app import app  # noqa: E402
from secrets_crypto import REQUEST_HEADER_SETTINGS, SECRET_SETTING_KEYS  # noqa: E402
from systemone import transport as s1_transport  # noqa: E402
from transcriber import remote, settings as transcriber_settings  # noqa: E402
from utils import safe_http  # noqa: E402
from utils.http import redact_api_tokens, redact_log_text  # noqa: E402

CF = {'CF-Access-Client-Id': 'client-id-placeholder', 'CF-Access-Client-Secret': 'client-secret-placeholder'}
PROVIDERS = '/api/v1/settings/providers'


@pytest.fixture(autouse=True)
def _clean():
    db = Database()
    for setting in REQUEST_HEADER_SETTINGS.values():
        db.clear_secret(setting)
    llm_client._client_cache.clear()
    llm_client.clear_settings_cache()
    yield


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _put(client, provider, body):
    return client.put(f'{PROVIDERS}/{provider}', json=body)


def _set(key_setting, headers):
    rh.write_request_headers(Database(), key_setting, headers)


class TestValidation:
    @pytest.mark.parametrize('name', ['', 'bad name', 'x' * 65, 'a:b', 'caf\u00e9', 'a\nb'])
    def test_bad_names(self, name):
        with pytest.raises(rh.HeaderValidationError):
            rh.apply_header_updates({}, {name: 'value'})

    @pytest.mark.parametrize('name', ['Host', 'content-length', 'Transfer-Encoding', 'CONNECTION'])
    def test_framing_names_rejected(self, name):
        with pytest.raises(rh.HeaderValidationError):
            rh.apply_header_updates({}, {name: 'value'})

    @pytest.mark.parametrize('name', ['Authorization', 'User-Agent', 'x-api-key', 'Cookie', 'X-Stainless-Lang',
                                      'anthropic-version', 'Content-Type', 'api-key'])
    def test_other_names_allowed(self, name):
        assert rh.apply_header_updates({}, {name: 'value'}) == {name: 'value'}

    @pytest.mark.parametrize('value', ['', ' lead', 'trail ', 'a\rb', 'a\nb', 'a\0b', 'x' * 4097, 5, True])
    def test_bad_values(self, value):
        with pytest.raises(rh.HeaderValidationError):
            rh.apply_header_updates({}, {'X-Test': value})

    def test_max_length_value_and_name_accepted(self):
        assert rh.apply_header_updates({}, {'n' * 64: 'v' * 4096})

    def test_limit_of_ten(self):
        ten = {f'X-H{i}': 'value' for i in range(10)}
        assert len(rh.apply_header_updates({}, ten)) == 10
        with pytest.raises(rh.HeaderValidationError):
            rh.apply_header_updates(ten, {'X-Extra': 'value'})

    def test_body_must_be_an_object(self):
        with pytest.raises(rh.HeaderValidationError):
            rh.apply_header_updates({}, ['X-Test'])


class TestWriteSemantics:
    def test_set_replace_remove_keep(self):
        merged = rh.apply_header_updates({}, {'A-One': 'one', 'B-Two': 'two'})
        merged = rh.apply_header_updates(merged, {'A-One': 'uno'})
        assert merged == {'A-One': 'uno', 'B-Two': 'two'}
        merged = rh.apply_header_updates(merged, {'B-Two': None})
        assert merged == {'A-One': 'uno'}
        assert rh.apply_header_updates(merged, {}) == merged

    def test_names_compare_ignoring_case(self):
        merged = rh.apply_header_updates({'A-One': 'one'}, {'a-one': 'two'})
        assert merged == {'a-one': 'two'}
        assert rh.apply_header_updates(merged, {'A-ONE': None}) == {}

    def test_api_write_and_names_only_read(self, client):
        r = _put(client, 'openai', {'headers': CF})
        assert r.status_code == 200
        assert r.get_json()['headerNames'] == ['CF-Access-Client-Id', 'CF-Access-Client-Secret']
        listing = client.get(PROVIDERS)
        assert listing.get_json()['openai']['headerNames'] == ['CF-Access-Client-Id', 'CF-Access-Client-Secret']
        assert listing.get_json()['ollama']['headerNames'] == []
        for value in CF.values():
            assert value not in r.get_data(as_text=True)
            assert value not in listing.get_data(as_text=True)

    def test_api_null_removes_and_empty_changes_nothing(self, client):
        _put(client, 'openai', {'headers': CF})
        assert _put(client, 'openai', {'headers': {}}).get_json()['headerNames'] == sorted(CF)
        r = _put(client, 'openai', {'headers': {'CF-Access-Client-Id': None}})
        assert r.get_json()['headerNames'] == ['CF-Access-Client-Secret']
        assert rh.request_headers_for('openai_api_key') == {'CF-Access-Client-Secret': CF['CF-Access-Client-Secret']}

    def test_key_clear_keeps_headers_and_delete_removes_them(self, client):
        _put(client, 'openai', {'apiKey': 'sk-placeholder', 'headers': CF})
        _put(client, 'openai', {'apiKey': None})
        assert rh.request_headers_for('openai_api_key') == CF
        assert client.delete(f'{PROVIDERS}/openai').status_code == 200
        assert rh.request_headers_for('openai_api_key') == {}

    def test_ad_reset_clears_headers_of_the_keys_it_clears(self, client):
        for key in REQUEST_HEADER_SETTINGS:
            _set(key, {'X-Test': 'test-value'})
        assert client.post('/api/v1/settings/ad-detection/reset').status_code == 200
        for key in REQUEST_HEADER_SETTINGS:
            expected = {} if key in ('openrouter_api_key', 'whisper_api_key') else {'X-Test': 'test-value'}
            assert rh.request_headers_for(key) == expected, key

    @pytest.mark.parametrize('headers', [
        {'Host': 'example.com'}, {'X-Test': ''}, {'bad name': 'v'}, ['x'], 'x',
        {f'X-H{i}': 'value' for i in range(11)},
    ])
    def test_api_rejects_invalid(self, client, headers):
        r = _put(client, 'openai', {'headers': headers})
        assert r.status_code == 400
        assert rh.request_headers_for('openai_api_key') == {}

    def test_settings_payload_for_slots(self, client):
        r = client.put('/api/v1/settings/ad-detection', json={
            'secondaryProviderHeaders': {'X-Second': 'second-value'},
            'failoverLlmHeaders': {'X-Fail': 'fail-value'},
            'failoverWhisperHeaders': {'X-Fw': 'fw-value'},
            'whisperHeaders': {'X-W': 'w-value'},
        })
        assert r.status_code == 200, r.get_data(as_text=True)
        body = client.get('/api/v1/settings').get_json()
        assert body['secondaryProviderHeaderNames'] == ['X-Second']
        assert body['failoverLlmHeaderNames'] == ['X-Fail']
        assert body['failoverWhisperHeaderNames'] == ['X-Fw']
        assert body['whisperHeaderNames'] == ['X-W']
        for value in ('second-value', 'fail-value', 'fw-value', 'w-value'):
            assert value not in json.dumps(body)
        bad = client.put('/api/v1/settings/ad-detection', json={'failoverLlmHeaders': {'Host': 'x'}})
        assert bad.status_code == 400
        bad = client.put('/api/v1/settings/ad-detection', json={'whisperHeaders': 'x'})
        assert bad.status_code == 400


class TestStorage:
    def test_stored_encrypted(self):
        _set('openai_api_key', CF)
        raw = Database().get_setting('openai_request_headers')
        assert raw.startswith('enc:v1:')
        assert 'client-secret-placeholder' not in raw
        assert 'openai_request_headers' in SECRET_SETTING_KEYS

    def test_each_key_set_has_its_own_setting(self):
        assert len(set(REQUEST_HEADER_SETTINGS.values())) == len(REQUEST_HEADER_SETTINGS) == 10
        assert REQUEST_HEADER_SETTINGS['secondary_provider_api_key'] == 'secondary_provider_request_headers'
        assert REQUEST_HEADER_SETTINGS['failover_whisper_api_key'] == 'failover_whisper_request_headers'


class TestClientsSendOwnHeaders:
    def test_openai_compatible_and_isolation_from_ollama(self):
        _set('openai_api_key', {'X-Openai': 'openai-value'})
        _set('ollama_api_key', {'X-Ollama': 'ollama-value'})
        openai_client = llm_client._build_client('openai-compatible')
        openai_client._ensure_client()
        headers = openai_client._client.default_headers
        assert headers['X-Openai'] == 'openai-value' and 'X-Ollama' not in headers
        ollama_client = llm_client._build_client('ollama')
        ollama_client._ensure_client()
        assert 'X-Openai' not in ollama_client._client.default_headers
        assert ollama_client._client.default_headers['X-Ollama'] == 'ollama-value'

    def test_openrouter_keeps_its_own_client_headers(self):
        _set('openrouter_api_key', {'X-Or': 'or-value'})
        c = llm_client._build_client('openrouter')
        c._ensure_client()
        assert c._client.default_headers['X-Or'] == 'or-value'
        assert 'X-Title' in c._client.default_headers

    def test_anthropic(self):
        _set('anthropic_api_key', {'X-Ant': 'ant-value'})
        c = llm_client._build_client('anthropic')
        c.api_key = 'sk-placeholder'
        c._ensure_client()
        assert c._client.default_headers['X-Ant'] == 'ant-value'

    def test_custom_overrides_client_headers(self):
        _set('anthropic_api_key', {'Authorization': 'Bearer gateway', 'User-Agent': 'custom-agent'})
        c = llm_client._build_client('anthropic')
        c.api_key = 'sk-placeholder'
        c._ensure_client()
        from anthropic._models import FinalRequestOptions
        sent = c._client._build_request(FinalRequestOptions(method='post', url='/v1/messages', json_data={}))
        assert sent.headers['authorization'] == 'Bearer gateway'
        assert sent.headers['user-agent'] == 'custom-agent'
        _set('openai_api_key', {'authorization': 'Bearer gateway', 'user-agent': 'custom-agent'})
        o = llm_client._build_client('openai-compatible')
        o._ensure_client()
        assert o._client.default_headers['authorization'] == 'Bearer gateway'
        assert o._client.default_headers['user-agent'] == 'custom-agent'
        assert sum(1 for k in o._client.default_headers if k.lower() == 'authorization') == 1

    def test_sdk_clients_do_not_follow_redirects_only_with_custom_headers(self):
        _set('openai_api_key', {'X-Openai': 'openai-value'})
        with_headers = llm_client._build_client('openai-compatible')
        with_headers._ensure_client()
        assert with_headers._client._client.follow_redirects is False
        _set('anthropic_api_key', {'X-Ant': 'ant-value'})
        ant = llm_client._build_client('anthropic')
        ant.api_key = 'sk-placeholder'
        ant._ensure_client()
        assert ant._client._client.follow_redirects is False

    def test_ollama_native(self):
        _set('ollama_api_key', {'X-Ollama': 'ollama-value'})
        _set('openai_api_key', {'X-Openai': 'openai-value'})
        Database().set_setting('ollama_num_ctx', '8192')
        llm_client.clear_settings_cache()
        c = llm_client._build_client('ollama')
        assert isinstance(c, llm_client.OllamaNativeClient)
        response = MagicMock(ok=True)
        response.json.return_value = {}
        with patch('utils.safe_http.safe_post', return_value=response) as post:
            c._send_ollama_native_request({}, 5)
        sent = post.call_args.kwargs
        assert sent['custom_headers'] == {'X-Ollama': 'ollama-value'}
        with patch('utils.safe_http.safe_get', return_value=response) as get:
            c._try_ollama_native_list()
        assert get.call_args.kwargs['custom_headers'] == {'X-Ollama': 'ollama-value'}

    def test_secondary_and_failover_slots_use_only_their_own_sets(self):
        _set('openai_api_key', {'X-Primary': 'primary-value'})
        _set('secondary_provider_api_key', {'X-Second': 'second-value'})
        _set('failover_llm_api_key', {'X-Fail': 'fail-value'})
        for slot, expected, other in (('secondary', 'X-Second', 'X-Fail'), ('failover', 'X-Fail', 'X-Second')):
            c = llm_client._build_client('openai-compatible', credential_slot=slot)
            c._ensure_client()
            headers = c._client.default_headers
            assert expected in headers and other not in headers and 'X-Primary' not in headers

    def test_systemone_transport_sends_headers_and_pins_no_redirects(self):
        seen = {}

        def handler(request):
            seen.update(request.headers)
            return httpx.Response(302, headers={'location': 'https://other.example/x'})

        http = httpx.Client(transport=httpx.MockTransport(handler))
        t = s1_transport.SystemOneTransport(
            url='https://s1.example/systemone', api_key='k', model='m', timeout=5,
            http_client=http, request_headers={'X-S1': 's1-value'})
        with pytest.raises(Exception):
            t.probe_once({}, on_dispatch=lambda: None)
        assert seen['x-s1'] == 's1-value'
        assert s1_transport.SystemOneTransport(
            url='u', api_key='k', model='m', timeout=5).http_client.follow_redirects is False
        c = llm_client.SystemOneClient('systemone-compatible', base_url='https://s1.example', api_key='k')
        assert c._get_http_client(5).follow_redirects is False

    def test_systemone_client_gets_its_set(self):
        _set('systemone_api_key', {'X-S1': 's1-value'})
        _set('typesafe_api_key', {'X-Ts': 'ts-value'})
        Database().set_setting('systemone_base_url', 'https://s1.example', is_default=False)
        llm_client.clear_settings_cache()
        c = llm_client._build_client('systemone-compatible')
        assert c.request_headers == {'X-S1': 's1-value'}

    def test_whisper_primary_and_failover(self):
        _set('whisper_api_key', {'X-W': 'w-value'})
        _set('failover_whisper_api_key', {'X-Fw': 'fw-value'})
        assert transcriber_settings._get_whisper_settings()['request_headers'] == {'X-W': 'w-value'}
        assert transcriber_settings._get_failover_whisper_settings()['request_headers'] == {'X-Fw': 'fw-value'}

    def test_whisper_probe_and_upload_send_headers(self):
        ok = MagicMock(status_code=200)
        ok.iter_content = lambda chunk_size: iter([b'{}'])
        with patch('transcriber.remote.safe_post', return_value=ok) as post:
            remote.probe_transcription_endpoint(
                'http://transcriber:8001/v3', api_key='k', request_headers={'X-W': 'w-value'})
        assert post.call_args.kwargs['custom_headers'] == {'X-W': 'w-value'}
        health = MagicMock(status_code=200)
        health.json.return_value = {'instance': 'a'}
        with patch('transcriber.remote.safe_get', return_value=health) as get:
            remote.probe_whisper_health('http://transcriber:8001/v3', samples=1, refresh=True,
                                        api_key='k', request_headers={'X-W': 'w-value'})
        assert get.call_args.kwargs['custom_headers'] == {'X-W': 'w-value'}


class TestProbesAndUnsavedServers:
    def test_saved_headers_only_for_saved_server(self, client):
        _put(client, 'openai', {'baseUrl': 'https://llm.example/v1', 'headers': {'X-Saved': 'saved-value'}})
        with patch('api.providers._probe_models_endpoint', return_value={'ok': True}) as probe:
            client.post(f'{PROVIDERS}/openai/test-connection', json={'baseUrl': 'https://llm.example/v1'})
            assert probe.call_args.args[2] == {'X-Saved': 'saved-value'}
            client.post(f'{PROVIDERS}/openai/test-connection', json={'baseUrl': 'https://other.example/v1'})
            assert probe.call_args.args[2] == {}

    def test_unsaved_headers_used_for_one_request_only(self, client):
        _put(client, 'openai', {'baseUrl': 'https://llm.example/v1', 'headers': {'X-Saved': 'saved-value'}})
        body = {'baseUrl': 'https://other.example/v1', 'headers': {'X-Try': 'try-value'}}
        with patch('api.providers._probe_models_endpoint', return_value={'ok': True}) as probe:
            client.post(f'{PROVIDERS}/openai/test-connection', json=body)
        assert probe.call_args.args[2] == {'X-Try': 'try-value'}
        assert rh.request_headers_for('openai_api_key') == {'X-Saved': 'saved-value'}
        bad = client.post(f'{PROVIDERS}/openai/test-connection', json={'baseUrl': 'https://x.example/v1',
                                                                      'headers': {'Host': 'x'}})
        assert bad.status_code == 400

    def test_whisper_test_gates_saved_headers(self, client):
        _set('whisper_api_key', {'X-W': 'w-value'})
        db = Database()
        db.set_setting('whisper_api_base_url', 'http://transcriber:8001/v3', is_default=False)
        with patch('transcriber.remote.probe_transcription_endpoint', return_value={'ok': False}) as probe:
            client.post(f'{PROVIDERS}/whisper/test-connection', json={'baseUrl': 'http://transcriber:8001/v3'})
            assert probe.call_args.kwargs['request_headers'] == {'X-W': 'w-value'}
            client.post(f'{PROVIDERS}/whisper/test-connection', json={'baseUrl': 'http://elsewhere:8001/v3'})
            assert probe.call_args.kwargs['request_headers'] == {}

    def test_safe_http_merges_custom_headers_last(self):
        sent = {}

        def fake_get(self, url, **kw):
            sent.update(kw['headers'])
            return MagicMock()

        with patch.object(safe_http, '_validate_for_tier'), patch.object(requests.Session, 'get', fake_get):
            safe_http.safe_get('https://llm.example/v1', safe_http.URLTrust.OPERATOR_CONFIGURED,
                               headers={'Authorization': 'Bearer k', 'X-B': 'b'},
                               custom_headers={'authorization': 'Bearer gw', 'X-A': 'a'})
        assert sent == {'X-B': 'b', 'authorization': 'Bearer gw', 'X-A': 'a'}

    def test_failover_probe_config_uses_its_own_set(self):
        _set('failover_llm_api_key', {'X-Fail': 'fail-value'})
        _set('openai_api_key', {'X-Primary': 'primary-value'})
        db = Database()
        db.set_setting('failover_llm_provider', 'openai-compatible', is_default=False)
        db.set_setting('failover_llm_base_url', 'https://fail.example/v1', is_default=False)
        import failover
        config = failover._capture_probe_context(db, 'llm:failover')['request_config']
        assert config['request_headers'] == {'X-Fail': 'fail-value'}


class TestCacheRebuild:
    def test_header_change_rebuilds_cached_client(self, client):
        _put(client, 'openai', {'headers': {'X-One': 'one-value'}})
        first = llm_client.get_client_for_provider('openai-compatible')
        assert llm_client.get_client_for_provider('openai-compatible') is first
        _put(client, 'openai', {'headers': {'X-Two': 'two-value'}})
        second = llm_client.get_client_for_provider('openai-compatible')
        assert second is not first
        assert second.request_headers == {'X-One': 'one-value', 'X-Two': 'two-value'}


class TestRedirects:
    @staticmethod
    def _rebuild(target, names):
        session = safe_http._RevalidatingSession(safe_http.URLTrust.OPERATOR_CONFIGURED, max_redirects=3)
        original = requests.Request('GET', 'https://api.provider.example/v1').prepare()
        response = MagicMock(request=original, url='https://api.provider.example/v1')
        response.headers = {}
        redirected = requests.Request('GET', target, headers={'X-Gw': 'gw-value', 'X-Keep': 'keep'}).prepare()
        token = safe_http._sensitive_headers.set(frozenset(n.lower() for n in names))
        try:
            with patch.object(safe_http, '_validate_for_tier'):
                session.rebuild_auth(redirected, response)
        finally:
            safe_http._sensitive_headers.reset(token)
        return redirected

    def test_cross_host_drops_custom_headers(self):
        r = self._rebuild('https://attacker.example/v1', ['X-GW'])
        assert 'X-Gw' not in r.headers and r.headers['X-Keep'] == 'keep'

    def test_same_host_keeps_custom_headers(self):
        assert self._rebuild('https://api.provider.example/v2', ['X-Gw']).headers['X-Gw'] == 'gw-value'

    @pytest.mark.parametrize('target', [
        'https://api.provider.example:8443/v1', 'http://api.provider.example/v1'])
    def test_same_host_other_origin_drops_headers(self, target):
        # An https to http hop is refused outright before headers matter.
        with patch.object(safe_http, '_reject_https_downgrade'):
            r = self._rebuild(target, ['X-GW'])
        assert 'X-Gw' not in r.headers

    def test_https_to_http_downgrade_is_refused(self):
        with pytest.raises(safe_http.SSRFError):
            self._rebuild('http://api.provider.example/v1', ['X-GW'])

    def test_explicit_default_port_is_the_same_origin(self):
        assert self._rebuild('https://api.provider.example:443/v2', ['X-GW']).headers['X-Gw'] == 'gw-value'

    def test_safe_get_scopes_names_per_request(self):
        seen = []

        def fake_get(self, url, **kw):
            seen.append(safe_http._sensitive_headers.get())
            return MagicMock()

        with patch.object(safe_http, '_validate_for_tier'), patch.object(requests.Session, 'get', fake_get):
            safe_http.safe_get('https://api.provider.example/v1', safe_http.URLTrust.OPERATOR_CONFIGURED,
                               custom_headers={'X-Gw': 'gw-value'})
            safe_http.safe_get('https://api.provider.example/v1', safe_http.URLTrust.OPERATOR_CONFIGURED)
        assert seen == [frozenset({'x-gw'}), frozenset()]
        assert safe_http._sensitive_headers.get() == frozenset()


class TestLogRedaction:
    def test_value_removed_from_log_text(self):
        rh.request_headers_for('openai_api_key')
        _set('openai_api_key', {'X-Gw': 'very-secret-gateway-value'})
        text = 'request failed for X-Gw: very-secret-gateway-value (retrying)'
        assert 'very-secret-gateway-value' not in redact_api_tokens(text)
        assert 'very-secret-gateway-value' not in redact_log_text(text)

    def test_resolver_registers_values_in_a_fresh_worker(self):
        _set('openai_api_key', {'X-Gw': 'another-secret-value-1'})
        import utils.http as uh
        uh._secret_values = frozenset()
        uh._secret_values_sorted = ()
        rh.request_headers_for('openai_api_key')
        assert 'another-secret-value-1' not in redact_log_text('boom another-secret-value-1')

    def test_short_values_are_not_redacted(self):
        _set('openai_api_key', {'X-Gw': 'ab'})
        assert redact_log_text('about to go') == 'about to go'


    def test_preview_failure_log_has_no_header_value_or_key(self, caplog):
        _set('openai_api_key', {'X-Gw': 'gateway-secret-value-9'})
        rh.request_headers_for('openai_api_key')
        boom = RuntimeError('refused X-Gw: gateway-secret-value-9')
        with patch.object(llm_client, '_build_client', side_effect=boom), caplog.at_level('DEBUG'):
            assert llm_client.create_client_for_provider(
                'openai-compatible', api_key_override='sk-live-abcdef123456') is None
        assert 'preview client' in caplog.text
        assert 'gateway-secret-value-9' not in caplog.text
        assert 'sk-live-abcdef123456' not in caplog.text

    def test_client_init_log_has_no_header_value_or_key(self, caplog):
        c = llm_client.OpenAICompatibleClient(
            base_url='https://user:pw@example.com/v1', api_key='sk-live-abcdef123456',
            request_headers={'X-Gw': 'gateway-secret-value-9'})
        with patch('openai.OpenAI'), caplog.at_level('DEBUG'):
            c._ensure_client()
        assert 'initialized' in caplog.text
        assert 'gateway-secret-value-9' not in caplog.text
        assert 'sk-live-abcdef123456' not in caplog.text
        assert 'user:pw' not in caplog.text


class TestConfigTransfer:
    def test_export_and_round_trip(self):
        db = Database()
        _set('openai_api_key', CF)
        exported = config_transfer.export_config(db, '1.0.0')
        text = exported['settings']['openai_request_headers']
        assert json.loads(text) == CF
        db.clear_secret('openai_request_headers')
        document = {**exported, 'settings': {'openai_request_headers': text}, 'feeds': []}
        preview = config_transfer.build_preview(db, document, 'global')
        config_transfer.apply_config(db, document, 'global', None, preview['previewToken'])
        assert rh.request_headers_for('openai_api_key') == CF
        assert db.get_setting('openai_request_headers').startswith('enc:v1:')

    @pytest.mark.parametrize('value', ['not json', '[]', '{"Host": "x"}', '{"X-A": ""}', '{"X-A": null}'])
    def test_import_rejects_invalid_sets(self, value):
        with pytest.raises(config_transfer.ConfigTransferError):
            config_transfer._validate_setting_value('openai_request_headers', value)

    def test_headers_dropped_when_endpoint_changes_without_them(self):
        db = Database()
        _set('whisper_api_key', {'X-W': 'w-value'})
        db.set_setting('whisper_api_base_url', 'http://transcriber:8001/v3', is_default=False)
        clears = config_transfer._credential_clears(db, {'whisper_api_base_url': 'http://elsewhere:8001/v3'})
        assert 'whisper_request_headers' in clears[0].stale
        same = config_transfer._credential_clears(db, {'whisper_api_base_url': 'http://transcriber:8001/v3'})
        assert same == []
        supplied = config_transfer._credential_clears(db, {
            'whisper_api_base_url': 'http://elsewhere:8001/v3', 'whisper_request_headers': '{"X-W": "new"}'})
        assert all('whisper_request_headers' not in c.stale for c in supplied)
