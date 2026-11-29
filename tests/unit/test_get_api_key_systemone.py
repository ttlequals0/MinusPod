"""System One routes gate detection on their own key when one is set.

The compose files pass OPENAI_API_KEY through even when it is unset, so it
arrives as an empty string and detection was skipped with "No API key" even
though SYSTEMONE_API_KEY or TYPESAFE_API_KEY was set.
"""
import pytest

import llm_client
from config import PROVIDER_SYSTEMONE_COMPATIBLE, PROVIDER_TYPESAFE


@pytest.fixture
def compose_env(monkeypatch):
    monkeypatch.setattr(llm_client, '_get_cached_secret', lambda _key: None)
    monkeypatch.setenv('OPENAI_API_KEY', '')
    monkeypatch.delenv('TYPESAFE_API_KEY', raising=False)
    monkeypatch.delenv('SYSTEMONE_API_KEY', raising=False)


def _use(monkeypatch, provider):
    monkeypatch.setattr(llm_client, 'get_effective_provider', lambda: provider)


@pytest.mark.parametrize('provider, env_name', [
    (PROVIDER_TYPESAFE, 'TYPESAFE_API_KEY'),
    (PROVIDER_SYSTEMONE_COMPATIBLE, 'SYSTEMONE_API_KEY'),
])
def test_systemone_key_is_used_when_openai_key_is_empty(monkeypatch, compose_env, provider, env_name):
    _use(monkeypatch, provider)
    monkeypatch.setenv(env_name, 'provider-key')
    assert llm_client.get_api_key() == 'provider-key'


@pytest.mark.parametrize('provider', [PROVIDER_TYPESAFE, PROVIDER_SYSTEMONE_COMPATIBLE])
def test_without_a_systemone_key_the_old_lookup_is_kept(monkeypatch, compose_env, provider):
    _use(monkeypatch, provider)
    assert llm_client.get_api_key() == 'not-needed'
    monkeypatch.setenv('OPENAI_API_KEY', 'sk-openai')
    assert llm_client.get_api_key() == 'sk-openai'
