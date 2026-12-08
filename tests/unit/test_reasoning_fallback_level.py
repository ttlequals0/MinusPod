"""reasoning_fallback_level: registry, API, resolver and its effect on the fallback step."""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='reasoning-fallback-test-'))

import config
from api import get_database
from database.settings import AD_RESET_SETTING_KEYS, SETTINGS_REGISTRY
from utils import llm_call

KEY = 'reasoning_fallback_level'


def _authed(client):
    with client.session_transaction() as sess:
        sess['authenticated'] = True
    client.get('/api/v1/auth/status')


def _headers(client):
    for cookie in client._cookies.values():
        if cookie.key == 'minuspod_csrf':
            return {'X-CSRF-Token': cookie.value}
    return {}


def _put(client, payload):
    _authed(client)
    return client.put('/api/v1/settings/ad-detection', json=payload, headers=_headers(client))


@pytest.fixture(autouse=True)
def _restore():
    yield
    get_database().set_setting(KEY, 'auto', is_default=True)


def test_registry_spec():
    spec = SETTINGS_REGISTRY[KEY]
    assert spec.default == 'auto' and spec.seeded
    assert spec.payload_key == 'reasoningFallbackLevel'
    assert [v for v in ('auto', 'low', 'none', 'high', '') if spec.validator(v)] == ['auto', 'low', 'none']
    assert KEY in AD_RESET_SETTING_KEYS


@pytest.mark.usefixtures('no_feed_fetch')
def test_get_put_and_invalid_values(app_client):
    _authed(app_client)
    body = app_client.get('/api/v1/settings').get_json()
    assert body['reasoningFallbackLevel'] == {'value': 'auto', 'isDefault': True}
    assert body['defaults']['reasoningFallbackLevel'] == 'auto'
    assert _put(app_client, {'reasoningFallbackLevel': 'none'}).status_code == 200
    assert app_client.get('/api/v1/settings').get_json()['reasoningFallbackLevel'] == {
        'value': 'none', 'isDefault': False}
    for bad in ('high', 'medium', '', 5, ['low']):
        assert _put(app_client, {'reasoningFallbackLevel': bad}).status_code == 400, bad
    assert get_database().get_setting(KEY) == 'none'
    assert _put(app_client, {'reasoningFallbackLevel': 'low'}).status_code == 200
    assert get_database().get_setting(KEY) == 'low'
    assert _put(app_client, {'reasoningFallbackLevel': 'auto'}).status_code == 200
    assert app_client.get('/api/v1/settings').get_json()['reasoningFallbackLevel']['isDefault'] is True


@pytest.mark.parametrize('stored,expected', [
    ('none', 'none'), ('NONE', 'none'), ('low', 'low'), ('auto', 'auto'),
    ('high', 'auto'), ('bogus', 'auto'), ('', 'auto'), (None, 'auto'),
])
def test_resolver_defaults_and_ignores_invalid_stored_values(monkeypatch, stored, expected):
    monkeypatch.setattr('llm_client._get_cached_setting', lambda key: stored)
    assert config.resolve_reasoning_fallback_level() == expected


def _step(start, level, provider='openai-compatible', model='m'):
    kwargs = {'reasoning_effort': start}
    lowered = llm_call._apply_reasoning_fallback(
        kwargs, slug='t', episode_id='e', call_label='w', model=model,
        provider=provider, fallback_level=level)
    return lowered, kwargs['reasoning_effort']


@pytest.mark.parametrize('start,expected', [
    (None, 'low'), ('high', 'low'), ('low', 'none'), ('minimal', 'none'),
    ('none', 'none'), ('', ''),
])
@pytest.mark.parametrize('level,provider,model', [
    ('low', 'openai-compatible', 'm'),
    ('low', 'ollama', 'm'),
    ('auto', 'openai-compatible', 'm'),
    ('auto', 'openrouter', 'm'),
])
def test_low_stepping_modes(start, expected, level, provider, model):
    assert _step(start, level, provider, model) == (start not in ('none', ''), expected)


@pytest.mark.parametrize('level,provider', [
    ('auto', 'ollama'), ('none', 'ollama'), ('none', 'openai-compatible'),
    ('none', 'openrouter'), ('none', 'anthropic'),
])
@pytest.mark.parametrize('start', [None, 'high', 'medium', 'low'])
def test_direct_none_modes(start, level, provider):
    assert _step(start, level, provider) == (True, 'none')


def test_auto_on_anthropic_budget_model_goes_straight_to_none():
    assert _step(2048, 'auto', 'anthropic', 'claude-3-7-sonnet') == (True, 'none')


@pytest.mark.parametrize('level', ['auto', 'low', 'none'])
def test_adaptive_anthropic_floor_ignores_the_setting(level):
    assert _step(None, level, 'anthropic', 'claude-sonnet-5-5') == (True, 'low')
    assert _step('high', level, 'anthropic', 'claude-sonnet-5-5') == (True, 'low')
    assert _step('low', level, 'anthropic', 'claude-sonnet-5-5') == (False, 'low')


def test_auto_resolves_per_provider_across_a_failover():
    kwargs = {'reasoning_effort': 'high'}
    primary = llm_call._apply_reasoning_fallback(
        kwargs, slug='t', episode_id='e', call_label='w', model='m',
        provider='openai-compatible', fallback_level='auto')
    assert (primary, kwargs['reasoning_effort']) == (True, 'low')
    kwargs = {'reasoning_effort': 'high'}
    standby = llm_call._apply_reasoning_fallback(
        kwargs, slug='t', episode_id='e', call_label='w', model='m',
        provider='ollama', fallback_level='auto')
    assert (standby, kwargs['reasoning_effort']) == (True, 'none')
