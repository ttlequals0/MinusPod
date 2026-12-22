"""Tests for llm_capabilities: per-pass fallback flag, defaults, provider translation."""
import pytest

import llm_capabilities
from llm_capabilities import (
    PASS_AD_DETECTION_1,
    PASS_AD_DETECTION_2,
    PASS_CHAPTER_GENERATION,
    PASS_REVIEWER_1,
    PASS_REVIEWER_2,
    clear_fallback,
    get_pass_defaults,
    anthropic_model_allows_disabled_thinking,
    anthropic_model_requires_adaptive_thinking,
    anthropic_model_supports_forced_tools,
    is_fallback_eligible_error,
    is_fallback_set,
    is_temperature_rejection_error,
    mark_model_omits_temperature,
    set_fallback,
    supports_json_schema,
    systemone_supported_phases,
    translate_reasoning_effort,
)


def test_systemone_phase_support_uses_only_explicit_provider_and_model_ids():
    supported = frozenset({'detection', 'verification'})
    assert systemone_supported_phases('typesafe', 'custom-model') == supported
    assert systemone_supported_phases('openai-compatible', 'JEV-PREVIEW') == supported
    assert systemone_supported_phases('openai-compatible', 'custom-jev-model') is None


@pytest.fixture(autouse=True)
def _reset_fallback_state():
    with llm_capabilities._fallback_lock:
        llm_capabilities._fallback_state.clear()
    with llm_capabilities._learned_no_temperature_lock:
        llm_capabilities._learned_no_temperature_models.clear()


class TestFallbackFlag:
    def test_default_is_unset(self):
        assert is_fallback_set("ep1", PASS_AD_DETECTION_1) is False

    def test_set_and_check(self):
        set_fallback("ep1", PASS_AD_DETECTION_1)
        assert is_fallback_set("ep1", PASS_AD_DETECTION_1) is True

    def test_clear_clears_only_named_pass(self):
        set_fallback("ep1", PASS_AD_DETECTION_1)
        set_fallback("ep1", PASS_REVIEWER_1)
        clear_fallback("ep1", PASS_AD_DETECTION_1)
        assert is_fallback_set("ep1", PASS_AD_DETECTION_1) is False
        assert is_fallback_set("ep1", PASS_REVIEWER_1) is True

    def test_episode_scoping(self):
        set_fallback("ep1", PASS_AD_DETECTION_1)
        assert is_fallback_set("ep1", PASS_AD_DETECTION_1) is True
        assert is_fallback_set("ep2", PASS_AD_DETECTION_1) is False

    def test_clear_unset_is_noop(self):
        clear_fallback("ep1", PASS_AD_DETECTION_1)
        assert is_fallback_set("ep1", PASS_AD_DETECTION_1) is False

    def test_episode_id_coerced_to_str(self):
        set_fallback(42, PASS_AD_DETECTION_1)
        assert is_fallback_set(42, PASS_AD_DETECTION_1) is True
        assert is_fallback_set("42", PASS_AD_DETECTION_1) is True


class TestPassDefaults:
    def test_detection_pass1(self):
        d = get_pass_defaults(PASS_AD_DETECTION_1)
        assert d.temperature == 0.0
        assert d.max_tokens == 4096

    def test_detection_pass2_matches_pass1(self):
        # Verification reused AD_DETECTION_MAX_TOKENS in the old code; preserve.
        d = get_pass_defaults(PASS_AD_DETECTION_2)
        assert d.max_tokens == 4096

    def test_reviewer_passes_share_defaults(self):
        assert get_pass_defaults(PASS_REVIEWER_1) == get_pass_defaults(PASS_REVIEWER_2)
        assert get_pass_defaults(PASS_REVIEWER_1).max_tokens == 4096

    def test_chapters(self):
        d = get_pass_defaults(PASS_CHAPTER_GENERATION)
        assert d.temperature == 0.1
        assert d.max_tokens == 300

    def test_unknown_pass_raises(self):
        with pytest.raises(ValueError):
            get_pass_defaults("not_a_real_pass")


class TestTranslateReasoningEffort:
    def test_none_returns_empty(self):
        assert translate_reasoning_effort("anthropic", None) == {}
        assert translate_reasoning_effort("openrouter", None) == {}
        assert translate_reasoning_effort("ollama", None) == {}

    def test_anthropic_int_emits_thinking_block(self):
        assert translate_reasoning_effort("anthropic", 8192) == {
            "thinking": {"type": "enabled", "budget_tokens": 8192}
        }

    def test_anthropic_string_silently_drops(self):
        assert translate_reasoning_effort("anthropic", "high") == {}

    def test_openai_compatible_string(self):
        assert translate_reasoning_effort("openai-compatible", "low") == {
            "reasoning_effort": "low"
        }

    def test_openrouter_string(self):
        assert translate_reasoning_effort("openrouter", "medium") == {
            "extra_body": {"reasoning": {"effort": "medium"}}
        }

    def test_ollama_none_string_disables_thinking(self):
        assert translate_reasoning_effort("ollama", "none") == {
            "reasoning_effort": "none"
        }

    @pytest.mark.parametrize("level", ["low", "medium", "high"])
    def test_ollama_preserves_reasoning_level(self, level):
        assert translate_reasoning_effort("ollama", level) == {
            "reasoning_effort": level
        }

    def test_unknown_level_drops(self):
        assert translate_reasoning_effort("openrouter", "extreme") == {}

    def test_case_insensitive(self):
        assert translate_reasoning_effort("ANTHROPIC", 1024) == {
            "thinking": {"type": "enabled", "budget_tokens": 1024}
        }
        assert translate_reasoning_effort("Openrouter", "HIGH") == {
            "extra_body": {"reasoning": {"effort": "high"}}
        }

    def test_adaptive_only_models_use_effort_and_ignore_budgets(self):
        assert anthropic_model_requires_adaptive_thinking(
            "anthropic/claude-sonnet-5-5-20250929")
        assert translate_reasoning_effort(
            "anthropic", 8192, "claude-sonnet-5-5") == {}
        assert translate_reasoning_effort(
            "anthropic", "HIGH", "claude-sonnet-5-5") == {
                "thinking": {"type": "adaptive"},
                "output_config": {"effort": "high"},
            }
        assert translate_reasoning_effort(
            "anthropic", None, "claude-opus-5-5") == {}

    def test_adaptive_optional_disabled_and_model_boundaries(self):
        assert translate_reasoning_effort(
            "anthropic", "none", "claude-opus-5") == {
                "thinking": {"type": "disabled"}}
        assert translate_reasoning_effort(
            "anthropic", "none", "claude-sonnet-5-5") == {
                "thinking": {"type": "adaptive"},
                "output_config": {"effort": "low"},
            }
        assert translate_reasoning_effort(
            "anthropic", None, "claude-opus-5") == {}
        assert translate_reasoning_effort(
            "anthropic", "none", "claude-sonnet-5") == {
                "thinking": {"type": "disabled"}}
        assert not anthropic_model_requires_adaptive_thinking("claude-opus-4-6")
        assert anthropic_model_requires_adaptive_thinking("claude-opus-4-7")
        assert anthropic_model_requires_adaptive_thinking("claude-opus-5-5")
        assert not anthropic_model_requires_adaptive_thinking("claude-opus-5-50")

    def test_forced_tool_capability_is_model_specific(self):
        assert not anthropic_model_supports_forced_tools("claude-sonnet-5-5")
        assert not anthropic_model_supports_forced_tools("claude-mythos-5-1")
        assert anthropic_model_supports_forced_tools("claude-haiku-5-5")
        assert anthropic_model_supports_forced_tools("claude-opus-5")


class _StatusError(Exception):
    def __init__(self, status_code, message="max_tokens is invalid"):
        super().__init__(message)
        self.status_code = status_code


class _ResponseError(Exception):
    """Some SDKs put status_code on .response, not on the exception."""
    def __init__(self, status_code, message="temperature is unsupported"):
        super().__init__(message)
        self.response = type("R", (), {"status_code": status_code})()


class TestErrorClassifier:
    @pytest.mark.parametrize("status", [400, 422])
    def test_4xx_non_rate_limit_is_eligible(self, status):
        assert is_fallback_eligible_error(_StatusError(status)) is True

    @pytest.mark.parametrize("status", [401, 403, 404])
    def test_auth_and_not_found_are_not_eligible(self, status):
        # 401/403 (auth) and 404 (model/resource not-found) are not tunable
        # rejections; retrying with defaults fails identically.
        assert is_fallback_eligible_error(_StatusError(status)) is False

    def test_429_is_not_eligible(self):
        assert is_fallback_eligible_error(_StatusError(429)) is False
        assert is_fallback_eligible_error(_StatusError('429')) is False

    @pytest.mark.parametrize('status', [408, 409, 425])
    def test_transient_4xx_is_not_eligible(self, status):
        error = _StatusError(status, 'max_tokens is temporarily unavailable')
        assert is_fallback_eligible_error(error) is False

    @pytest.mark.parametrize("status", [500, 502, 503, 504, 529])
    def test_5xx_is_not_eligible(self, status):
        assert is_fallback_eligible_error(_StatusError(status)) is False

    def test_unknown_status_is_not_eligible(self):
        assert is_fallback_eligible_error(Exception("network blip")) is False

    def test_unrelated_422_is_not_eligible(self):
        error = _StatusError(422, "System policy exceeds configured size limit")
        assert is_fallback_eligible_error(error) is False

    def test_status_on_response_attribute(self):
        assert is_fallback_eligible_error(_ResponseError(400)) is True
        assert is_fallback_eligible_error(_ResponseError(429)) is False
        assert is_fallback_eligible_error(_ResponseError(503)) is False


class TestModelOmitsTemperature:
    """Anthropic's adaptive-thinking models reject the temperature parameter (#530)."""

    @pytest.mark.parametrize("model", [
        "claude-sonnet-5",
        "claude-fable-5",
        "claude-mythos-5",
        "claude-opus-4-7",
        "claude-opus-4-8",
        "claude-opus-5",
        "claude-haiku-5-5",
        "anthropic/claude-opus-5",
        "anthropic/claude-sonnet-5",
        "claude-opus-4-8-20260101",
    ])
    def test_new_models_omit_temperature(self, model):
        assert llm_capabilities.model_omits_temperature(model) is True

    @pytest.mark.parametrize("model", [
        "claude-opus-4-6",
        "claude-sonnet-4-6",
        "claude-sonnet-4-5",
        "claude-haiku-4-5",
        "claude-opus-4-5",
        "gpt-4o",
        "openai/gpt-5",
        # A token must not match as a prefix of a longer version number.
        "claude-opus-4-70",
        "claude-sonnet-50",
        "claude-opus-50",
    ])
    def test_older_and_other_models_keep_temperature(self, model):
        assert llm_capabilities.model_omits_temperature(model) is False

    @pytest.mark.parametrize("model", [None, ""])
    def test_empty_model_keeps_temperature(self, model):
        assert llm_capabilities.model_omits_temperature(model) is False


class TestMarkModelOmitsTemperature:
    """Self-healing per-process memo for models not in the static list (#530)."""

    def test_unknown_model_defaults_to_keeping_temperature(self):
        assert llm_capabilities.model_omits_temperature("claude-unreleased-9") is False

    def test_marking_makes_model_omit_temperature(self):
        mark_model_omits_temperature("claude-unreleased-9")
        assert llm_capabilities.model_omits_temperature("claude-unreleased-9") is True

    def test_marking_is_case_insensitive(self):
        mark_model_omits_temperature("Claude-Unreleased-9")
        assert llm_capabilities.model_omits_temperature("claude-unreleased-9") is True

    def test_marking_empty_model_is_a_noop(self):
        mark_model_omits_temperature("")
        mark_model_omits_temperature(None)
        assert llm_capabilities.model_omits_temperature("") is False


class TestIsTemperatureRejectionError:
    def test_matches_deprecated_temperature_message(self):
        err = _StatusError(400)
        err.args = ("Error code: 400 ... '`temperature` is deprecated for this model.'",)
        assert is_temperature_rejection_error(err) is True

    def test_matches_extra_inputs_not_permitted_for_temperature(self):
        err = _StatusError(400)
        err.args = ("Error code: 400 - {'type': 'error', 'error': {'type': 'invalid_request_error', 'message': 'temperature: Extra inputs are not permitted'}}",)
        assert is_temperature_rejection_error(err) is True

    @pytest.mark.parametrize("message", [
        "messages.0.name: Extra inputs are not permitted",
        "top_p: Extra inputs are not permitted; temperature: must be between 0 and 1",
    ])
    def test_ignores_extra_inputs_not_permitted_for_other_field(self, message):
        err = _StatusError(400)
        err.args = (f"Error code: 400 - {{'type': 'error', 'error': {{'type': 'invalid_request_error', 'message': '{message}'}}}}",)
        assert is_temperature_rejection_error(err) is False

    @pytest.mark.parametrize("phrase", [
        "temperature is deprecated for this model",
        "temperature is unsupported on this model",
        "temperature is not supported for this model",
    ])
    def test_matches_marker_phrases(self, phrase):
        err = _StatusError(400)
        err.args = (phrase,)
        assert is_temperature_rejection_error(err) is True

    def test_non_temperature_400_is_not_a_match(self):
        err = _StatusError(400)
        err.args = ("max_tokens too large",)
        assert is_temperature_rejection_error(err) is False

    def test_temperature_mentioned_without_rejection_marker_is_not_a_match(self):
        err = _StatusError(400)
        err.args = ("temperature must be between 0 and 1",)
        assert is_temperature_rejection_error(err) is False

    @pytest.mark.parametrize("status", [401, 403, 404, 429, 500])
    def test_non_400_status_is_not_a_match(self, status):
        err = _StatusError(status)
        err.args = ("`temperature` is deprecated for this model.",)
        assert is_temperature_rejection_error(err) is False

    def test_status_on_response_attribute(self):
        err = _ResponseError(400)
        err.args = ("`temperature` is deprecated for this model.",)
        assert is_temperature_rejection_error(err) is True


class TestSupportsJsonSchema:
    def test_anthropic_supported(self):
        assert supports_json_schema("anthropic") is True

    def test_case_insensitive(self):
        assert supports_json_schema("Anthropic") is True

    @pytest.mark.parametrize("provider", [
        "openrouter", "openai-compatible", "ollama", "unknown-provider",
    ])
    def test_unverified_providers_unsupported(self, provider):
        assert supports_json_schema(provider) is False

    @pytest.mark.parametrize("provider", [None, ""])
    def test_empty_provider_unsupported(self, provider):
        assert supports_json_schema(provider) is False


@pytest.mark.parametrize("model", ["claude-opus-5-6", "claude-sonnet-5-6"])
def test_56_models_are_adaptive_only_without_forced_tools(model):
    assert anthropic_model_requires_adaptive_thinking(model)
    assert not anthropic_model_allows_disabled_thinking(model)
    assert not anthropic_model_supports_forced_tools(model)
