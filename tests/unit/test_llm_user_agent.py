"""Every LLM and model catalog request identifies itself as MinusPod/<version>."""
from unittest.mock import MagicMock, patch

import pytest

import llm_client
import pricing_fetcher
import provider_probe
import rate_limit_hold
import update_checker
from config import (
    APP_USER_AGENT, PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OPENROUTER,
    PROVIDER_SYSTEMONE_COMPATIBLE,
)
from transcriber import remote
from utils.app_version import APP_VERSION, app_user_agent


def _sdk_user_agent(provider, base_url=None):
    with patch.object(llm_client, 'get_effective_base_url', return_value=base_url), \
         patch.object(llm_client, 'get_effective_openai_api_key', return_value='k'), \
         patch.object(llm_client, 'get_effective_openrouter_api_key', return_value='k'):
        client = llm_client._build_client(provider, base_url=base_url)
    client._ensure_client()
    return client._client.default_headers


def test_helper_is_app_name_and_version():
    assert app_user_agent() == f'MinusPod/{APP_VERSION}'


def test_openai_compatible_host_sends_the_app_user_agent():
    headers = _sdk_user_agent(PROVIDER_OPENAI_COMPATIBLE, 'http://localhost:8000/v1')
    assert headers['User-Agent'] == app_user_agent()


def test_opencode_host_user_agent_starts_with_the_app_name():
    headers = _sdk_user_agent(PROVIDER_OPENAI_COMPATIBLE, 'https://opencode.ai/zen/go/v1')
    assert headers['User-Agent'].startswith('MinusPod/')


def test_openrouter_keeps_its_attribution_headers():
    headers = _sdk_user_agent(PROVIDER_OPENROUTER)
    assert headers['User-Agent'].startswith('MinusPod/')
    assert headers['HTTP-Referer'] == llm_client.OPENROUTER_HTTP_REFERER
    assert headers['X-Title'] == llm_client.OPENROUTER_APP_TITLE


def test_anthropic_client_sends_the_app_user_agent():
    client = llm_client.AnthropicClient(api_key='k')
    client._ensure_client()
    assert client._client.default_headers['User-Agent'].startswith('MinusPod/')


def test_ollama_native_chat_and_tags_send_the_app_user_agent():
    client = llm_client.OllamaNativeClient(
        base_url='http://localhost:11434/v1', api_key='not-needed', ollama_num_ctx=4096)
    with patch('utils.safe_http.safe_post') as post:
        post.return_value.ok = True
        client._send_ollama_native_request({}, 5)
    assert post.call_args.kwargs['headers']['User-Agent'].startswith('MinusPod/')
    with patch('utils.safe_http.safe_get') as get:
        get.return_value.json.return_value = {'models': []}
        client._try_ollama_native_list()
    assert get.call_args.kwargs['headers']['User-Agent'].startswith('MinusPod/')


def test_systemone_model_discovery_sends_the_app_user_agent():
    client = llm_client.SystemOneClient(
        PROVIDER_SYSTEMONE_COMPATIBLE, base_url='https://example.test/v1', api_key='k')
    with patch.object(llm_client, 'safe_get') as get:
        get.return_value.json.return_value = {'data': []}
        client.list_models(bypass_cache=True)
    assert get.call_args.kwargs['headers']['User-Agent'].startswith('MinusPod/')


def test_models_probe_sends_the_app_user_agent():
    _, headers = provider_probe.models_request('http://localhost:8000/v1', 'k')
    assert headers['User-Agent'].startswith('MinusPod/')
    assert headers['Authorization'] == 'Bearer k'


@pytest.mark.parametrize('provider', ['anthropic', 'openrouter'])
def test_fixed_provider_probe_sends_the_app_user_agent(provider):
    with patch.object(provider_probe, 'safe_get') as get:
        get.return_value.status_code = 200
        get.return_value.iter_content.return_value = [b'{}']
        provider_probe.probe_fixed_endpoint(provider, 'k')
    headers = get.call_args.kwargs['headers']
    assert headers['User-Agent'].startswith('MinusPod/')
    assert headers['x-api-key' if provider == 'anthropic' else 'Authorization']


def test_pricing_catalog_fetch_sends_the_app_user_agent():
    resp = MagicMock()
    resp.iter_content.return_value = [b'[]']
    with patch.object(pricing_fetcher, 'safe_get', return_value=resp) as get:
        pricing_fetcher._fetch_capped_body('https://openrouter.ai/api/v1/models')
    assert get.call_args.kwargs['headers']['User-Agent'].startswith('MinusPod/')


def test_usage_status_read_sends_the_app_user_agent():
    with patch.object(rate_limit_hold, 'safe_get') as get:
        get.return_value.json.return_value = {}
        rate_limit_hold.read_usage_status('https://example.test/usage')
    assert get.call_args.kwargs['headers']['User-Agent'].startswith('MinusPod/')


def test_whisper_api_headers_send_the_app_user_agent():
    assert remote._bearer_headers('k') == {'User-Agent': app_user_agent(), 'Authorization': 'Bearer k'}
    assert remote._bearer_headers('') == {'User-Agent': app_user_agent()}


def test_update_check_uses_the_shared_user_agent():
    with patch.object(update_checker, 'get_capped', return_value=b'[]') as get:
        update_checker.fetch_releases()
    assert get.call_args.kwargs['headers']['User-Agent'] == app_user_agent()


def test_feed_fetch_user_agent_is_unchanged():
    from rss_parser import RSSParser
    resp = MagicMock()
    resp.status_code = 200
    resp.headers = {'Content-Type': 'application/rss+xml'}
    with patch('rss_parser.safe_get', return_value=resp) as get, \
         patch('rss_parser.read_response_capped', return_value=b'<rss/>'):
        RSSParser().fetch_feed('https://example.com/feed.xml')
    assert APP_USER_AGENT == 'PodcastAdRemover/1.0'
    assert get.call_args.kwargs['headers']['User-Agent'] == APP_USER_AGENT
