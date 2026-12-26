"""The no-key gates ask about the provider the pass is routed to, not the primary provider."""
from unittest.mock import MagicMock

import pytest

from tests.app_bootstrap import bootstrap
bootstrap('route_credential_gate_test_')

import llm_client
import run_context
from ad_detector import AdDetector
from chapters_generator import ChaptersGenerator
from config import PROVIDER_ANTHROPIC, PROVIDER_TYPESAFE

NO_KEY = 'No API key'


@pytest.fixture
def keys(monkeypatch):
    """Configured secrets by setting name; the environment holds none."""
    secrets = {}
    monkeypatch.setattr(llm_client, '_get_cached_secret', lambda name: secrets.get(name))
    for name in ('ANTHROPIC_API_KEY', 'OPENROUTER_API_KEY', 'OLLAMA_API_KEY',
                 'TYPESAFE_API_KEY', 'SYSTEMONE_API_KEY'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('OPENAI_API_KEY', '')
    monkeypatch.setattr(llm_client, 'get_effective_provider', lambda: PROVIDER_ANTHROPIC)
    return secrets


def _route(provider, slot):
    return {'provider_key': provider, 'configured_model': 'm', 'base_url': None,
            'credential_slot': slot}


@pytest.fixture
def run(request):
    ctx = run_context.begin('feed', 'ep', run_id='r-credential-gate')
    yield ctx
    run_context.end(ctx)


def _detect(detector):
    return detector.detect_ads([])


def _verify(detector):
    return detector.run_verification_detection([], 'p', 't', 'feed', 'ep')


@pytest.mark.parametrize('gate', [_detect, _verify], ids=['detection', 'verification'])
class TestDetectionGates:
    def test_primary_without_key_passes_when_routed_to_a_secondary_with_key(self, keys, run, gate):
        keys['secondary_provider_api_key'] = 'sk-secondary'
        run.set_route_snapshot({'detection': _route('openrouter', 'secondary'),
                                'verification': _route('openrouter', 'secondary')})
        assert gate(AdDetector()).get('error') != NO_KEY

    def test_primary_with_key_is_refused_when_routed_to_a_secondary_without_one(self, keys, run, gate):
        keys['anthropic_api_key'] = 'sk-primary'
        run.set_route_snapshot({'detection': _route('openrouter', 'secondary'),
                                'verification': _route('openrouter', 'secondary')})
        assert gate(AdDetector())['error'] == NO_KEY

    def test_refusal_flags_the_missing_credential(self, keys, run, gate):
        run.set_route_snapshot({'detection': _route('anthropic', 'primary'),
                                'verification': _route('anthropic', 'primary')})
        result = gate(AdDetector())
        assert result['credential_not_configured'] is True
        assert result['retryable'] is False

    def test_keyless_secondary_endpoint_passes(self, keys, run, gate):
        run.set_route_snapshot({'detection': _route('openai-compatible', 'secondary'),
                                'verification': _route('openai-compatible', 'secondary')})
        assert gate(AdDetector()).get('error') != NO_KEY

    def test_primary_anthropic_without_key_is_refused(self, keys, run, gate):
        run.set_route_snapshot({'detection': _route('anthropic', 'primary'),
                                'verification': _route('anthropic', 'primary')})
        assert gate(AdDetector())['error'] == NO_KEY

    def test_keyless_openai_compatible_with_empty_env_key_passes(self, keys, monkeypatch, gate):
        monkeypatch.setattr(llm_client, 'get_effective_provider', lambda: 'openai-compatible')
        assert gate(AdDetector()).get('error') != NO_KEY

    def test_typesafe_with_only_an_openai_key_is_refused(self, keys, monkeypatch, gate):
        monkeypatch.setattr(llm_client, 'get_effective_provider', lambda: PROVIDER_TYPESAFE)
        keys['openai_api_key'] = 'sk-openai'
        assert gate(AdDetector())['error'] == NO_KEY

    def test_explicit_api_key_override_wins(self, keys, gate):
        assert gate(AdDetector(api_key='sk-override')).get('error') != NO_KEY


class TestChaptersRoute:
    def test_secondary_route_resolves_a_client_without_a_primary_key(self, keys, run, monkeypatch):
        keys['secondary_provider_api_key'] = 'sk-secondary'
        calls = []
        monkeypatch.setattr(
            'llm_route.llm_client.get_client_for_provider',
            lambda provider_key, base_url=None, credential_slot='primary', force_new=False:
            calls.append((provider_key, credential_slot)) or MagicMock())
        run.set_route_snapshot({'chapters': _route('openrouter', 'secondary')})
        gen = ChaptersGenerator()
        gen._initialize_client()
        assert gen._llm_client is not None
        assert calls == [('openrouter', 'secondary')]


class TestProviderHasCredential:
    @pytest.mark.parametrize('provider, slot, secret, expected', [
        ('anthropic', 'primary', None, False),
        ('anthropic', 'primary', 'anthropic_api_key', True),
        ('openrouter', 'primary', None, False),
        ('openrouter', 'secondary', 'secondary_provider_api_key', True),
        ('typesafe', 'primary', None, False),
        ('typesafe', 'primary', 'openai_api_key', False),
        ('typesafe', 'primary', 'typesafe_api_key', True),
        ('openai-compatible', 'primary', None, True),
        ('ollama', 'secondary', None, True),
        ('systemone-compatible', 'primary', None, True),
        ('anthropic', 'secondary', 'anthropic_api_key', False),
        ('anthropic', 'failover', 'failover_llm_api_key', True),
    ])
    def test_matrix(self, keys, provider, slot, secret, expected):
        if secret:
            keys[secret] = 'k'
        assert llm_client.provider_has_credential(provider, slot) is expected

    def test_empty_openai_env_key_is_treated_as_unset(self, keys):
        assert llm_client.get_effective_openai_api_key() == 'not-needed'
