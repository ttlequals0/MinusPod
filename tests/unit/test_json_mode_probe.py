"""Tests for JSON-mode rejection detection and runtime self-correction."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from tests.app_bootstrap import bootstrap
bootstrap('json_mode_probe_test_')

import llm_client
from llm_client import (
    _rejects_json_mode,
    _JSON_FORMAT_SETTING_KEY, _JSON_SCHEMA_SETTING_KEY,
)


def _clear_probe_state():
    """Drop persisted per-model probe answers between tests."""
    from database import Database
    db = Database()
    for key in (_JSON_FORMAT_SETTING_KEY, _JSON_SCHEMA_SETTING_KEY):
        db.clear_setting(key)
    llm_client.invalidate_provider_cache()


def test_novita_wording_detected():
    assert _rejects_json_mode(
        "Error code: 400 - model X does not support feature: structured-outputs")


def test_classic_wording_detected():
    assert _rejects_json_mode("400 response_format is not supported")


def test_unrelated_400_not_detected():
    assert not _rejects_json_mode("400 max_tokens is too large")


def _make_client():
    from llm_client import OpenAICompatibleClient
    client = OpenAICompatibleClient(
        base_url='http://localhost:8000/v1',
        api_key='test-key',
        default_model='test-model'
    )
    client._token_param_cache.clear()
    client._client = MagicMock()
    return client


def _bad_request_error(message):
    from openai import BadRequestError
    error_body = {'error': {'message': message}}
    return BadRequestError(
        message=message,
        response=MagicMock(status_code=400, json=lambda: error_body,
                            headers={}, text=""),
        body=error_body,
    )


def _mock_response(text="ok"):
    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message.content = text
    mock_response.usage = MagicMock(prompt_tokens=10, completion_tokens=5)
    mock_response.model = "test-model"
    return mock_response


class TestRuntimeJsonModeFallback:
    def setup_method(self):
        _clear_probe_state()

    teardown_method = setup_method

    def test_retries_once_and_disables_response_format(self):
        client = _make_client()
        client._token_param_cache['test-model'] = 'max_completion_tokens'
        error = _bad_request_error(
            "Error code: 400 - model X does not support feature: structured-outputs")
        client._client.chat.completions.create.side_effect = [error, _mock_response("recovered")]

        result = client.messages_create(
            model="test-model", max_tokens=100, system="test system",
            messages=[{"role": "user", "content": "hi"}],
            response_format={"type": "json_object"},
        )

        assert result.content == "recovered"
        assert client._get_json_format_supported('test-model') is False
        assert client._client.chat.completions.create.call_count == 2
        second_kwargs = client._client.chat.completions.create.call_args_list[1][1]
        assert 'response_format' not in second_kwargs
        injected = second_kwargs['messages'][0]['content']
        assert injected.count('<output_format>') == 1

    def test_unrelated_400_unprobed_endpoint_retry_fails_reraises_original(self):
        """Unprobed endpoint (flag None): the unrecognized wording still triggers
        a speculative retry, but when that retry fails with the same 400 the
        original error must propagate and nothing gets persisted."""
        client = _make_client()
        client._token_param_cache['test-model'] = 'max_completion_tokens'
        error = _bad_request_error("400 max_tokens is too large")
        client._client.chat.completions.create.side_effect = [error, error]
        client._record_format_support = MagicMock()

        try:
            client.messages_create(
                model="test-model", max_tokens=100, system="test system",
                messages=[{"role": "user", "content": "hi"}],
                response_format={"type": "json_object"},
            )
            assert False, "expected BadRequestError to propagate"
        except Exception as e:
            assert "max_tokens is too large" in str(e)
        assert client._client.chat.completions.create.call_count == 2
        assert client._get_json_format_supported('test-model') is None
        client._record_format_support.assert_not_called()

    def test_unknown_phrasing_unprobed_endpoint_retry_succeeds_persists(self):
        """Unrecognized wording, unprobed endpoint: speculative retry succeeds,
        so the fallback is confirmed and persisted."""
        client = _make_client()
        client._token_param_cache['test-model'] = 'max_completion_tokens'
        error = _bad_request_error("400 output schema mode is not available for this model")
        client._client.chat.completions.create.side_effect = [error, _mock_response("recovered")]
        client._record_format_support = MagicMock()

        result = client.messages_create(
            model="test-model", max_tokens=100, system="test system",
            messages=[{"role": "user", "content": "hi"}],
            response_format={"type": "json_object"},
        )

        assert result.content == "recovered"
        assert client._get_json_format_supported('test-model') is False
        client._record_format_support.assert_called_once()
        assert client._client.chat.completions.create.call_count == 2
        second_kwargs = client._client.chat.completions.create.call_args_list[1][1]
        assert 'response_format' not in second_kwargs
        injected = second_kwargs['messages'][0]['content']
        assert injected.count('<output_format>') == 1

    def test_non_bad_request_retry_failure_reverts_flag_and_reraises_original(self):
        """Speculative retry raising a non-BadRequestError (rate limit, timeout,
        etc.) must still revert the flag and surface the original 400."""
        import httpx
        from openai import RateLimitError
        client = _make_client()
        client._token_param_cache['test-model'] = 'max_completion_tokens'
        original_error = _bad_request_error("400 output schema mode is not available for this model")
        request = httpx.Request("POST", "https://example.com/v1/chat/completions")
        rate_limit_error = RateLimitError(
            "Error code: 429 - Rate limit reached",
            response=httpx.Response(429, request=request),
            body={"error": {"message": "Rate limit reached"}},
        )
        client._client.chat.completions.create.side_effect = [original_error, rate_limit_error]
        client._record_format_support = MagicMock()

        try:
            client.messages_create(
                model="test-model", max_tokens=100, system="test system",
                messages=[{"role": "user", "content": "hi"}],
                response_format={"type": "json_object"},
            )
            assert False, "expected the original BadRequestError to propagate"
        except RateLimitError:
            assert False, "the retry's exception must not replace the original"
        except Exception as e:
            assert "output schema mode is not available" in str(e)
        assert client._client.chat.completions.create.call_count == 2
        assert client._get_json_format_supported('test-model') is None
        client._record_format_support.assert_not_called()

    def test_token_param_fallback_not_shadowed_for_uncached_model(self):
        """Uncached model: a token-param 400 must still reach
        _call_with_token_param_fallback rather than the json-mode handler."""
        client = _make_client()
        error = _bad_request_error("Unsupported parameter: 'max_tokens'")
        client._client.chat.completions.create.side_effect = [error, _mock_response("ok")]

        result = client.messages_create(
            model="test-model", max_tokens=100, system="test system",
            messages=[{"role": "user", "content": "hi"}],
        )

        assert result.content == "ok"
        assert client._token_param_cache['test-model'] == 'max_completion_tokens'
        second_kwargs = client._client.chat.completions.create.call_args_list[1][1]
        assert 'max_completion_tokens' in second_kwargs


class TestVerifyProbesConfiguredModels:
    """verify_connection() asks the models the pipeline uses, not the first one the endpoint lists (#1354)."""

    def setup_method(self):
        _clear_probe_state()
        llm_client.reset_schema_probe_memo()
        self._set_stage_models()

    teardown_method = setup_method

    @staticmethod
    def _set_stage_models(**models):
        from database import Database
        from llm_capabilities import STAGE_MODEL_SETTING_KEYS
        db = Database()
        for key in STAGE_MODEL_SETTING_KEYS:
            if key in models:
                db.set_setting(key, models[key])
            else:
                db.clear_setting(key)
        llm_client.invalidate_provider_cache()

    @staticmethod
    def _verify(client, listing_fails=False):
        listed = [SimpleNamespace(id='tts-model'), SimpleNamespace(id='chat-model')]
        if listing_fails:
            client._client.models.list.side_effect = RuntimeError('no /v1/models')
            client._try_ollama_native_list = lambda: listed
        else:
            client._client.models.list.return_value = SimpleNamespace(data=listed)
        assert client.verify_connection() is True
        return [call.kwargs['model'] for call in client._client.chat.completions.create.call_args_list]

    @pytest.mark.parametrize('listing_fails', [False, True])
    def test_each_configured_model_is_probed_once(self, listing_fails):
        self._set_stage_models(claude_model='chat-model', verification_model='chat-model',
                               chapters_model='small-model')
        client = _make_client()

        assert self._verify(client, listing_fails) == ['chat-model', 'small-model']
        assert client._get_json_format_supported('chat-model') is True
        assert client._get_json_format_supported('tts-model') is None

    def test_first_listed_model_is_probed_without_configured_models(self):
        assert self._verify(_make_client()) == ['tts-model']

    def test_inconclusive_probe_is_not_repeated(self):
        self._set_stage_models(claude_model='chat-model')
        for expected in (['chat-model'], []):
            client = _make_client()
            client._client.chat.completions.create.side_effect = _bad_request_error("400 bad request")
            assert self._verify(client) == expected
