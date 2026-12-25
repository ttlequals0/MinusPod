"""Models probes on an OpenRouter base URL also validate the key (OpenRouter serves /models unauthenticated)."""
import json
from unittest.mock import MagicMock, patch

import pytest
import requests as requests_lib

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('or_key_check_test_', passphrase='or-key-check-test-pass')

from main_app import app  # noqa: E402
from llm_client import invalidate_provider_cache  # noqa: E402
from provider_probe import probe_models_endpoint, probe_systemone_connection  # noqa: E402

KEY_URL = 'https://openrouter.ai/api/v1/key'
OR_BASE = 'https://openrouter.ai/api/v1'


def _response(status, json_body=None):
    body = json.dumps(json_body if json_body is not None else {}).encode()
    r = MagicMock()
    r.status_code = status
    r.iter_content = lambda chunk_size: iter([body])
    return r


def _fake_get(key_reply):
    """safe_get fake: models answers 200, the key endpoint answers key_reply (response or exception)."""
    calls = []

    def fake(url, **kwargs):
        calls.append((url, kwargs))
        if url == KEY_URL:
            if isinstance(key_reply, Exception):
                raise key_reply
            return key_reply
        return _response(200, {'data': []})
    fake.calls = calls
    return fake


def _key_calls(fake):
    return [c for c in fake.calls if c[0] == KEY_URL]


def _probe_models(base, key):
    return probe_models_endpoint(base, key)


def _probe_s1(base, key):
    return probe_systemone_connection('systemone-compatible', base, key)


@pytest.fixture
def client(temp_db):
    invalidate_provider_cache()
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _run_test_route(client, temp_db, base, key, key_reply):
    if base is not None:
        temp_db.set_setting('openai_base_url', base)
    if key:
        temp_db.set_secret('openai_api_key', key)
    invalidate_provider_cache()
    fake = _fake_get(key_reply)
    with patch('api.providers.safe_get', side_effect=fake), \
            patch('provider_probe.safe_get', side_effect=fake):
        body = client.post('/api/v1/settings/providers/openai/test').get_json()
    return body, fake


def _call(site, client, temp_db, base, key, key_reply):
    """Run one call site; return (ok, text, fake)."""
    if site == 'test-route':
        body, fake = _run_test_route(client, temp_db, base, key, key_reply)
        return body['ok'], body.get('error', ''), fake
    fake = _fake_get(key_reply)
    fn = _probe_models if site == 'models' else _probe_s1
    with patch('provider_probe.safe_get', side_effect=fake):
        result = fn(base, key)
    assert result.get('reachable', True) is True
    return result['ok'], result.get('detail', ''), fake


def _assert_unchecked_note(site, text):
    """The /test route has no success text to carry the note, so it stays plain."""
    if site == 'test-route':
        assert text == ''
    else:
        assert text.endswith(' The key could not be checked.')


SITES = ['models', 'systemone', 'test-route']
VALID = {'data': {'label': 'test-key', 'usage': 0}}


@pytest.mark.parametrize('site', SITES)
class TestOpenRouterKeyCheck:
    def test_rejected_key_is_not_ok(self, site, client, temp_db):
        ok, text, fake = _call(site, client, temp_db, OR_BASE, 'sk-test', _response(401))
        assert ok is False
        assert 'rejected the saved key (HTTP 401)' in text
        assert len(_key_calls(fake)) == 1
        assert _key_calls(fake)[0][1]['headers']['Authorization'] == 'Bearer sk-test'

    def test_valid_key_is_ok(self, site, client, temp_db):
        ok, _, fake = _call(site, client, temp_db, OR_BASE + '/', 'sk-test',
                            _response(200, VALID))
        assert ok is True
        assert len(_key_calls(fake)) == 1

    def test_key_check_timeout_keeps_a_successful_probe_ok(self, site, client, temp_db):
        ok, text, _ = _call(site, client, temp_db, OR_BASE, 'sk-test', requests_lib.ReadTimeout())
        assert ok is True
        _assert_unchecked_note(site, text)

    def test_key_check_5xx_keeps_a_successful_probe_ok(self, site, client, temp_db):
        ok, text, _ = _call(site, client, temp_db, OR_BASE, 'sk-test', _response(503))
        assert ok is True
        _assert_unchecked_note(site, text)

    def test_no_key_skips_key_check(self, site, client, temp_db):
        _, _, fake = _call(site, client, temp_db, OR_BASE, '', _response(401))
        assert _key_calls(fake) == []

    @pytest.mark.parametrize('base', [
        'https://api.example.com/v1',
        'https://openrouter.ai.example.com/api/v1',
        'https://notopenrouter.ai/api/v1',
    ])
    def test_other_hosts_never_request_key_endpoint(self, site, client, temp_db, base):
        ok, _, fake = _call(site, client, temp_db, base, 'sk-test', _response(401))
        assert ok is True
        assert _key_calls(fake) == []


def test_subdomain_host_is_checked():
    fake = _fake_get(_response(401))
    with patch('provider_probe.safe_get', side_effect=fake):
        result = probe_models_endpoint('https://eu.openrouter.ai/api/v1', 'sk-test')
    assert result['ok'] is False
    assert len(_key_calls(fake)) == 1
