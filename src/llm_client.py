"""LLM Client Abstraction for MinusPod

Backends: anthropic (direct API, default), openrouter (200+ models via one key), openai-compatible
(Claude Code wrapper, Ollama, etc.).

Environment variables: LLM_PROVIDER ("anthropic" default, "openrouter" or "openai-compatible");
ANTHROPIC_API_KEY; OPENROUTER_API_KEY; OPENAI_BASE_URL (default http://localhost:8000/v1);
OPENAI_API_KEY (default "not-needed").
"""

import copy
import json
import logging
import os
import re
import socket
import threading
import time
import uuid
from contextlib import contextmanager
from urllib.parse import urlparse
from types import SimpleNamespace
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Union

import run_context

import requests
import httpx

from utils.circuit_breaker import CircuitBreaker, CircuitBreakerOpen
from context_limits import CHARS_PER_TOKEN, ContextOverflowError
from utils.rate_limit import (
    parse_retry_after, parse_groq_rate_limit_body, parse_upstream_reset,
    parse_google_retry_delay, parse_google_daily_quota,
)
from utils.app_version import app_user_agent
from utils.errors import TranscriptionRejectedError
from request_headers import merge_request_headers, request_headers_for
from utils.http import redact_exc, safe_url_for_log
from utils.log_format import log_chunked
from utils.safe_http import URLTrust, safe_get
from utils.ttl_cache import TTLCache

from config import (
    HTTP_MAX_REDIRECTS_API,
    HTTP_TIMEOUT_API,
    LLM_RETRY_MAX_RETRIES,
    LLM_RETRY_MAX_RETRIES_LOCAL,
    DEFAULT_OPENAI_BASE_URL,
    OPENROUTER_BASE_URL,
    OPENROUTER_HTTP_REFERER,
    OPENROUTER_APP_TITLE,
    PROVIDER_ANTHROPIC,
    PROVIDER_OPENROUTER,
    PROVIDER_OLLAMA,
    PROVIDER_OPENAI_COMPATIBLE,
    PROVIDER_TYPESAFE,
    PROVIDER_SYSTEMONE_COMPATIBLE,
    PROVIDER_NONE,
    SYSTEMONE_PROVIDERS,
    TYPESAFE_BASE_URL,
    TYPESAFE_SYSTEMONE_URL,
    PROVIDERS_NON_ANTHROPIC,
    coerce_bool_setting,
    get_stage_tunable,
    ModelNotConfiguredError,
)
from llm_capabilities import (
    classify_reasoning_rejection,
    anthropic_model_supports_forced_tools,
    get_pass_defaults,
    is_fallback_eligible_error,
    is_fallback_set,
    is_temperature_rejection_error,
    mark_model_omits_temperature,
    model_omits_temperature,
    set_fallback,
    translate_reasoning_effort,
)
import database
from llm_timeout import get_llm_timeout_from_snapshot
from systemone.admission import operation_admission
from systemone.settings import get_systemone_settings
from systemone import transport as systemone_transport
from systemone.client import response_payload
from systemone.adapter import run_chat_completion
from systemone.protocol import GUIDANCE as SYSTEMONE_GUIDANCE, jev_ask
from sponsor_service import SponsorService
from brand_matchers import normalize_aliases

logger = logging.getLogger(__name__)
io_logger = logging.getLogger('podcast.llm_io')

# Shared JSON format instruction injected into the system prompt when the
# endpoint does not support response_format: {"type": "json_object"} natively.
_JSON_FORMAT_SETTING_KEY = 'llm_json_format_supported'
_JSON_SCHEMA_SETTING_KEY = 'llm_json_schema_supported'
# (kind, base_url, model) triples whose probe already ran inconclusively this
# process: verify uses force_new clients, so without this memo an
# always-inconclusive endpoint would be probed again on every verification
# (~5 min cadence).
_FORMAT_PROBE_ATTEMPTED: set[tuple[str, str, str]] = set()
_format_probe_lock = threading.Lock()

# Both probe results are a JSON {model: bool} map, keyed by model rather than endpoint (#693): one URL can
# serve models that differ, and one model's 400 must not downgrade the rest. A legacy bare bool answers for
# all until re-probed.
_WILDCARD_MODEL = '*'
_PROBE_SETTING_KEYS = {
    'json_object': _JSON_FORMAT_SETTING_KEY,
    'json_schema': _JSON_SCHEMA_SETTING_KEY,
}


def _parse_format_flags(raw) -> dict:
    """Parse a stored support map; a legacy bare bool answers for all models."""
    if not raw:
        return {}
    if raw in ('true', 'false'):
        return {_WILDCARD_MODEL: raw == 'true'}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _format_flag_for(setting_key: str, model: str | None) -> bool | None:
    """Probed support for `model` under `setting_key`: True, False, or None."""
    flags = _parse_format_flags(_get_cached_setting(setting_key))
    if model in flags:
        return bool(flags[model])
    if _WILDCARD_MODEL in flags:
        return bool(flags[_WILDCARD_MODEL])
    return None


def _record_format_flag(setting_key: str, model: str, supported: bool) -> None:
    """Persist one model's answer, merging onto the stored map.

    Read-merge-write runs in one immediate transaction, so two workers probing different models serialize
    instead of the second write dropping the first model's answer.
    """
    def merge(stored):
        flags = _parse_format_flags(stored)
        flags.pop(_WILDCARD_MODEL, None)  # a legacy answer is now per model
        flags[model] = supported
        return json.dumps(flags, sort_keys=True)

    try:
        from database import Database
        # The lock spans the merge so two threads' cache writes land in
        # commit order; without it the older merge could overwrite the newer
        # one in the process cache for a full TTL.
        with _provider_cache_lock:
            merged = Database().merge_setting(setting_key, merge)
            _provider_cache.set(setting_key, merged)
    except Exception as e:
        logger.warning(f"Could not persist {setting_key}: {e}")

_JSON_FORMAT_SYSTEM_INSTRUCTION = (
    "\n\n<output_format>CRITICAL JSON REQUIREMENTS:\n"
    "1. Respond with ONLY valid JSON - no markdown, no ```json, no text\n"
    "2. Start directly with '[' or '{', end with ']' or '}'\n"
    "3. Use double quotes for strings, no trailing commas\n"
    "4. Use null for missing values (not None)\n"
    "Malformed JSON causes parsing failures.</output_format>"
)

def _with_system_message(system: str, messages: list[dict]) -> list[dict]:
    """Prepend the system prompt, or nothing when it is blank: some gateways reject an empty system block."""
    if system and system.strip():
        return [{"role": "system", "content": system}] + messages
    return list(messages)


def _append_system_instruction(all_messages: list[dict], system: str,
                               instruction: str) -> None:
    """Add instruction to the system message in place, creating it when a blank prompt omitted it."""
    if all_messages and all_messages[0].get("role") == "system":
        all_messages[0] = {**all_messages[0], "content": system + instruction}
    else:
        all_messages.insert(0, {"role": "system", "content": instruction.lstrip()})


_STRUCTURED_TOOL_SYSTEM_INSTRUCTION = (
    "\n\nWhen a structured-output tool is provided, call that expected tool "
    "and return its object. Do not answer with free text."
)


def _strict_anthropic_schema(schema):
    """Copy a schema and close every object without changing its fields."""
    if isinstance(schema, list):
        return [_strict_anthropic_schema(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    result = {key: _strict_anthropic_schema(value) for key, value in schema.items()}
    if result.get('type') == 'object':
        result['additionalProperties'] = False
    return result

# Substrings seen in 400s from endpoints that reject response_format / structured outputs.
_JSON_MODE_REJECTIONS = ("response_format", "structured-outputs", "structured outputs",
                         "json_schema", "json schema")


def _rejects_json_mode(err: str) -> bool:
    """True if the error text indicates the endpoint rejects JSON-mode output."""
    low = err.lower()
    return any(k in low for k in _JSON_MODE_REJECTIONS)


def _log_content(label: str, content: str, max_length: int = 2000):
    """Log LLM content at DEBUG level, head (80%) + tail (20%) when over max_length."""
    if not io_logger.isEnabledFor(logging.DEBUG):
        return
    if len(content) <= max_length:
        log_chunked(io_logger, logging.DEBUG, f"{label} ({len(content)} chars)", content)
    else:
        head_len = int(max_length * 0.8)
        tail_len = max_length - head_len
        log_chunked(
            io_logger, logging.DEBUG, f"{label} ({len(content)} chars, truncated)",
            f"{content[:head_len]}\n"
            f"... [{len(content) - max_length} chars omitted] ...\n"
            f"{content[-tail_len:]}"
        )


def _numeric_usage_value(value):
    """Return value if it's a real numeric token count, else None (unknown)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value


# Probe anthropic SDK error importability once; _anthropic_exc() keys off it.
try:
    from anthropic import APIError as _anthropic_api_error  # noqa: F401
    ANTHROPIC_ERRORS_AVAILABLE = True
except ImportError:
    ANTHROPIC_ERRORS_AVAILABLE = False


@dataclass
class LLMResponse:
    """Unified response format from any LLM backend."""
    content: str
    model: str
    usage: dict[str, int] | None = None
    finish_reason: str | None = None
    reasoning_present: bool = False
    reasoning_exhausted: bool = False
    returned_model: str | None = None
    provider_reported_cost_usd: float | None = None
    diagnostics: dict | None = None


@dataclass
class LLMModel:
    """Model information."""
    id: str
    name: str
    created: str | None = None


# =========================================================================
# DB-backed provider settings with short TTL cache
# =========================================================================

_PROVIDER_CACHE_TTL = 5.0  # seconds
_provider_cache = TTLCache(ttl_seconds=_PROVIDER_CACHE_TTL)
_provider_cache_lock = threading.Lock()

# =========================================================================
# Model list cache (avoids hitting the API on every /settings page load)
# =========================================================================
_MODEL_LIST_CACHE_TTL = 300.0  # 5 minutes
_model_list_cache = TTLCache(ttl_seconds=_MODEL_LIST_CACHE_TTL)
_model_list_cache_lock = threading.Lock()


# Sentinel so we can cache `None` values (e.g. missing settings) and
# distinguish "cached miss" from "no entry".
_CACHED_NONE = object()


def _get_cached_setting(key: str) -> str | None:
    """Read a setting from DB with a short TTL cache to avoid per-request queries."""
    with _provider_cache_lock:
        cached = _provider_cache.get(key)
    if cached is not None:
        return None if cached is _CACHED_NONE else cached
    try:
        from database import Database
        db = Database()
        val = db.get_setting(key)
        with _provider_cache_lock:
            _provider_cache.set(key, _CACHED_NONE if val is None else val)
        return val
    except Exception:
        return None


def _get_cached_secret(key: str) -> str | None:
    """Decrypting variant of _get_cached_setting; shares the same TTL cache."""
    with _provider_cache_lock:
        cached = _provider_cache.get(key)
    if cached is not None:
        return None if cached is _CACHED_NONE else cached
    try:
        from database import Database
        val = Database().get_secret(key)
    except Exception:
        logger.exception("secrets_crypto read failed")
        val = None
    with _provider_cache_lock:
        _provider_cache.set(key, _CACHED_NONE if val is None else val)
    return val


def _clear_provider_cache():
    """Flush the provider settings cache (called on force_new)."""
    invalidate_provider_cache()


def _get_cached_model_list(provider_key: str) -> list['LLMModel'] | None:
    """Return cached model list if still fresh, else None."""
    with _model_list_cache_lock:
        return _model_list_cache.get(provider_key)


def _set_cached_model_list(provider_key: str, models: list['LLMModel']):
    """Store a model list; remember non-empty lists as last-good."""
    with _model_list_cache_lock:
        _model_list_cache.set(provider_key, models)
        if models:
            _model_list_last_good[provider_key] = models


# Last successful non-empty catalog per key, kept beyond the TTL so a transient
# upstream failure (e.g. OpenRouter's /models 408) serves the previous catalog
# instead of collapsing the dropdown.
_model_list_last_good: dict[str, list['LLMModel']] = {}
# 2 attempts: OpenRouter's /models 408s while cold (~10s each), then succeeds warm.
_MODEL_LIST_MAX_ATTEMPTS = 2
_MODEL_LIST_RETRY_BACKOFF = 0.75


def _get_last_good_model_list(provider_key: str) -> list['LLMModel'] | None:
    with _model_list_cache_lock:
        return _model_list_last_good.get(provider_key)


def _is_transient_list_error(error: Exception) -> bool:
    """Connection/timeout/5xx (via the shared classifier) plus request-timeout
    408/425. Never 429: a rate limit must honor its hold, not a fixed retry."""
    return is_connectivity_error(error) or _provider_status_code(error) in (408, 425)


def _clear_model_list_cache():
    """Flush the model list cache and last-good fallback (called on provider
    change or manual refresh), so a manual refresh can surface a truthful empty
    catalog instead of resurrecting a stale one."""
    with _model_list_cache_lock:
        _model_list_cache.clear()
        _model_list_last_good.clear()


def get_effective_provider_from_snapshot(snapshot):
    value = snapshot.get('llm_provider')
    if isinstance(value, dict):
        value = value.get('value')
    return (value or os.environ.get('LLM_PROVIDER', PROVIDER_ANTHROPIC)).lower()


def get_effective_provider() -> str:
    """Return the active LLM provider, checking DB first then env var."""
    return get_effective_provider_from_snapshot({'llm_provider': _get_cached_setting('llm_provider')})


class LLMDisabledError(RuntimeError):
    """A model call was requested while the LLM provider is none."""


_EFFECTIVE_PROVIDER = object()


def llm_disabled(provider=_EFFECTIVE_PROVIDER) -> bool:
    """True when the given provider, or the effective one if omitted, is none; an explicit None is not none."""
    if provider is _EFFECTIVE_PROVIDER:
        provider = get_effective_provider()
    return provider == PROVIDER_NONE


def require_llm(message: str | None = None) -> None:
    """Raise LLMDisabledError while the effective provider is none; the API answers it with a 409."""
    if llm_disabled():
        raise LLMDisabledError(message or 'The LLM provider is set to none; no client is available')


@contextmanager
def llm_off_is_quiet(log: logging.Logger, what: str):
    """Background loop boundary: skip the work at DEBUG when the provider is none, recording no error."""
    try:
        yield
    except LLMDisabledError:
        log.debug("%s skipped: the LLM provider is none", what)


def model_matches_provider(model_id: str, provider: str) -> bool:
    """Check whether a model ID plausibly belongs to the given provider."""
    if provider == PROVIDER_OPENROUTER:
        return True  # OpenRouter routes to any model
    is_claude_model = 'claude' in model_id.lower()
    if provider == PROVIDER_ANTHROPIC:
        return is_claude_model
    return not is_claude_model


def _omit_temperature_override() -> bool:
    """DB-backed operator override (settings.omit_temperature), read through
    the same short-TTL cache as other provider settings so it isn't a DB
    read on every call. See llm_capabilities.model_omits_temperature()."""
    return coerce_bool_setting(_get_cached_setting('omit_temperature'))


def supports_json_schema_for_calls(model: str | None = None, provider: str | None = None) -> bool:
    """Return whether JSON calls on the routed (else global) provider send json_schema.

    OpenAI-compatible endpoints need the operator opt-in and a passing probe. Ollama needs only the opt-in:
    its native client sends the schema as the /api/chat ``format``, which constrains decoding, while plain json
    mode leaves the model to pick the array's key itself.
    """
    provider = provider or get_effective_provider()
    if provider not in (PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OLLAMA):
        return False
    if not coerce_bool_setting(_get_cached_setting('llm_json_schema_enabled')):
        return False
    if provider == PROVIDER_OLLAMA:
        return True
    return _format_flag_for(_JSON_SCHEMA_SETTING_KEY, model) is True


def get_effective_base_url() -> str:
    """Return the active OpenAI base URL, checking DB first then env var."""
    db_val = _get_cached_setting('openai_base_url')
    if db_val:
        return db_val
    return os.environ.get('OPENAI_BASE_URL', DEFAULT_OPENAI_BASE_URL)


def reset_schema_probe_memo() -> None:
    """Forget this process's inconclusive format probes so the next
    endpoint verification retries them (#693)."""
    _FORMAT_PROBE_ATTEMPTED.clear()


def clear_settings_cache() -> None:
    """Drop cached setting reads without bumping the client config revision."""
    with _provider_cache_lock:
        _provider_cache.clear()


def invalidate_provider_cache() -> None:
    """Flush the provider settings TTL cache and bump the shared config revision so built clients rebuild
    with new credentials or endpoint. Call from every provider-settings write path (api_key, base_url,
    llm_provider, model selectors)."""
    # Bump the revision (a DB write) before clearing the TTL cache: clearing
    # first would let a concurrent read re-cache the pre-write revision for the
    # full TTL and keep serving the stale client.
    _bump_provider_config_revision()
    with _provider_cache_lock:
        _provider_cache.clear()


def _provider_config_revision() -> str:
    """Non-secret revision that changes whenever provider settings are
    written. Part of the client-acquire staleness check so a rotated or
    cleared credential is never reused behind a cached client."""
    return _get_cached_setting('provider_config_revision') or '0'


def _bump_provider_config_revision() -> None:
    """Increment the shared provider-config revision. A lost concurrent
    increment is benign: any change still invalidates clients built on the
    prior value."""
    try:
        from database import Database
        db = Database()
        current = db.get_setting('provider_config_revision') or '0'
        try:
            nxt = int(current) + 1
        except (TypeError, ValueError):
            nxt = 1
        db.set_setting('provider_config_revision', str(nxt))
    except Exception:
        # A missed bump leaves clients built on a rotated credential cached.
        logger.warning("Could not bump provider_config_revision", exc_info=True)


def get_effective_openrouter_api_key() -> str | None:
    """Return the OpenRouter API key, checking DB first then env var.

    DB reset stores '' (empty string), intentionally falsy so it falls through to the env var. Do not change
    to ``is not None``.
    """
    db_val = _get_cached_secret('openrouter_api_key')
    if db_val:
        return db_val
    return os.environ.get('OPENROUTER_API_KEY')


def get_effective_anthropic_api_key() -> str | None:
    """Return the Anthropic API key, DB first then env var."""
    db_val = _get_cached_secret('anthropic_api_key')
    if db_val:
        return db_val
    return os.environ.get('ANTHROPIC_API_KEY')


def get_effective_openai_api_key() -> str | None:
    """Return the OpenAI-compatible API key, DB first then env var.

    ``OPENAI_API_KEY`` must be set explicitly (the legacy fallback to ``ANTHROPIC_API_KEY`` was removed).
    Local Ollama still accepts ``not-needed``.
    """
    db_val = _get_cached_secret('openai_api_key')
    if db_val:
        return db_val
    return os.environ.get('OPENAI_API_KEY') or 'not-needed'


def get_effective_ollama_api_key() -> str | None:
    """Return the Ollama API key, DB first then env var. Empty when neither is set
    (local Ollama doesn't require auth; Cloud does)."""
    db_val = _get_cached_secret('ollama_api_key')
    if db_val:
        return db_val
    return os.environ.get('OLLAMA_API_KEY')


def get_effective_ollama_num_ctx() -> int | None:
    """Return the configured Ollama context window, or None when unset/0/out of range (#780)."""
    return get_stage_tunable('ollama_num_ctx')


def get_effective_secondary_provider_api_key() -> str | None:
    """Return the secondary-slot API key. DB secret only, no env fallback:
    the secondary slot is not backed by a legacy env var."""
    return _get_cached_secret('secondary_provider_api_key')


def get_effective_failover_llm_api_key() -> str | None:
    """Return the failover-slot LLM API key. DB secret only, like secondary."""
    return _get_cached_secret('failover_llm_api_key')


def get_effective_systemone_api_key(provider: str) -> str | None:
    """Resolve only the credential belonging to this System One provider."""
    setting = 'typesafe_api_key' if provider == PROVIDER_TYPESAFE else 'systemone_api_key'
    env_name = 'TYPESAFE_API_KEY' if provider == PROVIDER_TYPESAFE else 'SYSTEMONE_API_KEY'
    return _get_cached_secret(setting) or os.environ.get(env_name)


def key_setting_for(provider: str, credential_slot: str = 'primary') -> str:
    """The API key setting a provider in a credential slot authenticates with; its header set shares the name."""
    if credential_slot == 'secondary':
        return 'secondary_provider_api_key'
    if credential_slot == 'failover':
        return 'failover_llm_api_key'
    return {
        PROVIDER_ANTHROPIC: 'anthropic_api_key',
        PROVIDER_OPENROUTER: 'openrouter_api_key',
        PROVIDER_OLLAMA: 'ollama_api_key',
        PROVIDER_TYPESAFE: 'typesafe_api_key',
        PROVIDER_SYSTEMONE_COMPATIBLE: 'systemone_api_key',
    }.get(provider, 'openai_api_key')


def _apply_pass_fallback(
    episode_id: str | None,
    pass_name: str | None,
    max_tokens: int,
    temperature: float,
    reasoning_effort: Union[int, str] | None,
):
    """Return effective tunables and whether this call started in fallback."""
    if pass_name and is_fallback_set(episode_id, pass_name):
        defaults = get_pass_defaults(pass_name)
        return (
            defaults.max_tokens,
            defaults.temperature,
            defaults.reasoning_effort,
            True,
        )
    return max_tokens, temperature, reasoning_effort, False


def _should_fallback_retry(
    error: Exception,
    pass_name: str | None,
    started_in_fallback: bool,
) -> bool:
    """True when this call sent user tunables rejected by the provider."""
    return (
        bool(pass_name)
        and not started_in_fallback
        and is_fallback_eligible_error(error)
    )


def _provider_error_kind(error: Exception) -> str:
    """Return an error type and status without retaining its response body."""
    status = getattr(error, 'status_code', None)
    if status is None:
        status = getattr(getattr(error, 'response', None), 'status_code', None)
    kind = type(error).__name__
    try:
        status = int(status)
    except (TypeError, ValueError):
        return kind
    return f'{kind} HTTP {status}'


def _safe_reasoning_value(value: Union[int, str] | None):
    """Keep only reasoning values accepted by the provider translators."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value.lower() in ('none', 'low', 'medium', 'high'):
        return value.lower()
    return None if value is None else 'redacted'


def _log_fallback(
    provider_label: str,
    episode_id: str | None,
    pass_name: str | None,
    model: str,
    max_tokens: int,
    temperature: float,
    reasoning_effort: Union[int, str] | None,
    error: Exception,
) -> None:
    logger.warning(
        f"[{episode_id}:{pass_name}] {provider_label} rejected user tunables "
        f"(model={_safe_model_identifier(model)}, max_tokens={max_tokens}, "
        f"temperature={temperature}, "
        f"reasoning_effort={_safe_reasoning_value(reasoning_effort)!r}; "
        f"{_provider_error_kind(error)}). Retrying with defaults."
    )


def _safe_model_identifier(model: str) -> str:
    """Return a bounded model ID without URLs or secret-like values."""
    value = str(model or '')
    lowered = value.lower()
    if (not value or len(value) > 160 or '://' in value
            or any(char in value for char in ('?', '#', '=', '@'))
            or re.search(r'(^|[/._:-])(?:sk|key|token|secret|password)[-_]', lowered)
            or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/+\-]*', value)):
        return 'redacted'
    return value


def _record_reasoning_fallback_notice(
    provider: str,
    model: str,
    episode_id: str | None,
    pass_name: str,
    requested: Union[int, str] | None,
    error: Exception,
) -> None:
    compatibility = classify_reasoning_rejection(error)
    requested_value = _safe_reasoning_value(requested)
    if (compatibility is None or requested_value == 'redacted'
            or not translate_reasoning_effort(provider, requested, model)):
        return
    ctx = run_context.current()
    if (ctx is None or not ctx.run_id
            or ctx.episode_id != str(episode_id)):
        return
    provider_id = provider if provider in {
        PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER,
        PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OLLAMA,
    } else 'unknown'
    defaults = get_pass_defaults(pass_name)
    ctx.add_thinking_notice(ctx.run_id, {
        'pass': pass_name,
        'provider': provider_id,
        'model': _safe_model_identifier(model),
        'requested': requested_value,
        'compatibility': compatibility,
        'fallback': {
            'max_tokens': defaults.max_tokens,
            'temperature': defaults.temperature,
            'reasoning_effort': defaults.reasoning_effort,
        },
    })


def _log_temperature_omission(
    provider_label: str,
    episode_id: str | None,
    pass_name: str | None,
    model: str,
    error: Exception,
) -> None:
    logger.warning(
        f"[{episode_id}:{pass_name}] {provider_label} rejected temperature "
        f"for model={_safe_model_identifier(model)} "
        f"({_provider_error_kind(error)}). "
        f"Retrying with temperature omitted "
        f"(remembered for the rest of this process)."
    )


def _record_extra_dispatch() -> None:
    """Count one compatibility-retry SDK dispatch against the active ledger
    attempt, so manual request caps see every outbound request, not just the
    first one of an attempt."""
    attempt_id = run_context.current_dispatch_attempt()
    if attempt_id is None:
        return
    try:
        from database import Database
        Database().bump_llm_attempt_dispatches(attempt_id)
    except Exception:
        logger.warning("Could not record a compatibility-retry dispatch", exc_info=True)


class LLMClient(ABC):
    """Abstract base class for LLM clients."""

    def __init__(self):
        self._circuit_breaker: CircuitBreaker | None = None
        self._breaker_probe = threading.local()
        # Which account this client authenticates as; part of the model-list
        # cache identity so two accounts on one endpoint never share a list.
        self.credential_slot = 'primary'
        # Provider type this client was built for. A stage routed to Provider B may differ from the global
        # provider, and request shapes such as the reasoning field must follow the provider actually called.
        # None for clients built outside the factory, which use the global provider.
        self.provider_key: str | None = None
        # Provider-config revision this client was built on; a mismatch at
        # acquire time rebuilds it so a rotated credential is never reused.
        self._config_revision = None

    def set_circuit_breaker(self, cb: CircuitBreaker):
        """Attach a circuit breaker for API call protection."""
        self._circuit_breaker = cb

    def close(self):
        """Best-effort close of the underlying SDK client's connections,
        called when a cached client is evicted after a settings change."""
        client = getattr(self, '_client', None)
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _check_circuit_breaker(self):
        """Check circuit breaker before API call. Raises CircuitBreakerOpen if open."""
        self._breaker_probe.token = None
        if self._circuit_breaker:
            self._breaker_probe.token = self._circuit_breaker.check()

    def _record_circuit_breaker(self, success: bool, error: Exception | None = None):
        """Record success/failure on the circuit breaker after API call."""
        if self._circuit_breaker:
            token = getattr(self._breaker_probe, 'token', None)
            if success:
                self._circuit_breaker.record_success(token=token)
            else:
                self._circuit_breaker.record_failure(error, token=token)
            self._breaker_probe.token = None

    def circuit_retry_after(self) -> float | None:
        """Remaining breaker cooldown, when this route is unavailable."""
        if self._circuit_breaker is None:
            return None
        return self._circuit_breaker.seconds_until_retry()

    def _release_circuit_breaker_probe(self) -> None:
        if self._circuit_breaker is not None:
            token = getattr(self._breaker_probe, 'token', None)
            self._circuit_breaker.release_probe(token=token)
            self._breaker_probe.token = None

    def _warn_if_truncated(self, stop_indicator: str, max_tokens: int, model: str):
        """Log a warning if the LLM response was truncated due to max_tokens."""
        if stop_indicator in ('max_tokens', 'length'):
            logger.warning(f"LLM response truncated (hit max_tokens={max_tokens}, model={model})")

    def _log_messages(self, provider_label: str, system: str, messages: list[dict],
                       model: str, temperature: float | None, max_tokens: int):
        """Log request details for debugging. Shared by all client implementations.
        temperature is None when it is omitted from the request (no-sampling models)."""
        _log_content(f"{provider_label} system prompt", system)
        for i, msg in enumerate(messages):
            content_val = msg.get('content', '')
            if isinstance(content_val, list):
                content_str = ' '.join(
                    part.get('text', '') for part in content_val
                    if isinstance(part, dict) and part.get('type') == 'text'
                ) or str(content_val)
            else:
                content_str = str(content_val)
            _log_content(f"{provider_label} message[{i}] role={msg.get('role')}", content_str)
        temp_label = 'omitted' if temperature is None else temperature
        io_logger.debug(f"{provider_label} request: model={model} temperature={temp_label} max_tokens={max_tokens}")

    def _send_with_fallback(
        self,
        provider_label: str,
        provider: str,
        model: str,
        eff_max: int,
        eff_temp: float,
        eff_reasoning: Union[int, str] | None,
        user_max: int,
        user_temp: float,
        user_reasoning: Union[int, str] | None,
        episode_id: str | None,
        pass_name: str | None,
        started_in_fallback: bool,
        send_fn,
    ):
        """Run send_fn(eff_max, eff_temp, eff_reasoning) with one retry on 4xx-tunable-rejection.

        send_fn must return the provider response or raise. Centralises circuit-breaker / fallback bookkeeping.
        Returns the response and the (eff_max, eff_temp, eff_reasoning) finally used, so the caller can log
        truncation against the right max_tokens.
        """
        try:
            return send_fn(eff_max, eff_temp, eff_reasoning), eff_max, eff_temp, eff_reasoning
        except Exception as e:
            # Only proxy routes send temperature; the native Anthropic client never does.
            if provider != PROVIDER_ANTHROPIC and is_temperature_rejection_error(e):
                # A proxy route to a model that rejects temperature: a default-temperature
                # retry would 400 identically. mark_model_omits_temperature() makes the
                # immediate re-send (and every later call) omit it.
                _log_temperature_omission(provider_label, episode_id, pass_name, model, e)
                mark_model_omits_temperature(model)
                _record_extra_dispatch()
                try:
                    response = send_fn(eff_max, eff_temp, eff_reasoning)
                except Exception as e2:
                    if not is_rate_limit_error(e2):
                        self._record_circuit_breaker(success=False, error=e2)
                    else:
                        self._release_circuit_breaker_probe()
                    raise
                return response, eff_max, eff_temp, eff_reasoning

            will_fallback = _should_fallback_retry(
                e, pass_name, started_in_fallback)
            if not is_rate_limit_error(e) and not will_fallback:
                self._record_circuit_breaker(success=False, error=e)
            if not will_fallback:
                if is_rate_limit_error(e):
                    self._release_circuit_breaker_probe()
                raise
            _log_fallback(provider_label, episode_id, pass_name, model,
                          user_max, user_temp, user_reasoning, e)
            set_fallback(episode_id, pass_name)
            defaults = get_pass_defaults(pass_name)
            _record_reasoning_fallback_notice(
                provider, model, episode_id, pass_name,
                user_reasoning, e)
            _record_extra_dispatch()
            try:
                response = send_fn(defaults.max_tokens, defaults.temperature, defaults.reasoning_effort)
            except Exception as e2:
                if not is_rate_limit_error(e2):
                    self._record_circuit_breaker(success=False, error=e2)
                else:
                    self._release_circuit_breaker_probe()
                raise
            return response, defaults.max_tokens, defaults.temperature, defaults.reasoning_effort

    @abstractmethod
    def messages_create(
        self,
        model: str,
        max_tokens: int,
        system: str,
        messages: list[dict],
        temperature: float = 0.0,
        timeout: float = 120.0,
        response_format: dict[str, str] | None = None,
        reasoning_effort: Union[int, str] | None = None,
        episode_id: str | None = None,
        pass_name: str | None = None,
    ) -> LLMResponse:
        """Send a completion request with provider-compatible response settings."""
        pass

    @abstractmethod
    def list_models(self, bypass_cache: bool = False) -> list[LLMModel]:
        """List available models (LLMModel objects); bypass_cache=True skips the TTL cache."""
        pass

    @abstractmethod
    def get_provider_name(self) -> str:
        """Return the provider name for logging."""
        pass


class SystemOneClient(LLMClient):
    """Run the Jev adapter while accounting each provider POST separately."""
    uses_per_request_dispatch = True

    def __init__(self, provider: str, *, base_url: str, api_key: str | None,
                 request_headers: dict[str, str] | None = None):
        super().__init__()
        self.provider = provider
        self.base_url = base_url.rstrip('/')
        self.api_key = api_key
        self.request_headers = request_headers or {}
        self._http_client = None
        self._http_client_lock = threading.Lock()

    def close(self):
        with self._http_client_lock:
            if self._http_client is not None:
                self._http_client.close()
                self._http_client = None
        super().close()

    def messages_create(self, model, max_tokens, system, messages,
                        temperature=0.0, timeout=120.0, response_format=None,
                        reasoning_effort=None, episode_id=None, pass_name=None):
        settings = get_systemone_settings(
            self.provider, self.credential_slot, model)
        http_client = self._get_http_client(settings.request_timeout)
        transport = self._make_transport(settings, http_client)
        deadline_at = time.monotonic() + settings.request_deadline_seconds
        metadata = run_context.current_llm_dispatch_context()
        if metadata is not None:
            metadata['deadline_at'] = deadline_at
            metadata['retry_after_cap'] = settings.retry_after_max_seconds
        check = self._admission_check(metadata)
        with operation_admission(
                transport.url, self.api_key, settings.max_concurrent_operations,
                deadline_at=deadline_at, check=check):
            self._check_circuit_breaker()
            diagnostics = {}
            try:
                diagnostics = metadata.setdefault('diagnostics', {}) if metadata is not None else {}
                database = metadata.get('database') if metadata is not None else None
                if database is None:
                    raise RuntimeError('System One calls require the shared LLM call context')
                sponsor_rows = SponsorService(database).get_sponsors()
                sponsors = tuple({
                    'name': row.get('name'),
                    'candidates': tuple([row.get('name'), *normalize_aliases(row.get('aliases'))]),
                } for row in sponsor_rows)
                data = run_chat_completion(
                    messages=[{'role': 'system', 'content': system}, *messages],
                    request_model=model, settings=settings, fetcher=transport,
                    sponsor_lookup=lambda: sponsors,
                    deadline_at=deadline_at,
                    diagnostics=diagnostics,
                )
                payload = response_payload(data)
                usage = data.get('usage') or {}
                result = LLMResponse(
                    content=json.dumps(payload),
                    model=data.get('model') or settings.model,
                    usage={
                        'input_tokens': usage.get('prompt_tokens'),
                        'output_tokens': usage.get('completion_tokens'),
                    },
                    finish_reason=(data.get('choices') or [{}])[0].get('finish_reason'),
                    returned_model=data.get('model'),
                    diagnostics=diagnostics,
                )
            except Exception as error:
                error.systemone_diagnostics = diagnostics
                metadata_cancel = metadata.get('cancel_exceptions', ()) if metadata else ()
                if (is_rate_limit_error(error)
                        or isinstance(error, ProviderAccountChangedError)
                        or (metadata_cancel and isinstance(error, metadata_cancel))
                        or run_context.first_llm_dispatch_attempt() is None):
                    self._release_circuit_breaker_probe()
                else:
                    self._record_circuit_breaker(success=False, error=error)
                raise
            self._record_circuit_breaker(success=True)
            return result

    def _admission_check(self, metadata):
        context_database = metadata.get('database') if metadata else None
        from_database = context_database or database.Database()
        secret_key = ('secondary_provider_api_key' if self.credential_slot == 'secondary'
                      else 'typesafe_api_key' if self.provider == PROVIDER_TYPESAFE
                      else 'systemone_api_key')
        endpoint_key = ('secondary_provider_base_url' if self.credential_slot == 'secondary'
                        else 'systemone_base_url')
        env_key = 'TYPESAFE_API_KEY' if self.provider == PROVIDER_TYPESAFE else 'SYSTEMONE_API_KEY'

        def current_identity():
            key = from_database.get_secret(secret_key)
            if self.credential_slot == 'primary':
                key = key or os.environ.get(env_key)
            endpoint = (from_database.get_setting(endpoint_key)
                        or (os.environ.get('SYSTEMONE_BASE_URL') if self.credential_slot == 'primary' else None))
            return key, endpoint

        frozen_identity = current_identity()

        def check(waited):
            if metadata:
                metadata.get('cancel_check', lambda: None)()
                account_check = metadata.get('account_check')
                if account_check:
                    account_check(metadata)
            if waited and current_identity() != frozen_identity:
                raise ProviderAccountChangedError(
                    'System One credentials or endpoint changed while waiting for local capacity',
                    credential_slot=self.credential_slot)
        return check

    def list_models(self, bypass_cache=False):
        cache_key = f'{self.provider}:{self.base_url}:{self.credential_slot}'
        cached = None if bypass_cache else _get_cached_model_list(cache_key)
        if cached is not None:
            return cached
        headers = {'Authorization': f'Bearer {self.api_key}'} if self.api_key else {}
        headers['User-Agent'] = app_user_agent()
        headers.update(_opencode_headers(self.base_url))
        try:
            response = safe_get(
                _systemone_models_url(self.base_url), trust=URLTrust.OPERATOR_CONFIGURED,
                timeout=HTTP_TIMEOUT_API, max_redirects=HTTP_MAX_REDIRECTS_API,
                headers=headers,
                custom_headers=self.request_headers,
            )
            response.raise_for_status()
            body = response.json()
            entries = body.get('data', body.get('models', [])) if isinstance(body, dict) else []
            models = []
            if isinstance(entries, list):
                for item in entries:
                    if not isinstance(item, dict):
                        continue
                    model_id = item.get('id') or item.get('name')
                    if isinstance(model_id, str) and model_id:
                        models.append(LLMModel(
                            id=model_id, name=item.get('name') or model_id,
                            created=str(item['created']) if item.get('created') is not None else None,
                        ))
            _set_cached_model_list(cache_key, models)
            return models
        except Exception as error:
            logger.info('System One model discovery unavailable: %s', type(error).__name__)
            return []

    def _get_http_client(self, timeout):
        with self._http_client_lock:
            if self._http_client is None:
                self._http_client = httpx.Client(timeout=timeout, follow_redirects=False)
            return self._http_client

    def _make_transport(self, settings, http_client):
        return systemone_transport.SystemOneTransport(
            url=(TYPESAFE_SYSTEMONE_URL if self.provider == PROVIDER_TYPESAFE
                 else f'{self.base_url}/systemone'), api_key=self.api_key,
            model=settings.model, timeout=settings.request_timeout,
            http_client=http_client, request_headers=self.request_headers)

    def probe_once(self, model, reserve_request=None, note_dispatch=None):
        """Send one native protocol request for a caller-owned ledger row."""
        settings = get_systemone_settings(self.provider, self.credential_slot, model)
        transport = self._make_transport(settings, self._get_http_client(settings.request_timeout))
        deadline_at = time.monotonic() + settings.request_deadline_seconds
        check = self._admission_check(run_context.current_llm_dispatch_context())
        with operation_admission(
                transport.url, self.api_key, settings.max_concurrent_operations,
                deadline_at=deadline_at, check=check):
            self._check_circuit_breaker()
            dispatch_response = None
            attempts = []

            def fetcher(payload, **kwargs):
                nonlocal dispatch_response
                attempt_id = reserve_request(payload) if reserve_request else None
                started = time.monotonic()
                dispatched = False

                def on_dispatch():
                    nonlocal dispatched
                    check(False)
                    if note_dispatch is not None and attempt_id is not None:
                        note_dispatch(attempt_id)
                    check(False)
                    dispatched = True

                try:
                    body, dispatch_response = transport.probe_once(
                        payload, deadline_at=deadline_at, validate=kwargs.get('validate'),
                        on_dispatch=on_dispatch)
                except Exception as error:
                    latency = round((time.monotonic() - started) * 1000)
                    response = getattr(error, 'usage_response', None)
                    if not dispatched:
                        response = systemone_transport.DispatchResponse(usage={}, actual_dispatch_count=0)
                    if getattr(response, 'actual_dispatch_count', 1) == 0:
                        latency = None
                    attempts.append((attempt_id, response, latency))
                    raise
                attempts.append((attempt_id, dispatch_response,
                                 dispatch_response.dispatch_latency_ms))
                return body

            try:
                result = jev_ask(
                    [{'sid': 0, 'text': 'Connection test.'}], model=settings.model,
                    guidance=SYSTEMONE_GUIDANCE, enter=settings.detection_enter,
                    stay=settings.detection_stay, fetcher=fetcher,
                    request_kind='probe', window_label='connection_probe',
                    deadline_at=deadline_at,
                )
            except Exception as error:
                error.usage_response = dispatch_response or getattr(
                    error, 'usage_response', None)
                error.systemone_probe_attempts = attempts
                metadata = run_context.current_llm_dispatch_context()
                metadata_cancel = metadata.get('cancel_exceptions', ()) if metadata else ()
                if (is_rate_limit_error(error) or isinstance(error, ProviderAccountChangedError)
                      or not attempts or not any(getattr(row[1], 'actual_dispatch_count', 1) for row in attempts)
                      or (metadata_cancel and isinstance(error, metadata_cancel))):
                    self._release_circuit_breaker_probe()
                else:
                    self._record_circuit_breaker(success=False, error=error)
                raise
            self._record_circuit_breaker(success=True)
            return {'result': result, 'attempts': attempts}

    def get_provider_name(self):
        return 'TypeSafe (Jev)' if self.provider == PROVIDER_TYPESAFE else 'System One compatible'


class AnthropicClient(LLMClient):
    """Native Anthropic API client."""

    def __init__(self, api_key: str | None = None, request_headers: dict[str, str] | None = None):
        super().__init__()
        self.api_key = api_key or get_effective_anthropic_api_key()
        self.request_headers = request_headers or {}
        self._client = None

    def _ensure_client(self):
        """Lazy initialize the Anthropic client."""
        if self._client is None:
            if not self.api_key:
                raise ValueError("No Anthropic API key provided")
            from anthropic import Anthropic, DefaultHttpxClient
            # max_retries=0: retries run at the accounted llm_call boundary so
            # each HTTP attempt gets its own ledger row (the SDK default of 2
            # would hide up to 3 attempts behind one row).
            kwargs: dict[str, Any] = {}
            if self.request_headers:
                # The SDK follows redirects by default and would forward custom headers to the new host.
                kwargs['http_client'] = DefaultHttpxClient(follow_redirects=False)
            self._client = Anthropic(
                api_key=self.api_key, max_retries=0,
                default_headers=merge_request_headers({'User-Agent': app_user_agent()}, self.request_headers),
                **kwargs)
            logger.info("Anthropic client initialized")

    def messages_create(
        self,
        model: str,
        max_tokens: int,
        system: str,
        messages: list[dict],
        temperature: float = 0.0,
        timeout: float = 120.0,
        response_format: dict[str, str] | None = None,
        reasoning_effort: Union[int, str] | None = None,
        episode_id: str | None = None,
        pass_name: str | None = None,
    ) -> LLMResponse:
        self._check_circuit_breaker()
        self._ensure_client()

        # Anthropic uses prompt instructions for json_object and tools for json_schema.
        effective_system = system
        if response_format and response_format.get('type') == 'json_object':
            if '<output_format>' not in system:
                effective_system = system + _JSON_FORMAT_SYSTEM_INSTRUCTION
                logger.debug("Added JSON format instructions to system prompt")

        # Structured responses use tools, with strict auto choice when required.
        tool_spec = None
        if response_format and response_format.get('type') == 'json_schema':
            schema_cfg = response_format.get('json_schema') or {}
            tool_spec = {
                "name": schema_cfg.get('name', 'structured_output'),
                "description": schema_cfg.get(
                    'description', 'Return the structured result.'),
                "input_schema": copy.deepcopy(
                    schema_cfg.get('schema', {"type": "object"})),
            }

        # If a previous call in this pass already tripped the fallback flag,
        # use the built-in defaults from llm_capabilities instead of user values.
        eff_max, eff_temp, eff_reasoning, started_in_fallback = _apply_pass_fallback(
            episode_id, pass_name, max_tokens, temperature, reasoning_effort
        )

        structured_tool_auto = tool_spec is not None and (
            not anthropic_model_supports_forced_tools(model)
            or translate_reasoning_effort(
                PROVIDER_ANTHROPIC, eff_reasoning, model).get('thinking', {}).get('type')
            == 'enabled'
        )
        if structured_tool_auto:
            effective_system += _STRUCTURED_TOOL_SYSTEM_INSTRUCTION

        system_blocks = None
        if effective_system and effective_system.strip():
            system_blocks = [{
                "type": "text",
                "text": effective_system,
                "cache_control": {"type": "ephemeral", "ttl": "5m"},
            }]

        self._log_messages("Anthropic", effective_system, messages, model, None, eff_max)

        # _tmp is dropped: API version 2026-10-21 removed temperature on every model.
        def _send(tok, _tmp, reasoning):
            kw = dict(
                model=model,
                max_tokens=tok,
                messages=messages,
                timeout=timeout,
            )
            if system_blocks is not None:
                kw["system"] = system_blocks
            reasoning_kwargs = translate_reasoning_effort(
                PROVIDER_ANTHROPIC, reasoning, model)
            kw.update(reasoning_kwargs)
            if tool_spec is not None:
                use_auto = (
                    not anthropic_model_supports_forced_tools(model)
                    or reasoning_kwargs.get('thinking', {}).get('type') == 'enabled'
                )
                active_tool = tool_spec
                if use_auto:
                    active_tool = {
                        **tool_spec,
                        "input_schema": _strict_anthropic_schema(tool_spec["input_schema"]),
                        "strict": True,
                    }
                kw["tools"] = [active_tool]
                kw["tool_choice"] = (
                    {"type": "auto"} if use_auto
                    else {"type": "tool", "name": tool_spec["name"]}
                )
            # 429 is throttling, not a provider failure; 4xx tunable rejections
            # also skip the breaker because the _send_with_fallback wrapper is
            # about to retry. Both are handled in the wrapper.
            return self._client.messages.create(**kw)

        response, eff_max, eff_temp, eff_reasoning = self._send_with_fallback(
            "Anthropic", PROVIDER_ANTHROPIC, model,
            eff_max, eff_temp, eff_reasoning,
            max_tokens, temperature, reasoning_effort,
            episode_id, pass_name,
            started_in_fallback,
            _send,
        )

        self._record_circuit_breaker(success=True)

        blocks = response.content or []
        reasoning_present = any(
            getattr(block, 'type', None) in ('thinking', 'redacted_thinking')
            for block in blocks
        )
        if tool_spec is not None:
            # Only the requested object is a valid structured response.
            content = ""
            for block in blocks:
                if (getattr(block, 'type', None) == 'tool_use'
                        and getattr(block, 'name', None) == tool_spec['name']
                        and isinstance(getattr(block, 'input', None), dict)):
                    content = json.dumps(block.input)
                    break
        else:
            # Extended thinking (temperature omitted) puts a ThinkingBlock or
            # redacted_thinking block first; the answer is in a later text
            # block. Find it instead of assuming content[0] is text.
            content = ""
            for block in blocks:
                text = getattr(block, 'text', None)
                if getattr(block, 'type', None) == 'text' and text is not None:
                    content = text
                    break

        finish_reason = getattr(response, 'stop_reason', None)
        self._warn_if_truncated(finish_reason, eff_max, model)

        usage = None
        if response.usage:
            input_tokens = response.usage.input_tokens
            usage = {
                'input_tokens': input_tokens,
                'output_tokens': response.usage.output_tokens
            }
            cache_write = _numeric_usage_value(
                getattr(response.usage, 'cache_creation_input_tokens', None))
            cache_read = _numeric_usage_value(
                getattr(response.usage, 'cache_read_input_tokens', None))
            if cache_write is not None:
                usage['cache_write_tokens'] = cache_write
            if cache_read is not None:
                usage['cache_read_tokens'] = cache_read
            if cache_write is not None or cache_read is not None:
                raw_input = _numeric_usage_value(input_tokens)
                usage['input_tokens'] = (raw_input or 0) + (cache_write or 0) + (cache_read or 0)

        llm_response = LLMResponse(
            content=content,
            model=model,
            usage=usage,
            finish_reason=finish_reason,
            reasoning_present=reasoning_present,
            reasoning_exhausted=(
                not content.strip()
                and reasoning_present
                and finish_reason in ('max_tokens', 'length')
            ),
            returned_model=getattr(response, 'model', None),
        )

        # Log response
        _log_content("Anthropic response", content)
        if llm_response.usage:
            io_logger.info(
                f"Anthropic response: model={llm_response.model}"
                f" in={llm_response.usage['input_tokens']}"
                f" out={llm_response.usage['output_tokens']}"
                f" len={len(content)}"
            )

        return llm_response

    def list_models(self, bypass_cache: bool = False) -> list[LLMModel]:
        cache_key = f"{PROVIDER_ANTHROPIC}:{self.credential_slot}"
        cached = None if bypass_cache else _get_cached_model_list(cache_key)
        if cached is not None:
            return cached

        self._ensure_client()

        try:
            response = self._client.models.list()
            models = []
            for model in response.data:
                if model_matches_provider(model.id, PROVIDER_ANTHROPIC):
                    models.append(LLMModel(
                        id=model.id,
                        name=model.display_name if hasattr(model, 'display_name') else model.id,
                        created=str(model.created) if hasattr(model, 'created') else None
                    ))
            _set_cached_model_list(cache_key, models)
            return models
        except Exception as e:
            logger.error(f"Could not fetch models from Anthropic API: {e}")
            return []

    def get_provider_name(self) -> str:
        return "anthropic"


class OllamaNativeChatError(Exception):
    """A non-2xx response from Ollama's native /api/chat endpoint; carries
    status_code so the shared classifiers recognize it without an SDK type."""

    def __init__(self, message: str, status_code: int | None = None, response=None):
        super().__init__(message)
        self.status_code = status_code
        self.response = response


class OllamaContextOverflowError(ContextOverflowError):
    """Ollama cut a prompt longer than num_ctx down to about num_ctx/2, dropping its start (system prompt
    and instructions included), and answered anyway (#893). Terminal: the same prompt overflows again.
    Carries the response so the ledger can still record the tokens Ollama evaluated."""

    def __init__(self, message: str, *, num_ctx: int, prompt_tokens: int,
                 estimated_tokens: int, response=None):
        super().__init__(message)
        self.num_ctx = num_ctx
        self.prompt_tokens = prompt_tokens
        self.estimated_tokens = estimated_tokens
        self.response = response


# Ollama truncates an overflowing prompt to num_ctx/2 plus a few kept tokens
# (limit=8195 at 16384, 4098 at 8192); this band absorbs the kept tokens.
OLLAMA_OVERFLOW_BAND_TOKENS = 64
# The reported count must also sit well below the prompt's own size estimate,
# so a prompt that is genuinely about num_ctx/2 long is not flagged.
OLLAMA_OVERFLOW_ESTIMATE_RATIO = 1.5

def estimate_prompt_tokens(messages: list[dict]) -> int:
    """Rough token estimate for a chat prompt, from its character count."""
    chars = 0
    for message in messages:
        content = message.get('content')
        chars += len(content if isinstance(content, str) else str(content or ''))
    return chars // CHARS_PER_TOKEN


def ollama_prompt_was_truncated(prompt_tokens, num_ctx, estimated_tokens) -> bool:
    """True when Ollama's prompt_eval_count shows it cut the prompt to num_ctx/2."""
    if not isinstance(prompt_tokens, int) or not num_ctx:
        return False
    return (abs(prompt_tokens - num_ctx // 2) <= OLLAMA_OVERFLOW_BAND_TOKENS
            and estimated_tokens >= prompt_tokens * OLLAMA_OVERFLOW_ESTIMATE_RATIO)


_AZURE_OPENAI_HOST_SUFFIXES = (
    '.openai.azure.com', '.openai.azure.us', '.openai.azure.cn',
    '.cognitiveservices.azure.com', '.services.ai.azure.com',
)


class OpenAICompatibleClient(LLMClient):
    """OpenAI-compatible API client (Claude Code OpenAI wrapper, Ollama, any OpenAI-compatible API)."""

    def __init__(
        self,
        base_url: str | None = None,
        api_key: str | None = None,
        default_model: str | None = None,
        extra_headers: dict[str, str] | None = None,
        request_headers: dict[str, str] | None = None,
    ):
        super().__init__()
        self.base_url = base_url or os.environ.get('OPENAI_BASE_URL', DEFAULT_OPENAI_BASE_URL)
        self.api_key = api_key or get_effective_openai_api_key()
        self.default_model = default_model or os.environ.get('OPENAI_MODEL')
        self.extra_headers = extra_headers or {}
        self.request_headers = request_headers or {}
        self._client = None
        # Cache which token parameter each model accepts: "max_completion_tokens" or "max_tokens"
        # Per-instance to avoid cross-contamination between clients with different base_urls
        self._token_param_cache: dict[str, str] = {}
        # Probed response_format support, {setting key: {model: bool}}.
        # A model absent from a map has not been probed. Persisted to DB.
        self._format_support: dict[str, dict[str, bool]] = {
            _JSON_FORMAT_SETTING_KEY: {},
            _JSON_SCHEMA_SETTING_KEY: {},
        }

    def _ensure_client(self):
        """Lazy initialize the OpenAI client."""
        if self._client is None:
            from openai import DefaultHttpxClient, OpenAI
            kwargs: dict[str, Any] = {
                'base_url': self.base_url,
                'api_key': self.api_key,
                # See AnthropicClient: retries are accounted at the llm_call
                # boundary, not hidden inside the SDK.
                'max_retries': 0,
                # Replaces the SDK's own User-Agent; its X-Stainless headers stay.
                'default_headers': merge_request_headers(
                    {'User-Agent': app_user_agent(), **self.extra_headers}, self.request_headers),
            }
            if self.request_headers:
                # The SDK follows redirects by default and would forward custom headers to the new host.
                kwargs['http_client'] = DefaultHttpxClient(follow_redirects=False)
            self._client = OpenAI(**kwargs)
            logger.info(f"OpenAI-compatible client initialized (base_url: {safe_url_for_log(self.base_url, keep_path=True)})")

    def _default_token_param(self) -> str:
        """Token-cap field to try first; some self-hosted servers ignore max_completion_tokens."""
        host = (urlparse(self.base_url or '').hostname or '').lower()
        if (self.provider_key == PROVIDER_OPENROUTER
                or host in ('api.openai.com', 'openrouter.ai')
                or host.endswith(_AZURE_OPENAI_HOST_SUFFIXES)):
            return "max_completion_tokens"
        return "max_tokens"

    def _call_with_token_param_fallback(self, model, kwargs, token_param):
        """Call the API, falling back to the alternate token parameter on 400 errors."""
        from openai import BadRequestError
        try:
            return self._client.chat.completions.create(**kwargs)
        except BadRequestError as e:
            alt_param = "max_tokens" if token_param == "max_completion_tokens" else "max_completion_tokens"
            error_lower = str(e).lower()
            if token_param not in error_lower and "max_tokens" not in error_lower:
                raise
            logger.info(f"Model {model} rejected '{token_param}', retrying with '{alt_param}'")
            token_value = kwargs.pop(token_param)
            kwargs[alt_param] = token_value
            self._token_param_cache[model] = alt_param
            _record_extra_dispatch()
            return self._client.chat.completions.create(**kwargs)

    def messages_create(
        self,
        model: str,
        max_tokens: int,
        system: str,
        messages: list[dict],
        temperature: float = 0.0,
        timeout: float = 120.0,
        response_format: dict[str, str] | None = None,
        reasoning_effort: Union[int, str] | None = None,
        episode_id: str | None = None,
        pass_name: str | None = None,
    ) -> LLMResponse:
        self._check_circuit_breaker()

        self._ensure_client()

        all_messages = _with_system_message(system, messages)

        eff_max, eff_temp, eff_reasoning, started_in_fallback = _apply_pass_fallback(
            episode_id, pass_name, max_tokens, temperature, reasoning_effort
        )

        # Operator override (settings.omit_temperature) takes priority over
        # the static list / learned memo; see model_omits_temperature().
        omit_temp_override = _omit_temperature_override()

        self._log_messages("OpenAI", system, messages, model,
                           None if model_omits_temperature(model, omit_temp_override) else eff_temp, eff_max)

        # Try the cached param first, then the endpoint default; a 400 flips to the other name.
        cached_param = self._token_param_cache.get(model)
        token_param = cached_param or self._default_token_param()

        # Provider detection picks the right reasoning shape (OpenRouter vs OpenAI-native vs Ollama). Use the
        # provider this client was built for: the global provider (get_effective_provider() reads DB+env) can
        # be another type when this stage is routed to Provider B.
        active_provider = self.provider_key or get_effective_provider()

        def _build_kwargs(tok, tmp, reasoning):
            kw = {
                "model": model,
                token_param: tok,
                "messages": all_messages,
                "timeout": timeout,
            }
            # Anthropic's adaptive-thinking models (e.g. via OpenRouter) reject temperature with a 400; omit it
            # rather than fail. Re-consulted on every call (not hoisted) so a retry after
            # mark_model_omits_temperature() sees the freshly-learned state.
            if not model_omits_temperature(model, omit_temp_override):
                kw["temperature"] = tmp
            if response_format:
                rf = response_format
                if (rf.get('type') == 'json_schema'
                        and self._get_json_schema_supported(model) is False):
                    # This model rejected schemas before; downgrade rather than
                    # send bare, which would drop the format hint (#693). An
                    # unprobed model still tries, then learns from the 400.
                    rf = {"type": "json_object"}
                if (rf.get('type') == 'json_object'
                        and self._get_json_format_supported(model) is False):
                    if '<output_format>' not in system:
                        _append_system_instruction(
                            all_messages, system, _JSON_FORMAT_SYSTEM_INSTRUCTION)
                        logger.debug("Endpoint lacks json_object support; using prompt injection fallback")
                else:
                    kw["response_format"] = rf
            reasoning_kwargs = translate_reasoning_effort(active_provider, reasoning)
            # extra_body merges if a caller already supplied one; we don't, so direct update is fine.
            kw.update(reasoning_kwargs)
            return kw

        def _send(tok, tmp, reasoning):
            from openai import BadRequestError
            kw = _build_kwargs(tok, tmp, reasoning)
            try:
                if cached_param is not None:
                    return self._client.chat.completions.create(**kw)
                return self._call_with_token_param_fallback(model, kw, token_param)
            except BadRequestError as e:
                # kw may have been mutated in place by the token-param fallback above;
                # only treat this as a JSON-mode rejection, not an unrelated 400.
                rf_type = (kw.get('response_format') or {}).get('type')
                setting_key = _PROBE_SETTING_KEYS.get(rf_type)
                flag = self._get_format_support(setting_key, model) if setting_key else None
                if setting_key and flag is not True and _rejects_json_mode(str(e)):
                    self._record_format_support(setting_key, model, False)
                    logger.warning(
                        f"Model {model} rejected response_format {rf_type} at "
                        "runtime; retrying once with the fallback format")
                    kw2 = _build_kwargs(tok, tmp, reasoning)
                    return self._client.chat.completions.create(**kw2)
                if rf_type == 'json_object' and flag is None:
                    # Unrecognized 400 wording on an unprobed model: try the
                    # fallback speculatively, only persist if it actually fixes it.
                    logger.warning(
                        "Unrecognized 400 with response_format set on unprobed "
                        "model; speculatively retrying with prompt-injection fallback")
                    cache = self._format_support[_JSON_FORMAT_SETTING_KEY]
                    cache[model] = False
                    kw2 = _build_kwargs(tok, tmp, reasoning)
                    try:
                        response = self._client.chat.completions.create(**kw2)
                    except Exception:
                        # Any retry failure (not just another 400) means the
                        # speculative fallback is unconfirmed; revert and
                        # surface the original error, not the retry's.
                        cache.pop(model, None)
                        raise e from None
                    self._record_format_support(_JSON_FORMAT_SETTING_KEY, model, False)
                    return response
                raise

        response, eff_max, eff_temp, eff_reasoning = self._send_with_fallback(
            "OpenAI", active_provider, model,
            eff_max, eff_temp, eff_reasoning,
            max_tokens, temperature, reasoning_effort,
            episode_id, pass_name,
            started_in_fallback,
            _send,
        )

        self._record_circuit_breaker(success=True)

        # Log reasoning/chain-of-thought if present (e.g. qwen3 think mode)
        choice = response.choices[0] if response.choices else None
        msg = getattr(choice, 'message', None)
        reasoning = None
        reasoning_details = None
        if msg is not None:
            reasoning = getattr(msg, 'reasoning', None) or getattr(msg, 'reasoning_content', None)
            reasoning_details = getattr(msg, 'reasoning_details', None)
            if reasoning:
                logger.debug(f"LLM reasoning field present ({len(str(reasoning))} chars)")

        content = (getattr(msg, 'content', None) or "") if msg is not None else ""

        finish_reason = getattr(choice, 'finish_reason', None)
        self._warn_if_truncated(finish_reason, eff_max, model)

        usage = getattr(response, 'usage', None)
        usage_details = getattr(usage, 'completion_tokens_details', None)
        reasoning_tokens = getattr(usage_details, 'reasoning_tokens', None)
        if isinstance(usage_details, dict):
            reasoning_tokens = usage_details.get('reasoning_tokens')
        has_reasoning_tokens = (
            not isinstance(reasoning_tokens, bool)
            and isinstance(reasoning_tokens, (int, float))
            and reasoning_tokens > 0
        )
        has_reasoning_details = (
            isinstance(reasoning_details, (str, list, tuple, dict))
            and bool(reasoning_details)
        )
        reasoning_present = bool(reasoning) or has_reasoning_details or has_reasoning_tokens
        output_tokens = getattr(usage, 'completion_tokens', None)
        exhausted_without_reason = (
            finish_reason is None
            and not isinstance(output_tokens, bool)
            and isinstance(output_tokens, (int, float))
            and output_tokens >= eff_max
        )

        prompt_details = getattr(usage, 'prompt_tokens_details', None)
        cache_read_tokens = getattr(prompt_details, 'cached_tokens', None)
        if isinstance(prompt_details, dict):
            cache_read_tokens = prompt_details.get('cached_tokens')

        response_usage = None
        if response.usage:
            response_usage = {
                'input_tokens': response.usage.prompt_tokens,
                'output_tokens': response.usage.completion_tokens
            }
            numeric_reasoning = _numeric_usage_value(reasoning_tokens)
            numeric_cache_read = _numeric_usage_value(cache_read_tokens)
            if numeric_reasoning is not None:
                response_usage['reasoning_tokens'] = numeric_reasoning
            if numeric_cache_read is not None:
                response_usage['cache_read_tokens'] = numeric_cache_read

        # OpenRouter reports the actual billed cost on usage.cost when asked;
        # prefer it over our estimated rate table when present.
        provider_cost = _numeric_usage_value(getattr(usage, 'cost', None)) if usage else None

        llm_response = LLMResponse(
            content=content,
            model=model,
            usage=response_usage,
            finish_reason=finish_reason,
            reasoning_present=reasoning_present,
            reasoning_exhausted=(
                not content.strip()
                and reasoning_present
                and (finish_reason in ('max_tokens', 'length') or exhausted_without_reason)
            ),
            returned_model=getattr(response, 'model', None),
            provider_reported_cost_usd=provider_cost,
        )

        # Log response
        _log_content("OpenAI response", content)
        if llm_response.usage:
            io_logger.info(
                f"OpenAI response: model={llm_response.model}"
                f" in={llm_response.usage['input_tokens']}"
                f" out={llm_response.usage['output_tokens']}"
                f" len={len(content)}"
            )

        return llm_response

    def list_models(self, bypass_cache: bool = False) -> list[LLMModel]:
        """List models from the OpenAI-compatible API, unfiltered.

        Unfiltered so Ollama models (qwen3, mistral, phi4-mini, etc.) are visible alongside Claude/GPT models.
        """
        cache_key = f"openai:{self.base_url}:{self.credential_slot}"
        cached = None if bypass_cache else _get_cached_model_list(cache_key)
        if cached is not None:
            return cached

        self._ensure_client()

        last_error: Exception | None = None
        for attempt in range(_MODEL_LIST_MAX_ATTEMPTS):
            try:
                response = self._client.models.list()
                models = []
                for model in response.data:
                    model_id = model.id if hasattr(model, 'id') else str(model)
                    models.append(LLMModel(
                        id=model_id,
                        name=model_id,
                        created=str(model.created) if hasattr(model, 'created') else None
                    ))
                _set_cached_model_list(cache_key, models)
                return models
            except Exception as e:
                last_error = e
                if attempt == _MODEL_LIST_MAX_ATTEMPTS - 1 or not _is_transient_list_error(e):
                    break
                time.sleep(_MODEL_LIST_RETRY_BACKOFF)

        logger.error(f"Could not fetch models from OpenAI-compatible API: {last_error}")
        native = self._try_ollama_native_list()
        if native:
            _set_cached_model_list(cache_key, native)
            return native
        # Only a transient failure serves the last good catalog; a hard failure (revoked key, 404) must surface
        # the empty list rather than resurrect a prior key's or provider's models. Cache the served list under
        # the TTL so repeat loads skip the slow failure path.
        stale = _get_last_good_model_list(cache_key)
        if stale and _is_transient_list_error(last_error):
            _set_cached_model_list(cache_key, stale)
            logger.warning(
                f"Serving {len(stale)} models from the last successful fetch "
                f"after a transient catalog refresh failure")
            return stale
        return []

    def get_provider_name(self) -> str:
        return f"openai-compatible ({safe_url_for_log(self.base_url, keep_path=True)})"

    def verify_connection(self, timeout: float = 10.0) -> bool:
        """Verify the endpoint is reachable by fetching models; returns True on success, False otherwise.

        Raises ConnectionError on failure when raise_on_error=True. timeout is in seconds.
        """
        self._ensure_client()

        try:
            # Try to list models - this verifies the endpoint is reachable
            response = self._client.models.list(timeout=timeout)
            models = list(response.data) if response.data else []
            logger.info(f"LLM endpoint verified: {safe_url_for_log(self.base_url, keep_path=True)} ({len(models)} models available)")
            # Probe json_object support if not already known
            if models:
                self._probe_configured_models('json_object', fallback_model=models[0].id)
                self._probe_json_schema_if_enabled(fallback_model=models[0].id)
            return True
        except Exception as e:
            logger.warning(f"OpenAI-compatible model list failed: {safe_url_for_log(self.base_url, keep_path=True)} - {e}")
            native = self._try_ollama_native_list()
            if native:
                logger.info(f"LLM endpoint verified via Ollama native API ({len(native)} models)")
                self._probe_configured_models('json_object', fallback_model=native[0].id)
                self._probe_json_schema_if_enabled(fallback_model=native[0].id)
                return True
            logger.error(f"LLM endpoint verification failed: {safe_url_for_log(self.base_url, keep_path=True)} - {e}")
            return False

    def _get_format_support(self, setting_key: str, model: str) -> bool | None:
        """Probed support for one model under `setting_key`: True, False, or
        None (never probed). Instance cache first, then the stored map."""
        cache = self._format_support[setting_key]
        if model in cache:
            return cache[model]
        flag = _format_flag_for(setting_key, model)
        if flag is not None:
            cache[model] = flag
        return flag

    def _record_format_support(self, setting_key: str, model: str,
                               supported: bool) -> None:
        """Store one model's answer, in the instance cache and the DB."""
        self._format_support[setting_key][model] = supported
        _record_format_flag(setting_key, model, supported)

    def _get_json_format_supported(self, model: str) -> bool | None:
        """json_object support for one model."""
        return self._get_format_support(_JSON_FORMAT_SETTING_KEY, model)

    def _get_json_schema_supported(self, model: str) -> bool | None:
        """json_schema support for one model (#693)."""
        return self._get_format_support(_JSON_SCHEMA_SETTING_KEY, model)

    def probe_json_format_support(self, model: str | None = None) -> bool | None:
        """Send a minimal completion to test json_object support for `model`."""
        return self._probe_format_support('json_object', model)

    def probe_json_schema_support(self, model: str | None = None) -> bool | None:
        """Send a minimal completion to test json_schema support for `model`.

        Only called under the operator opt-in, so endpoints that would reject it are never pestered.
        """
        return self._probe_format_support('json_schema', model)

    def _probe_format_support(self, kind: str, model: str | None) -> bool | None:
        """One minimal completion to test a response_format kind.

        Returns True (supported), False (rejected), or None (inconclusive; nothing persisted).
        """
        self._ensure_client()

        if model is None:
            models = self.list_models()
            if not models:
                logger.warning(f"No models available for {kind} probe, skipping")
                return None
            model = models[0].id

        from openai import BadRequestError
        token_param = self._token_param_cache.get(model) or self._default_token_param()
        probe_kwargs = {
            "model": model,
            token_param: 10,
            "messages": [
                {"role": "system", "content": "Respond with JSON."},
                {"role": "user", "content": '{"ok": true}'},
            ],
            "response_format": (
                {"type": "json_object"} if kind == 'json_object' else {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "probe",
                        "schema": {
                            "type": "object",
                            "properties": {"ok": {"type": "boolean"}},
                        },
                    },
                }
            ),
            "timeout": HTTP_TIMEOUT_API,
        }
        # No-sampling Anthropic models (e.g. via OpenRouter) reject temperature.
        # Operator override (settings.omit_temperature) takes priority over
        # the static list / learned memo; see model_omits_temperature().
        if not model_omits_temperature(model, _omit_temperature_override()):
            probe_kwargs["temperature"] = 0.0
        url = safe_url_for_log(self.base_url, keep_path=True)
        subject = f"{kind} ({model} at {url})"
        try:
            self._client.chat.completions.create(**probe_kwargs)
            supported = True
            logger.info(f"Endpoint supports response_format {subject}")
        except BadRequestError as e:
            if not _rejects_json_mode(str(e)):
                logger.warning(f"{kind} probe got unexpected 400: {e}")
                return None
            supported = False
            logger.info(
                f"Endpoint does not support response_format {subject}; "
                + ("schema requests will downgrade to json_object"
                   if kind == 'json_schema' else "will use prompt injection fallback")
            )
        except Exception as e:
            logger.warning(f"{kind} probe failed (non-fatal): {e}")
            return None

        self._record_format_support(_PROBE_SETTING_KEYS[kind], model, supported)
        return supported

    def _probe_json_schema_if_enabled(self, fallback_model: str) -> None:
        """Probe json_schema support for each model the pipeline will use.

        Only under the operator opt-in, so unopted endpoints never see a structured-output request.
        """
        if coerce_bool_setting(_get_cached_setting('llm_json_schema_enabled')):
            self._probe_configured_models('json_schema', fallback_model)

    def _probe_configured_models(self, kind: str, fallback_model: str) -> None:
        """Probe one response_format kind for each configured model whose support is unknown.

        Per model, not per endpoint (#693); each (endpoint, model) gets one attempt per process while inconclusive.
        """
        for model in self._configured_models(fallback_model):
            if self._get_format_support(_PROBE_SETTING_KEYS[kind], model) is not None:
                continue
            key = (kind, self.base_url, model)
            # Both slots may verify at once; one probe per endpoint and model.
            with _format_probe_lock:
                first = key not in _FORMAT_PROBE_ATTEMPTED
                _FORMAT_PROBE_ATTEMPTED.add(key)
            if first:
                self._probe_format_support(kind, model)

    @staticmethod
    def _configured_models(fallback_model: str) -> list[str]:
        """Models to probe: every configured stage model, else the listed one."""
        from llm_capabilities import configured_stage_models
        return configured_stage_models(_get_cached_setting) or [fallback_model]

    def _ollama_native_root(self) -> str:
        """Strip /v1 from self.base_url to derive the Ollama native API root."""
        root = self.base_url.rstrip('/')
        if root.endswith('/v1'):
            root = root[:-3]
        return root

    def _try_ollama_native_list(self) -> list[LLMModel]:
        """Try Ollama's native GET {root}/api/tags as a fallback for model listing (LLMModel list, [] on failure)."""
        url = f"{self._ollama_native_root()}/api/tags"
        try:
            from utils.safe_http import URLTrust, safe_get
            resp = safe_get(
                url,
                trust=URLTrust.OPERATOR_CONFIGURED,
                timeout=HTTP_TIMEOUT_API,
                max_redirects=HTTP_MAX_REDIRECTS_API,
                headers={'User-Agent': app_user_agent()},
                custom_headers=self.request_headers,
            )
            resp.raise_for_status()
            data = resp.json()
            models = []
            for entry in data.get('models', []):
                name = entry.get('name', '')
                if name:
                    models.append(LLMModel(id=name, name=name))
            if models:
                logger.info(f"Ollama native /api/tags returned {len(models)} models")
            return models
        except Exception as e:
            logger.debug(f"Ollama native /api/tags fallback failed: {e}")
            return []


class OllamaNativeClient(OpenAICompatibleClient):
    """Ollama client routed through native /api/chat instead of the
    OpenAI-compatible endpoint, the only one that honors num_ctx (#780)."""

    def __init__(self, *, ollama_num_ctx: int, **kwargs):
        super().__init__(**kwargs)
        self._ollama_num_ctx = ollama_num_ctx

    def _probe_json_schema_if_enabled(self, fallback_model: str) -> None:
        """No probe: the schema goes out as the native ``format``, which the
        /v1 probe does not exercise, and a thinking model can outlast the
        probe's timeout there."""

    def messages_create(
        self,
        model: str,
        max_tokens: int,
        system: str,
        messages: list[dict],
        temperature: float = 0.0,
        timeout: float = 120.0,
        response_format: dict[str, str] | None = None,
        reasoning_effort: Union[int, str] | None = None,
        episode_id: str | None = None,
        pass_name: str | None = None,
    ) -> LLMResponse:
        self._check_circuit_breaker()
        return self._native_ollama_chat(
            model, max_tokens, system, messages, temperature, timeout,
            response_format, reasoning_effort, episode_id, pass_name,
        )

    def _native_ollama_chat(
        self,
        model: str,
        max_tokens: int,
        system: str,
        messages: list[dict],
        temperature: float,
        timeout: float,
        response_format: dict[str, str] | None,
        reasoning_effort: Union[int, str] | None,
        episode_id: str | None,
        pass_name: str | None,
    ) -> LLMResponse:
        all_messages = _with_system_message(system, messages)

        eff_max, eff_temp, eff_reasoning, started_in_fallback = _apply_pass_fallback(
            episode_id, pass_name, max_tokens, temperature, reasoning_effort
        )
        self._log_messages("Ollama native", system, messages, model, eff_temp, eff_max)

        def _send(tok, tmp, reasoning):
            body = self._build_ollama_native_request(
                model, all_messages, tok, tmp, reasoning, response_format)
            return self._send_ollama_native_request(body, timeout)

        data, eff_max, eff_temp, eff_reasoning = self._send_with_fallback(
            "Ollama native", PROVIDER_OLLAMA, model,
            eff_max, eff_temp, eff_reasoning,
            max_tokens, temperature, reasoning_effort,
            episode_id, pass_name,
            started_in_fallback,
            _send,
        )
        self._record_circuit_breaker(success=True)
        llm_response = self._map_ollama_native_response(data, model, eff_max)
        self._raise_if_context_overflow(
            llm_response, model, estimate_prompt_tokens(all_messages))
        return llm_response

    def _raise_if_context_overflow(self, llm_response: LLMResponse, model: str,
                                   estimated_tokens: int) -> None:
        """Fail the call when Ollama silently truncated the prompt (#893)."""
        prompt_tokens = (llm_response.usage or {}).get('input_tokens')
        if not ollama_prompt_was_truncated(
                prompt_tokens, self._ollama_num_ctx, estimated_tokens):
            return
        raise OllamaContextOverflowError(
            f"Ollama truncated the prompt for {model} to {prompt_tokens} tokens "
            f"(about half of num_ctx={self._ollama_num_ctx}); the prompt is at "
            f"least roughly {estimated_tokens} tokens by a characters/4 estimate (the real "
            f"count is usually higher), so its start and the instructions were dropped. "
            f"Raise num_ctx (Settings > Context window, or OLLAMA_NUM_CTX).",
            num_ctx=self._ollama_num_ctx,
            prompt_tokens=prompt_tokens,
            estimated_tokens=estimated_tokens,
            response=llm_response,
        )

    def _build_ollama_native_request(
        self, model: str, all_messages: list[dict], max_tokens: int,
        temperature: float, reasoning_effort: Union[int, str] | None,
        response_format: dict[str, str] | None,
    ) -> dict:
        """Build the native /api/chat request body."""
        body = {
            "model": model,
            "messages": all_messages,
            "stream": False,
            "options": {
                "num_ctx": self._ollama_num_ctx,
                "temperature": temperature,
                "num_predict": max_tokens,
            },
        }
        if response_format:
            rf_type = response_format.get('type')
            if rf_type == 'json_schema':
                schema = (response_format.get('json_schema') or {}).get('schema')
                if schema:
                    body["format"] = schema
            elif rf_type == 'json_object':
                body["format"] = "json"
        normalized_reasoning = translate_reasoning_effort(
            PROVIDER_OLLAMA, reasoning_effort).get("reasoning_effort")
        body["think"] = (
            False if normalized_reasoning in (None, "none") else normalized_reasoning
        )
        return body

    def _send_ollama_native_request(self, body: dict, timeout: float) -> dict:
        """POST body to the native /api/chat root and return the parsed JSON.
        Root derivation and auth header mirror _try_ollama_native_list."""
        from utils.safe_http import URLTrust, safe_post
        url = f"{self._ollama_native_root()}/api/chat"
        headers = {'User-Agent': app_user_agent()}
        if self.api_key and self.api_key != 'not-needed':
            headers['Authorization'] = f'Bearer {self.api_key}'
        resp = safe_post(
            url,
            trust=URLTrust.OPERATOR_CONFIGURED,
            timeout=timeout,
            json=body,
            headers=headers,
            max_redirects=HTTP_MAX_REDIRECTS_API,
            custom_headers=self.request_headers,
        )
        if not resp.ok:
            raise self._ollama_native_status_error(resp)
        return resp.json()

    @staticmethod
    def _ollama_native_status_error(resp) -> OllamaNativeChatError:
        """Translate a non-2xx native response into an error the shared
        classifiers recognize by status_code and message wording."""
        status = resp.status_code
        detail = (resp.text or '')[:300]
        if status == 429:
            message = f"Ollama native chat rate limit (429): {detail}"
        else:
            message = f"Ollama native chat failed ({status}): {detail}"
        return OllamaNativeChatError(message, status_code=status, response=resp)

    def _map_ollama_native_response(self, data: dict, model: str, max_tokens: int) -> LLMResponse:
        """Map a native /api/chat JSON body into LLMResponse."""
        message = data.get('message') or {}
        content = message.get('content') or ""
        finish_reason = data.get('done_reason')
        self._warn_if_truncated(finish_reason, max_tokens, model)

        input_tokens = data.get('prompt_eval_count')
        output_tokens = data.get('eval_count')
        usage = None
        if input_tokens is not None and output_tokens is not None:
            usage = {'input_tokens': input_tokens, 'output_tokens': output_tokens}

        reasoning_present = bool(message.get('thinking'))

        llm_response = LLMResponse(
            content=content,
            model=model,
            usage=usage,
            finish_reason=finish_reason,
            reasoning_present=reasoning_present,
            reasoning_exhausted=(
                not content.strip() and reasoning_present and finish_reason == 'length'
            ),
            returned_model=data.get('model'),
        )

        _log_content("Ollama native response", content)
        if llm_response.usage:
            io_logger.info(
                f"Ollama native response: model={llm_response.model}"
                f" in={llm_response.usage['input_tokens']}"
                f" out={llm_response.usage['output_tokens']}"
                f" len={len(content)}"
            )
        return llm_response


# =============================================================================
# Provider-aware timeout / retry helpers
# =============================================================================

_RETRY_KEYS = {'primary': 'llm_max_retries', 'secondary': 'secondary_llm_max_retries',
               'failover': 'failover_llm_max_retries'}


def _slot_int_setting(key: str) -> int | None:
    raw = _get_cached_setting(key)
    try:
        return int(raw) if raw not in (None, '') else None
    except (TypeError, ValueError):
        return None


def llm_retries_disabled(credential_slot: str = 'primary') -> bool:
    """True when the slot's max retries is explicitly 0 (fail fast, no per-window rungs)."""
    return _slot_int_setting(_RETRY_KEYS.get(credential_slot, 'llm_max_retries')) == 0


def get_llm_timeout(provider_key: str | None = None, credential_slot: str = 'primary') -> float:
    """Per-slot request timeout; blank falls back to the provider-type default."""
    provider = provider_key or get_effective_provider()
    key = {'primary': 'llm_timeout_seconds',
           'secondary': 'secondary_llm_timeout_seconds',
           'failover': 'failover_llm_timeout_seconds'}.get(
               credential_slot, 'llm_timeout_seconds')
    return get_llm_timeout_from_snapshot(
        provider, credential_slot, {key: _get_cached_setting(key)})


def get_llm_max_retries(provider_key: str | None = None, credential_slot: str = 'primary') -> int:
    """Per-slot max retries; blank falls back to the provider-type default."""
    configured = _slot_int_setting(_RETRY_KEYS.get(credential_slot, 'llm_max_retries'))
    if configured is not None:
        return configured
    provider = provider_key or get_effective_provider()
    if provider in (PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER):
        return LLM_RETRY_MAX_RETRIES
    return LLM_RETRY_MAX_RETRIES_LOCAL


# =============================================================================
# Factory function - this is the main entry point
# =============================================================================

_client_lock = threading.Lock()
_UNSET = object()
_UNSET_API_KEY = _UNSET

# Cache of built clients keyed by (provider_key, normalized_base, credential_slot). Multiple providers can be
# active concurrently (per-phase routing), so each triple has its own entry and rebuilds independently.
# credential_slot must be in the key (not just base_url): anthropic and openrouter have no configurable
# per-slot endpoint, so a same-type primary/secondary pair would otherwise resolve to the identical
# (provider_key, base) pair and silently share one client and credential.
_client_cache: dict[tuple[str, str | None, str], LLMClient] = {}

# Circuit breakers keyed by the same (provider, normalized_base, slot) identity
# as the client cache, so an outage on one route cannot open another's and a
# replaced endpoint does not inherit the old one's open breaker.
_circuit_breakers: dict[tuple[str, str | None, str], CircuitBreaker] = {}
_circuit_breaker_lock = threading.Lock()


def _normalize_base_url_for_provider(provider: str, base_url: str) -> str:
    """Apply provider-specific base_url normalization.

    Ollama exposes its OpenAI-compatible surface at ``/v1``, which the rest of the code expects. One rule keeps
    the cache key and the built client identical, so cross-worker invalidation in ``get_llm_client`` does not
    rebuild on a phantom diff.
    """
    if provider == PROVIDER_OLLAMA and not base_url.rstrip('/').endswith('/v1'):
        return base_url.rstrip('/') + '/v1'
    return base_url


def _slot_base_url(base_url: str | None, credential_slot: str) -> str:
    """Raw endpoint for a non-Anthropic slot: an explicit URL, else the slot's own setting."""
    if base_url:
        return base_url
    if credential_slot == 'secondary':
        return _get_cached_setting('secondary_provider_base_url') or DEFAULT_OPENAI_BASE_URL
    if credential_slot == 'failover':
        return _get_cached_setting('failover_llm_base_url') or DEFAULT_OPENAI_BASE_URL
    return get_effective_base_url()


def _resolve_cache_key(provider_key: str, base_url: str | None = None,
                       credential_slot: str = 'primary') -> tuple[str, str | None, str]:
    """Client cache key for a provider: (provider_key, normalized_base, credential_slot).

    base_url omitted falls back to the effective DB/env setting for that provider, which lets get_llm_client's
    global path pick up cross-worker settings changes without force_new. Never includes a credential (resolved
    in _build_client). credential_slot is included (a label, not a secret): anthropic and openrouter resolve the
    same base for both slots, so without it a same-type secondary would collide with primary's client.
    """
    if provider_key == PROVIDER_ANTHROPIC:
        return (provider_key, None, credential_slot)
    if provider_key == PROVIDER_OPENROUTER:
        return (provider_key, base_url or OPENROUTER_BASE_URL, credential_slot)
    if provider_key == PROVIDER_TYPESAFE:
        return (provider_key, TYPESAFE_BASE_URL, credential_slot)
    if provider_key == PROVIDER_SYSTEMONE_COMPATIBLE:
        if credential_slot == 'secondary':
            raw = base_url or _get_cached_setting('secondary_provider_base_url') or ''
        else:
            raw = (base_url or _get_cached_setting('systemone_base_url')
                   or os.getenv('SYSTEMONE_BASE_URL') or '')
        return (provider_key, raw.rstrip('/'), credential_slot)
    if provider_key in PROVIDERS_NON_ANTHROPIC:
        raw = _slot_base_url(base_url, credential_slot)
        return (provider_key, _normalize_base_url_for_provider(provider_key, raw), credential_slot)
    return (provider_key, base_url, credential_slot)


def _get_circuit_breaker_for_provider(provider_key: str,
                                      credential_slot: str = 'primary',
                                      base_url: str | None = None) -> CircuitBreaker:
    """Return (creating if needed) the per-route circuit breaker.

    Keyed like the client cache so an outage on one provider, slot or endpoint does not open another's, and a
    swapped failing endpoint gets a fresh breaker. cause_classifier is a lazy lambda (not `is_auth_error`
    directly) because that function is defined further down this module.
    """
    key = _resolve_cache_key(provider_key, base_url, credential_slot)
    label = provider_key if credential_slot == 'primary' else f'{provider_key}:{credential_slot}'
    with _circuit_breaker_lock:
        cb = _circuit_breakers.get(key)
        if cb is None:
            cb = CircuitBreaker(
                f"llm-api:{label}", failure_threshold=5, recovery_timeout=60,
                cause_classifier=lambda error: is_auth_error(error))
            _circuit_breakers[key] = cb
        return cb

def circuit_breaker_view(provider_key: str, credential_slot: str = 'primary',
                         base_url: str | None = None) -> tuple[str, float | None]:
    """(state, seconds until retry) of this process's breaker for a route; closed when it has none yet."""
    key = _resolve_cache_key(provider_key, base_url, credential_slot)
    with _circuit_breaker_lock:
        cb = _circuit_breakers.get(key)
    if cb is None:
        return CircuitBreaker.CLOSED, None
    return cb.state, cb.seconds_until_retry()


# Per-run token accumulator, keyed by run_context (one per thread's run):
# pool workers (ad-detection windows, reviewer batches) are bound to their
# submitting thread's run, so totals aggregate per run, not per process.


def start_episode_token_tracking():
    """Reset and activate the calling run's token accumulator."""
    ctx = run_context.current()
    if ctx is None:
        logger.debug("Episode token tracking requested outside a run; ignored")
        return
    ctx.tokens.start()
    logger.info(f"Episode token tracking: ACTIVATED ({ctx.key})")


def get_episode_token_totals() -> dict:
    """Return the calling run's totals, deactivate, and reset."""
    ctx = run_context.current()
    if ctx is None:
        return {'input_tokens': 0, 'output_tokens': 0, 'cost': 0.0}
    totals = ctx.tokens.collect_and_reset()
    logger.info(
        f"Episode token totals: in={totals['input_tokens']} out={totals['output_tokens']}"
        f" cost=${totals['cost']:.6f} ({ctx.key})"
    )
    return totals


def get_client_for_provider(provider_key: str, base_url: str | None = None,
                            credential_slot: str = 'primary',
                            force_new: bool = False) -> LLMClient:
    """Cache-per-(provider, base, credential_slot) client with its own circuit breaker attached.

    Concurrent phases on different providers (or slots of one type) get their own client and breaker, so an
    outage on one does not open another's.

    ``base_url`` overrides the DB/env endpoint for non-Anthropic providers (per-phase routing); omit it to use
    the effective setting, which also auto-invalidates the cache on a cross-worker change (see
    ``_resolve_cache_key``). ``credential_slot`` is 'primary' (the provider type's own secret) or 'secondary'
    (secondary_provider_api_key); it is part of both the cache key and the breaker key, since anthropic/openrouter
    have no per-slot endpoint and a same-type secondary would otherwise share primary's client, credential and
    breaker. Credentials resolve inside ``_build_client``; never put an API key in the cache key.

    force_new=True also flushes the provider settings cache.
    """
    if llm_disabled(provider_key):
        raise LLMDisabledError('The LLM provider is set to none; no client is available')
    if force_new:
        _clear_provider_cache()
        _clear_model_list_cache()

    revision = _provider_config_revision()
    with _client_lock:
        cache_key = _resolve_cache_key(provider_key, base_url, credential_slot)
        cached = _client_cache.get(cache_key)
        if cached is not None and not force_new and cached._config_revision == revision:
            return cached

        # Another worker's save does not clear this worker's cache; read fresh before building.
        clear_settings_cache()
        revision = _provider_config_revision()
        stale_key, cache_key = cache_key, _resolve_cache_key(provider_key, base_url, credential_slot)
        if cache_key != stale_key:
            _client_cache.pop(stale_key, None)

        if cached is not None:
            # Replace the entry, but do not close the old client here: another
            # thread may hold this reference mid-request. Let it close on GC.
            logger.info(f"LLM config changed for provider '{provider_key}', rebuilding client")

        client = _build_client(provider_key, base_url, credential_slot)
        if client is None:
            logger.error(
                f"Unknown LLM provider '{provider_key}' (valid values: anthropic, "
                "openrouter, openai-compatible, ollama), defaulting to anthropic"
            )
            client = AnthropicClient(request_headers=request_headers_for('anthropic_api_key'))
        client.credential_slot = credential_slot
        client.provider_key = provider_key
        client._config_revision = revision

        # No usage callback wired: utils.llm_call records every dispatch
        # through the llm_call_usage ledger (begin_llm_attempt /
        # finalize_llm_attempt) instead, so counters have a single writer.
        client.set_circuit_breaker(
            _get_circuit_breaker_for_provider(provider_key, credential_slot, base_url))
        _client_cache[cache_key] = client
        logger.info(f"LLM client initialized for provider '{provider_key}': {client.get_provider_name()}")
        return client


def get_llm_client(force_new: bool = False) -> LLMClient:
    """Factory returning the client for the globally configured provider.

    Deprecated for per-phase calls: resolve a Route via llm_route.resolve_route and call
    get_client_for_provider so each phase gets its own cached client and circuit breaker.

    The client is cached; force_new=True creates a fresh one (also flushing the provider settings cache). The
    cache also auto-invalidates when the effective provider or base_url changes: only the gunicorn worker that
    handled a settings PUT runs ``force_new``, so siblings detect the diff at the next call and rebuild.

    Settings come from the database first, then environment variables (LLM_PROVIDER and the per-provider
    key/base_url/model variables).
    """
    return get_client_for_provider(get_effective_provider(), force_new=force_new)


# OpenCode Go and Zen route a session's requests to one backend for prompt
# caching and reject requests without the session header (#719). One id per
# process: every MinusPod call shares the same system prompts.
_OPENCODE_SESSION_ID = uuid.uuid4().hex


def _host_is(base_url: str, domain: str) -> bool:
    """True when base_url's host is domain or a subdomain of it."""
    host = (urlparse(base_url or '').hostname or '').lower()
    return host == domain or host.endswith(f'.{domain}')


def _opencode_headers(base_url: str) -> dict[str, str]:
    if not _host_is(base_url, 'opencode.ai'):
        return {}
    return {'x-opencode-session': _OPENCODE_SESSION_ID, 'x-opencode-client': 'minuspod'}


def _systemone_models_url(base_url: str) -> str:
    """OpenRouter lists decision models only under output_modalities=decisions."""
    url = f'{base_url.rstrip("/")}/models'
    if _host_is(base_url, 'openrouter.ai'):
        return f'{url}?output_modalities=decisions'
    return url


def _build_client(provider: str, base_url: str | None = None,
                   credential_slot: str = 'primary',
                   api_key_override=_UNSET_API_KEY,
                   request_headers_override=_UNSET) -> LLMClient | None:
    """Build an uncached client; secondary and standby credentials never fall back to primary."""
    headers = (request_headers_override if request_headers_override is not _UNSET
               else request_headers_for(key_setting_for(provider, credential_slot)))

    def slot_key(primary_getter):
        if api_key_override is not _UNSET_API_KEY:
            return api_key_override
        if credential_slot == 'secondary':
            return get_effective_secondary_provider_api_key()
        if credential_slot == 'failover':
            return get_effective_failover_llm_api_key()
        return primary_getter()

    if provider == PROVIDER_ANTHROPIC:
        client = AnthropicClient(request_headers=headers)
        if api_key_override is not _UNSET_API_KEY or credential_slot != 'primary':
            client.api_key = slot_key(lambda: client.api_key)
        return client
    elif provider in SYSTEMONE_PROVIDERS:
        api_key = slot_key(lambda: get_effective_systemone_api_key(provider))
        if provider == PROVIDER_TYPESAFE:
            if not api_key:
                raise ValueError("TypeSafe requires an API key for the selected credential slot")
            endpoint = TYPESAFE_BASE_URL
        else:
            if credential_slot == 'secondary':
                endpoint = (base_url or _get_cached_setting(
                    'secondary_provider_base_url') or '').rstrip('/')
            else:
                endpoint = (base_url or _get_cached_setting('systemone_base_url')
                            or os.getenv('SYSTEMONE_BASE_URL') or '').rstrip('/')
        if provider == PROVIDER_SYSTEMONE_COMPATIBLE and not endpoint:
            raise ValueError('System One compatible requires a base URL for the selected credential slot')
        return SystemOneClient(provider, base_url=endpoint, api_key=api_key, request_headers=headers)
    elif provider == PROVIDER_OPENROUTER:
        api_key = slot_key(get_effective_openrouter_api_key) or 'not-needed'
        return OpenAICompatibleClient(
            base_url=base_url or OPENROUTER_BASE_URL,
            api_key=api_key,
            extra_headers={
                'HTTP-Referer': OPENROUTER_HTTP_REFERER,
                'X-Title': OPENROUTER_APP_TITLE,
            },
            request_headers=headers,
        )
    elif provider in PROVIDERS_NON_ANTHROPIC:
        raw_base_url = _slot_base_url(base_url, credential_slot)
        normalized_base_url = _normalize_base_url_for_provider(provider, raw_base_url)
        if provider == PROVIDER_OLLAMA:
            if normalized_base_url != raw_base_url:
                logger.info(f"Ollama provider: normalized base_url to {safe_url_for_log(normalized_base_url)}")
            api_key = slot_key(get_effective_ollama_api_key) or 'not-needed'
            ollama_num_ctx = get_effective_ollama_num_ctx()
            if ollama_num_ctx:
                logger.info(f"Ollama provider: num_ctx={ollama_num_ctx}, using native /api/chat")
                return OllamaNativeClient(
                    base_url=normalized_base_url, api_key=api_key,
                    extra_headers=_opencode_headers(normalized_base_url),
                    request_headers=headers, ollama_num_ctx=ollama_num_ctx)
        else:
            api_key = slot_key(get_effective_openai_api_key) or 'not-needed'
        return OpenAICompatibleClient(base_url=normalized_base_url, api_key=api_key,
                                      extra_headers=_opencode_headers(normalized_base_url),
                                      request_headers=headers)
    return None


def create_client_for_provider(
    provider: str, credential_slot: str = 'primary', base_url: str | None = None,
    api_key_override=_UNSET_API_KEY, request_headers_override=_UNSET,
) -> LLMClient | None:
    """Create a non-cached LLM client for a specific provider.

    For previewing models before saving provider settings: does not touch the global cache or set a usage
    callback, so only suitable for list_models(). credential_slot='secondary' resolves the secondary slot's
    credential; base_url overrides the primary slot's endpoint setting to preview the secondary's own endpoint.
    """
    try:
        client = _build_client(
            provider, base_url=base_url, credential_slot=credential_slot,
            api_key_override=api_key_override, request_headers_override=request_headers_override)
        if client is None:
            logger.warning(f"Unknown provider '{provider}' for preview client")
        else:
            client.credential_slot = credential_slot
            client.provider_key = provider
        return client
    except Exception as e:
        logger.error(f"Failed to create preview client for provider '{provider}': {redact_exc(e)}")
        return None


def _provider_key(provider: str, credential_slot: str = 'primary') -> str | None:
    """The configured key for a provider in a credential slot; secondary and failover never read primary's."""
    if credential_slot == 'secondary':
        return get_effective_secondary_provider_api_key()
    if credential_slot == 'failover':
        return get_effective_failover_llm_api_key()
    if provider == PROVIDER_ANTHROPIC:
        return get_effective_anthropic_api_key()
    if provider == PROVIDER_OPENROUTER:
        return get_effective_openrouter_api_key()
    if provider == PROVIDER_OLLAMA:
        return get_effective_ollama_api_key()
    if provider in SYSTEMONE_PROVIDERS:
        return get_effective_systemone_api_key(provider)
    return get_effective_openai_api_key()


def provider_has_credential(provider: str, credential_slot: str = 'primary') -> bool:
    """True when a client for this provider and slot can authenticate; only Anthropic, OpenRouter and TypeSafe need a key."""
    if _provider_key(provider, credential_slot):
        return True
    return provider not in (PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER, PROVIDER_TYPESAFE)


def route_has_credential(route: dict | None) -> bool:
    """provider_has_credential for a run's route snapshot entry, or for the primary provider without one."""
    if not route:
        return provider_has_credential(get_effective_provider())
    return provider_has_credential(route['provider_key'], route.get('credential_slot', 'primary'))


def get_api_key() -> str | None:
    """Get the API key for the current provider, or None if not set.

    Non-anthropic providers default to "not-needed" since local endpoints like Ollama need no authentication.
    """
    provider = get_effective_provider()
    key = _provider_key(provider)
    if provider in SYSTEMONE_PROVIDERS:
        # The System One client uses its own key; without one, keep the old lookup.
        return key or get_effective_openai_api_key()
    if provider in (PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER):
        return key
    return key or 'not-needed'


def _verify_endpoint(label: str) -> bool:
    """Verify that an LLM endpoint is reachable via verify_connection."""
    try:
        client = get_llm_client(force_new=True)
        actual_url = getattr(client, 'base_url', 'unknown')
        logger.info(f"Verifying LLM endpoint: {safe_url_for_log(actual_url, keep_path=True)}")
        if hasattr(client, 'verify_connection'):
            if not client.verify_connection(timeout=HTTP_TIMEOUT_API):
                logger.error(f"LLM endpoint unreachable: {safe_url_for_log(actual_url, keep_path=True)}")
                logger.error("Ad detection and chapter generation will fail until this is resolved")
                return False
        logger.info(f"LLM provider: {label} (verified, endpoint: {safe_url_for_log(actual_url, keep_path=True)})")
        return True
    except Exception as e:
        logger.error(f"{label} endpoint verification failed: {e}")
        return False


def _probe_secondary_provider_formats() -> None:
    """Probe response_format support on the secondary slot's endpoint."""
    try:
        provider = _get_cached_setting('secondary_provider')
        if provider not in (PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OLLAMA):
            return
        client = get_client_for_provider(provider, credential_slot='secondary')
        if hasattr(client, 'verify_connection'):
            client.verify_connection(timeout=HTTP_TIMEOUT_API)
    except Exception as e:
        logger.warning(f"Secondary provider probe skipped: {e}")


def probe_secondary_provider_formats() -> None:
    """Probe an enabled secondary slot on a daemon thread so boot and saves never wait on it."""
    if llm_disabled() or not coerce_bool_setting(_get_cached_setting('secondary_provider_enabled')):
        return
    threading.Thread(target=_probe_secondary_provider_formats, daemon=True).start()


def verify_llm_connection() -> bool:
    """Verify the primary endpoint at startup, then probe the secondary slot."""
    ok = _verify_primary_connection()
    probe_secondary_provider_formats()
    return ok


def _verify_primary_connection() -> bool:
    """Verify the LLM endpoint is reachable at startup; returns True if verification passed.

    OpenRouter and openai-compatible providers (including Ollama) go through _verify_endpoint; Anthropic just
    verifies the API key is set.
    """
    provider = get_effective_provider()

    if llm_disabled(provider):
        logger.info("LLM provider is none; the LLM is disabled and no connection was checked")
        return True
    if provider == PROVIDER_OPENROUTER:
        api_key = get_effective_openrouter_api_key()
        if not api_key:
            logger.warning("No OPENROUTER_API_KEY configured - ad detection and chapter generation will be disabled")
            return False
        return _verify_endpoint('openrouter')
    elif provider in PROVIDERS_NON_ANTHROPIC:
        return _verify_endpoint(provider)
    else:
        # For Anthropic, verify API key is present
        api_key = get_api_key()
        if not api_key:
            logger.warning("No LLM API key configured - ad detection and chapter generation will be disabled")
            return False
        logger.info(f"LLM provider: {provider} (API key configured)")
        return True


# =============================================================================
# Backward compatibility helpers
# =============================================================================

def _anthropic_exc():
    """anthropic SDK module if its errors are importable, else None."""
    if not ANTHROPIC_ERRORS_AVAILABLE:
        return None
    import anthropic
    return anthropic


class _AbsentOpenAIError(Exception):
    """Sentinel for an openai error class missing from the installed SDK.

    Returned in place of a renamed/removed class so callers' isinstance checks degrade to 'not this error'.
    """


_OPENAI_ERROR_NAMES = (
    'APIConnectionError', 'RateLimitError', 'InternalServerError',
    'APIError', 'AuthenticationError', 'NotFoundError',
)


def _openai_exc():
    """Namespace of openai error classes if openai is installed, else None.

    Each name is the SDK's class if present, else a sentinel no real error matches, so an SDK that drops or
    renames a class cannot crash error classification with AttributeError.
    """
    try:
        import openai
    except ImportError:
        return None
    return SimpleNamespace(**{
        name: getattr(openai, name, _AbsentOpenAIError)
        for name in _OPENAI_ERROR_NAMES
    })


def _provider_status_code(error) -> int | None:
    return getattr(error, 'status_code', None)


_PERMANENT_REQUEST_REJECTION_STATUSES = frozenset({
    400, 402, 405, 406, 410, 411, 412, 413, 414, 415, 416, 417, 418,
    422, 426, 428, 431, 451,
})


def is_permanent_request_rejection_status(status) -> bool:
    """True for provider 4xx statuses that retrying unchanged cannot fix."""
    try:
        return int(status) in _PERMANENT_REQUEST_REJECTION_STATUSES
    except (TypeError, ValueError):
        return False


def is_retryable_error(error: Exception) -> bool:
    """Check if an error is retryable (transient), for both Anthropic and OpenAI error types."""
    # Unconfigured model never self-resolves; no LLM call was even attempted.
    if isinstance(error, ModelNotConfiguredError):
        return False
    if isinstance(error, ProviderRequestRejectedError):
        return False
    # Structural 429s are never retryable; the request itself exceeds the
    # provider's per-minute cap, no amount of backoff will help.
    if isinstance(error, StructuralRateLimitError):
        return False
    # Held 429s (#696) carry their own reset time; retrying them in-process
    # would burn the pause the hold is meant to give the provider.
    if isinstance(error, ProviderRateLimitedError):
        return False
    # An account change is fixed by re-resolving routes, which only a fresh
    # attempt does; never permanent.
    if isinstance(error, ProviderAccountChangedError):
        return True
    # Spend/quota exhaustion is terminal until the operator adds credits or
    # raises the limit; no retry can succeed (#491).
    if is_limit_exceeded_error(error):
        return False
    # Anthropic errors
    a = _anthropic_exc()
    if a is not None:
        if isinstance(error, (a.APIConnectionError, a.RateLimitError, a.InternalServerError)):
            return True
        # Check for specific status codes in generic APIError
        if isinstance(error, a.APIError):
            if _provider_status_code(error) in (408, 429, 500, 502, 503, 529):
                return True
            return False  # Non-retryable Anthropic error -- don't fall to string matching

    # OpenAI errors
    o = _openai_exc()
    if o is not None:
        if isinstance(error, (o.APIConnectionError, o.RateLimitError, o.InternalServerError)):
            return True
        if isinstance(error, o.APIError):
            if _provider_status_code(error) in (408, 429, 500, 502, 503, 529):
                return True
            return False  # Non-retryable OpenAI error

    # Generic network errors - check error message patterns
    error_str = str(error).lower()
    retryable_patterns = ['timeout', 'connection', 'temporarily', '429', '500', '502', '503', '504', '529']
    return any(pattern in error_str for pattern in retryable_patterns)


def is_connectivity_error(error: Exception) -> bool:
    """True when the error means the LLM endpoint is unreachable (connection refused, DNS failure, timeout, 5xx).

    Gates offline-queue deferral (#482), so the negatives matter: auth failures, rate limits and not-found are
    excluded, since deferring those would hide genuine problems.
    """
    if isinstance(error, StructuralRateLimitError):
        return False
    if isinstance(error, ProviderRateLimitedError):
        # Held 429s (#696) are not endpoint outages: the provider answered,
        # it is just throttling. The offline queue must not claim them.
        return False
    if (is_rate_limit_error(error) or is_auth_error(error)
            or is_limit_exceeded_error(error) or is_not_found_error(error)):
        return False
    # The breaker only opens after repeated call failures, which is exactly
    # the reporter's "circuit breaker trips and jobs error out" scenario.
    if isinstance(error, CircuitBreakerOpen):
        return True
    if isinstance(error, (requests.exceptions.ConnectionError,
                          requests.exceptions.Timeout,
                          ConnectionError, TimeoutError, socket.gaierror)):
        return True
    a = _anthropic_exc()
    if a is not None:
        # APITimeoutError subclasses APIConnectionError in both SDKs.
        if isinstance(error, (a.APIConnectionError, a.InternalServerError)):
            return True
        if isinstance(error, a.APIError) and _provider_status_code(error) in (408, 500, 502, 503, 504, 529):
            return True
    o = _openai_exc()
    if o is not None:
        if isinstance(error, (o.APIConnectionError, o.InternalServerError)):
            return True
        if isinstance(error, o.APIError) and _provider_status_code(error) in (408, 500, 502, 503, 504, 529):
            return True
    return False


def is_failover_trigger_error(error: Exception) -> bool:
    """True for outages, auth rejections, missing models and exhausted credit. Never a 429 or daily quota."""
    if isinstance(error, (ProviderRequestRejectedError, StructuralRateLimitError)):
        return False
    if is_rate_limit_error(error):
        return False
    return (is_connectivity_error(error) or is_auth_error(error)
            or is_not_found_error(error) or is_limit_exceeded_error(error))


def is_llm_api_error(error: Exception) -> bool:
    """Check if error is any Anthropic or OpenAI API error type."""
    a = _anthropic_exc()
    if a is not None and isinstance(error, a.APIError):
        return True
    o = _openai_exc()
    if o is not None and isinstance(error, o.APIError):
        return True
    return False


_AUTH_ERROR_MARKERS = ('claude_cli_not_authenticated', 'authentication_error')


def is_auth_error(error: Exception) -> bool:
    """Check if error is an LLM authentication/authorization failure (401/403).

    Billing/quota 401/403s are excluded (they classify as ``is_limit_exceeded_error``), so each error fires exactly
    one of the Auth Failure / Limit Exceeded webhook events. Falls back to string markers for wrapped errors that
    lose the SDK exception type; a bare "401"/"403" also needs auth wording so a wrapped billing error is not
    misclassified. ``auth_cause`` short-circuits this for a CircuitBreakerOpen: it was classified from the full,
    untruncated triggering error at open time (see CircuitBreaker), surviving the ~200-char cause truncation.
    """
    if getattr(error, 'auth_cause', False):
        return True
    if is_limit_exceeded_error(error):
        return False
    a = _anthropic_exc()
    if a is not None:
        if isinstance(error, (a.AuthenticationError, a.PermissionDeniedError)):
            return True
        if isinstance(error, a.APIError) and _provider_status_code(error) in (401, 403):
            return True
    o = _openai_exc()
    if o is not None:
        if isinstance(error, o.AuthenticationError):
            return True
        if isinstance(error, o.APIError) and _provider_status_code(error) in (401, 403):
            return True
    text = str(error).lower()
    if any(marker in text for marker in _AUTH_ERROR_MARKERS):
        return True
    if (text.startswith('401') or text.startswith('403')
            or 'error code: 401' in text or 'error code: 403' in text):
        return any(word in text for word in
                    ('unauthorized', 'api key', 'authentication', 'credential'))
    return False


def is_limit_exceeded_error(error: Exception) -> bool:
    """Check if error is a provider spend/quota limit rather than bad credentials.

    Distinguishes billing exhaustion (OpenRouter monthly key limit 403s, HTTP 402, OpenAI insufficient_quota 429s,
    Anthropic low-credit 400s) from invalid-key auth errors and transient rate limits so webhooks alert with the
    right event. Keyword markers are scoped per status code: on 429 only the literal OpenAI ``insufficient_quota``
    counts, because Gemini's transient per-minute 429 also says "exceeded your current quota ... billing details"
    and must keep retrying.
    """
    if isinstance(error, LimitExceededError):
        return True
    status = _provider_status_code(error)
    if status == 402:
        return True
    if status in (401, 403):
        markers = ('limit exceeded', 'quota', 'billing', 'insufficient credit',
                   'insufficient fund', 'payment', 'spend limit')
    elif status == 429:
        markers = ('insufficient_quota',)
    elif status == 400:
        markers = ('credit balance is too low',)
    else:
        return False
    text = str(extract_error_body(error) or error).lower()
    return any(marker in text for marker in markers)


def is_not_found_error(error: Exception) -> bool:
    """Check if error is a model/resource not-found failure (404).

    Usually the configured model ID is wrong or the provider's model list is incomplete, so retrying will not help.
    Handles Anthropic and OpenAI error types, with a status-code and string fallback for wrapped errors.
    """
    if error is None:
        return False
    a = _anthropic_exc()
    if a is not None:
        if isinstance(error, a.NotFoundError):
            return True
        if isinstance(error, a.APIError) and _provider_status_code(error) == 404:
            return True
    o = _openai_exc()
    if o is not None:
        if isinstance(error, o.NotFoundError):
            return True
        if isinstance(error, o.APIError) and _provider_status_code(error) == 404:
            return True
    status = _provider_status_code(error)
    if status is not None:
        return status == 404
    err_text = str(error).lower()
    return 'not_found' in err_text or 'not found' in err_text


def is_rate_limit_error(error: Exception) -> bool:
    """Check if an error is specifically a rate limit error (for special handling such as longer backoff)."""
    # Held 429s (#696) are rate limits by construction; no string matching.
    if isinstance(error, ProviderRateLimitedError):
        return True

    # Whisper transcription 429s are typed rejections whose message does not
    # contain the word "rate", so the string fallback below misses them.
    if isinstance(error, TranscriptionRejectedError):
        return error.status == 429

    # Check Anthropic RateLimitError
    a = _anthropic_exc()
    if a is not None and isinstance(error, a.RateLimitError):
        return True

    # Check OpenAI RateLimitError
    o = _openai_exc()
    if o is not None and isinstance(error, o.RateLimitError):
        return True

    # Check error message for rate limit indicators
    error_str = str(error).lower()
    return 'rate' in error_str and ('limit' in error_str or '429' in error_str)


class StructuralRateLimitError(Exception):
    """A 429 whose token request structurally exceeds the provider's cap.

    Retrying cannot succeed at the current window size; callers must shrink the detection window or change
    provider/tier. Excluded from ``is_retryable_error`` below.
    """
    pass


class LimitExceededError(Exception):
    """A provider rejection caused by an exhausted spend/usage limit.

    Carries the limit-exceeded classification across layers that stringify errors (ad detector -> episode
    failure handler, #491). Recognized by ``is_limit_exceeded_error``, so excluded from ``is_retryable_error``.
    """
    pass


class ProviderRequestRejectedError(ValueError):
    """A provider rejected the request with a non-retryable 4xx response."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class ProviderRateLimitedError(Exception):
    """A 429 carrying a provider-reported reset time, raised while the rate-limit queue hold (#696) is enabled.

    The retry loop returns it as ``call_llm``'s ``last_error`` instead of sleeping the worker thread; the window-
    failure dict and episode failure handler use it to defer the episode and pause the queue until the reset time.
    Excluded from retryable, transient and connectivity classification so nothing downstream re-drives it.
    """

    def __init__(self, message: str, retry_after_seconds: float,
                 provider_key: str | None = None,
                 credential_slot: str = 'primary', manual: bool = False,
                 phase: str | None = None, streak: bool = False):
        super().__init__(message)
        self.retry_after_seconds = float(retry_after_seconds)
        # streak=True marks a hold set by consecutive 429s with no reset time, not by a provider reset.
        self.streak = streak
        self.provider_key = provider_key
        self.credential_slot = credential_slot
        # Pipeline phase the call belonged to, so a hold can be scoped from
        # the run's route when the error carries no provider.
        self.phase = phase
        # manual=True marks a MinusPod-configured RPM/RPD/TPM cap (not a real
        # 429): the mid-run defer reads the recorded hold marker, not the
        # toggle-gated 429 path.
        self.manual = manual


class ProviderAccountChangedError(Exception):
    """A route's frozen provider account no longer matches the slot's configuration, so its endpoint and the slot's
    current key belong to different accounts.

    Raised instead of building a client: sending the new credential to the frozen endpoint would authenticate to
    the wrong destination. Processing turns it into an explicit lifecycle decision (requeue or cancel).
    """

    def __init__(self, message: str, *, credential_slot: str = 'primary',
                 phase: str | None = None, expected_account_id: str | None = None,
                 current_account_id: str | None = None):
        super().__init__(message)
        self.credential_slot = credential_slot
        self.phase = phase
        self.expected_account_id = expected_account_id
        self.current_account_id = current_account_id


def extract_error_body(error: Exception) -> Any:
    """Pull the raw body off a provider error (Anthropic and OpenAI SDK exceptions expose it in different shapes).

    Returns None when nothing is reachable.
    """
    body = getattr(error, 'body', None)
    if body is not None:
        return body
    response = getattr(error, 'response', None)
    if response is not None:
        text = getattr(response, 'text', None)
        if text:
            return text
    return None


def classify_structural_rate_limit(error: Exception) -> dict | None:
    """Detect a 429 whose request structurally exceeds the provider's cap.

    Returns the parsed ``{limit, used, requested}`` dict when the error is a rate limit and the requested count
    exceeds the limit; None for transient 429s and any parse failure, so the caller branches on one value.
    """
    if not is_rate_limit_error(error):
        return None
    parsed = parse_groq_rate_limit_body(extract_error_body(error) or str(error))
    if parsed is None:
        return None
    limit = parsed.get('limit')
    requested = parsed.get('requested')
    if limit is None or requested is None:
        return None
    return parsed if requested > limit else None


def classify_daily_quota_exhaustion(error: Exception) -> dict | None:
    """Detect a Google/Gemini free-tier daily-quota 429 (cannot recover this run).

    Returns ``{limit, model, quota_id}`` for a rate limit whose body is a per-day RESOURCE_EXHAUSTED quota; None
    otherwise (per-minute and other 429s stay on the retry path, honoring any body retryDelay).
    """
    if not is_rate_limit_error(error):
        return None
    return parse_google_daily_quota(extract_error_body(error) or str(error))


def extract_retry_after(error: Exception, *, max_seconds: float = 300.0) -> float | None:
    """Pull a recommended wait (seconds) from a provider rate-limit exception.

    Reads the larger of the `Retry-After` header and a body-carried reset field, then Google/Gemini's RetryInfo
    ``retryDelay`` / "retry in Ns" hint. Returns ``None`` when nothing is usable so callers fall through to their
    backoff curve. A body reset can exceed the header (or be the only value), so the in-process sleep this drives
    can reach the caller's `max_seconds` cap.
    """
    response = getattr(error, 'response', None)
    headers = getattr(response, 'headers', None) if response is not None else None
    header_seconds = None
    if headers is not None:
        raw = headers.get('Retry-After') or headers.get('retry-after')
        header_seconds = parse_retry_after(raw, max_seconds=max_seconds)

    body = extract_error_body(error) or str(error)
    reset_seconds = parse_upstream_reset(body, max_seconds=max_seconds)

    if header_seconds is not None and reset_seconds is not None:
        return max(header_seconds, reset_seconds)
    if reset_seconds is not None:
        return reset_seconds
    if header_seconds is not None:
        return header_seconds
    # No header and no reset field: Google/Gemini (incl. via OpenRouter) put a
    # retry delay in the body instead (RetryInfo.retryDelay / "retry in Ns").
    return parse_google_retry_delay(body, max_seconds=max_seconds)
