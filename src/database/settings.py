"""Settings mixin for MinusPod database."""
import json
import math
import os
import re
import time
import uuid
import logging
from contextlib import contextmanager
from decimal import Decimal, InvalidOperation
from dataclasses import dataclass
from datetime import tzinfo
from typing import Any
from collections.abc import Callable

from flask import g, has_request_context

import config
from database import write_generation
from database.client_settings import (
    CLIENT_BOOL_SETTINGS, CLIENT_INT_SETTINGS, CLIENT_LIMITS, DEFAULT_FEEDBACK_MODE, DEFAULT_SERVER_NAME, FEEDBACK_MODES,
)
from database.error_text import redact_setting_value
from utils import host

from config import (
    TAIL_RETRANSCRIBE_MIN_SECONDS, TAIL_RETRANSCRIBE_MAX_SECONDS,
    PRICING_OVERRIDE_OPTIONAL, PRICING_OVERRIDE_REQUIRED,
    AUTO_PROCESS_MAX_AGE_HOURS_BOUNDS, AUTO_PROCESS_MAX_AGE_HOURS_DEFAULT,
    FEED_ADD_BACKFILL_COUNT_BOUNDS, FEED_ADD_BACKFILL_COUNT_DEFAULT,
    normalize_model_key, ENV_BACKED_SETTINGS, resolve_env_backed_default,
    coerce_bool_setting, get_env_backed_int,
    STAGE_TUNABLE_DEFAULTS,
    DEFAULT_REASONING_FALLBACK_LEVEL,
    REASONING_FALLBACK_LEVELS,
    SYSTEMONE_TUNABLE_DEFAULTS,
    SYSTEMONE_TUNABLE_PROFILE_KEYS,
    DEFAULT_OPENAI_BASE_URL,
    DEFAULT_AUDIO_REPLACEMENT_SOUND_ENABLED, DEFAULT_AUDIO_MP3_STREAM_COPY_ENABLED,
    SYSTEMONE_COMPATIBLE_BASE_URL,
    PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER, PROVIDER_OPENAI_COMPATIBLE,
    PROVIDER_OLLAMA,
    SYSTEMONE_PROVIDERS,
    WHISPER_BACKEND_LOCAL, WHISPER_BACKEND_API, WHISPER_BACKEND_PARAKEET, WHISPER_BACKEND_MLX,
    WHISPER_COMPUTE_TYPE_DEFAULT,
    PARAKEET_QUANTIZATIONS, PARAKEET_QUANTIZATION_DEFAULT,
    AD_DETECTION_PARALLEL_WINDOWS_DEFAULT,
    AD_REVIEWER_PARALLEL_ADS_DEFAULT,
    SETTING_CONSTRAINTS, SettingConstraint, COMMUNITY_SNAPSHOTS_KEEP_MAX,
    MAX_ARTWORK_BYTES_MIN, MAX_ARTWORK_BYTES_MAX, MAX_RSS_BYTES_MIN,
    MAX_AUDIO_DOWNLOAD_MB_MIN,
    LOCAL_UPLOAD_MAX_MB_MIN, LOCAL_UPLOAD_MAX_MB_MAX, LOCAL_UPLOAD_MAX_MB_DEFAULT,
    LOCAL_MODEL_IDLE_UNLOAD_SECONDS_DEFAULT,
    MIN_CONTENT_BETWEEN_ADS_SECONDS,
    MAX_AD_DURATION, MAX_AD_DURATION_CONFIRMED, MAX_AD_DURATION_WINDOW, MAX_UNCORROBORATED_CUT_SHARE,
    REVIEW_MAX_BOUNDARY_SHIFT_DEFAULT,
    AUDIO_CUE_FREQ_MIN_HZ, AUDIO_CUE_FREQ_MAX_HZ, AUDIO_CUE_PROMINENCE_DB,
    AUDIO_CUE_MIN_CONFIDENCE, AUDIO_CUE_TEMPLATE_SCORE,
    AUDIO_CUE_FORMANT_ATTEN_DB,
    AUDIO_CUE_SNAP_CONFIDENCE, AUDIO_CUE_SNAP_LEAD_SECONDS,
    AUDIO_CUE_SNAP_LAG_SECONDS, AUDIO_CUE_BLOCK_REACH_SECONDS,
    AUDIO_CUE_CAPTURE_MIN_SECONDS, AUDIO_CUE_CAPTURE_MAX_SECONDS,
    AUDIO_CUE_CAPTURE_MAX_INTRO_SECONDS, AUDIO_CUE_CAPTURE_MAX_OUTRO_SECONDS,
    AUDIO_CUE_PAIR_CONFIDENCE, AUDIO_CUE_PAIR_MIN_BREAK_SECONDS,
    AUDIO_CUE_PAIR_MAX_BREAK_SECONDS, AUDIO_CUE_PAIR_MAX_BREAK_FRACTION,
    AUDIO_CUE_PAIR_ORIENT_WINDOW_SECONDS,
    SILENCE_SNAP_NOISE_DB, SILENCE_SNAP_MIN_DURATION_SECONDS,
    SILENCE_SNAP_MAX_DISTANCE_SECONDS,
    FINGERPRINT_SETTING_RANGES,
    resolve_segment_category_actions_map,
    resolve_segment_override_actions_map, DEFAULT_SEGMENT_OVERRIDE_ACTIONS,
    valid_ad_chapter_title_format,
    resolve_community_sync_categories, DEFAULT_COMMUNITY_SYNC_CATEGORIES_JSON,
    resolve_jit_blocked_user_agents,
    WHISPER_POOL_MAX_REQUESTS_RANGE, WHISPER_POOL_MAX_EPISODES_RANGE,
    PROCESSING_SCHEDULE_DAY_KEYS,
    PARAKEET_PACKAGES, WHISPER_LOCAL_PACKAGES,
)
from utils.community_tags import DEFAULT_SERVER_URL
from utils.culvert_defaults import CULVERT_DEFAULT_SERVER_URL
from secrets_crypto import (
    CryptoUnavailableError, decrypt, encrypt, is_ciphertext,
    REQUEST_HEADER_SETTINGS, SECRET_SETTING_KEYS,
)
from utils.time import is_valid_timezone, resolve_display_timezone, utc_now_iso
from youtube import settings as yt_settings

logger = logging.getLogger(__name__)


def _rate_or_none(value) -> float | None:
    """Float for a finite non-negative number, else None (bools rejected)."""
    if isinstance(value, bool):
        return None
    try:
        rate = float(value)
    except (TypeError, ValueError):
        return None
    return rate if math.isfinite(rate) and rate >= 0 else None


def _valid_notification_timezone(tz: str) -> bool:
    """UTC is always acceptable, even on a host with no tzdata installed."""
    return tz == 'UTC' or is_valid_timezone(tz)


_HHMM_RE = re.compile(r'^([01]\d|2[0-3]):[0-5]\d$')


def _valid_hhmm(value: str) -> bool:
    return isinstance(value, str) and _HHMM_RE.match(value) is not None


def _valid_schedule_days(value: str) -> bool:
    """Non-empty comma list of unique weekday keys."""
    if not isinstance(value, str):
        return False
    days = value.split(',')
    return len(set(days)) == len(days) and all(d in PROCESSING_SCHEDULE_DAY_KEYS for d in days)


def _int_in_range(bounds: tuple[int, int]) -> Callable[[str], bool]:
    """Validator accepting only an integer string inside `bounds`."""
    lo, hi = bounds

    def check(value: str) -> bool:
        try:
            return lo <= int(value) <= hi
        except (TypeError, ValueError):
            return False
    return check


def server_id(db) -> str:
    """The server's identity, created on first use and never changed."""
    return db.get_or_create_setting('client_server_id', str(uuid.uuid4()))


def _gpodder_device_id_valid(value: str) -> bool:
    return isinstance(value, str) and re.fullmatch(r'[\w.-]{1,64}', value) is not None


GPODDER_MAX_TARGET_DEVICES = 20
GENERATED_SETUP_TOKEN_KEY = 'generated_setup_token'
ID_MAX_CHARS = 200


def _resource_id_valid(value: str) -> bool:
    """An id copied from another server: empty, or up to ID_MAX_CHARS characters with no whitespace."""
    return isinstance(value, str) and len(value) <= ID_MAX_CHARS and not any(c.isspace() for c in value)


def _gpodder_devices_valid(value: str) -> bool:
    try:
        devices = json.loads(value)
    except (TypeError, ValueError):
        return False
    return (isinstance(devices, list) and len(devices) <= GPODDER_MAX_TARGET_DEVICES
            and all(_gpodder_device_id_valid(d) for d in devices))


def _float_in_range(bounds: tuple[float, float]) -> Callable[[str], bool]:
    """Validator accepting only a float string inside `bounds`."""
    lo, hi = bounds

    def check(value: str) -> bool:
        try:
            return lo <= float(value) <= hi
        except (TypeError, ValueError):
            return False
    return check


def _positive_decimal(value: str) -> bool:
    try:
        parsed = Decimal(value)
        return parsed.is_finite() and parsed > 0
    except (InvalidOperation, TypeError, ValueError):
        return False


def _first_run_whisper_backend() -> str:
    """Local Whisper; Parakeet when its packages are installed and Whisper's are not, or on macOS."""
    if config.packages_installed(PARAKEET_PACKAGES) and (
            host.is_macos() or not config.packages_installed(WHISPER_LOCAL_PACKAGES)):
        return WHISPER_BACKEND_PARAKEET
    return WHISPER_BACKEND_LOCAL


def _one_of(*values: str) -> Callable[[str], bool]:
    return lambda value: value in values


# Display settings: 'auto' follows the browser locale. week_start lists only the days CLDR uses as a week start.
DATE_FORMAT_VALUES = ('auto', 'mdy', 'dmy', 'iso')
TIME_FORMAT_VALUES = ('auto', '12h', '24h')
WEEK_START_VALUES = ('auto', 'sunday', 'monday', 'saturday', 'friday')
# PUT /settings/ad-detection payload key -> (DB key, allowed values) for plain enum settings.
ENUM_SETTING_FIELDS = {
    'reasoningFallbackLevel': ('reasoning_fallback_level', REASONING_FALLBACK_LEVELS),
    'dateFormat': ('date_format', DATE_FORMAT_VALUES),
    'timeFormat': ('time_format', TIME_FORMAT_VALUES),
    'weekStart': ('week_start', WEEK_START_VALUES),
}

# Default pricing for known Anthropic models (USD per 1M tokens)
# claude-sonnet-5/fable-5/opus-4-8 values from LiteLLM 2026-07-02.
DEFAULT_MODEL_PRICING = {
    'claude-opus-5-6':            {'name': 'Claude Opus 5.6',   'input': 4.0,  'output': 20.0},
    'claude-sonnet-5-6':          {'name': 'Claude Sonnet 5.6', 'input': 2.0,  'output': 10.0},
    'claude-sonnet-5':            {'name': 'Claude Sonnet 5',   'input': 3.0,  'output': 15.0},
    'claude-fable-5':             {'name': 'Claude Fable 5',    'input': 10.0, 'output': 50.0},
    'claude-opus-4-8':            {'name': 'Claude Opus 4.8',   'input': 5.0,  'output': 25.0},
    'claude-opus-4-7':            {'name': 'Claude Opus 4.7',   'input': 5.0,  'output': 25.0},
    'claude-opus-4-6':            {'name': 'Claude Opus 4.6',   'input': 5.0,  'output': 25.0},
    'claude-opus-4-5-20251101':   {'name': 'Claude Opus 4.5',   'input': 5.0,  'output': 25.0},
    'claude-opus-4-1-20250805':   {'name': 'Claude Opus 4.1',   'input': 15.0, 'output': 75.0},
    'claude-opus-4-20250514':     {'name': 'Claude Opus 4',     'input': 15.0, 'output': 75.0},
    'claude-sonnet-4-6':          {'name': 'Claude Sonnet 4.6', 'input': 3.0,  'output': 15.0},
    'claude-sonnet-4-5-20250929': {'name': 'Claude Sonnet 4.5', 'input': 3.0,  'output': 15.0},
    'claude-sonnet-4-20250514':   {'name': 'Claude Sonnet 4',   'input': 3.0,  'output': 15.0},
    'claude-haiku-4-5-20251001':  {'name': 'Claude Haiku 4.5',  'input': 1.0,  'output': 5.0},
}


# ========== Global settings registry ==========
#
# Single source of truth for global settings defaults (replaces four hand-synced
# catalogs that drifted, #301). Four consumers derive from it:
#   1. schema seeding: iter_seed_defaults() (database/schema/__init__.py)
#   2. reset_setting() below
#   3. the bulk reset endpoint key list: AD_RESET_SETTING_KEYS (api/settings/ad_detection.py)
#   4. GET /settings 'defaults' payload: registry_get_default() (api/settings/core.py)
#
# Env-backed keys (ENV_BACKED_SETTINGS) and stage tunables (STAGE_TUNABLE_DEFAULTS)
# keep their own resolution; their entries carry membership flags only.


def _default_system_prompt() -> str:
    from database import DEFAULT_SYSTEM_PROMPT
    return DEFAULT_SYSTEM_PROMPT


def _default_verification_prompt() -> str:
    from database import DEFAULT_VERIFICATION_PROMPT
    return DEFAULT_VERIFICATION_PROMPT


def _default_review_prompt() -> str:
    from database import DEFAULT_REVIEW_PROMPT
    return DEFAULT_REVIEW_PROMPT


def _default_resurrect_prompt() -> str:
    from database import DEFAULT_RESURRECT_PROMPT
    return DEFAULT_RESURRECT_PROMPT


def _default_chapter_prompt() -> str:
    from database import DEFAULT_CHAPTER_PROMPT
    return DEFAULT_CHAPTER_PROMPT


def _default_pattern_cleanup_prompt() -> str:
    from database import DEFAULT_PATTERN_CLEANUP_PROMPT
    return DEFAULT_PATTERN_CLEANUP_PROMPT


def _seed_env_openai_model() -> str | None:
    """OPENAI_MODEL when the operator has set it; no shipped fallback."""
    return os.environ.get('OPENAI_MODEL')


def _payload_max_artwork_bytes() -> int:
    return get_env_backed_int('max_artwork_bytes', floor=MAX_ARTWORK_BYTES_MIN,
                              ceiling=MAX_ARTWORK_BYTES_MAX, settings={})


def _payload_session_lifetime_hours() -> int:
    return get_env_backed_int('session_lifetime_hours', settings={})


def _payload_session_remember_days() -> int:
    return get_env_backed_int('session_remember_days', settings={})


def _payload_reviewer_audio_padding() -> int:
    return get_env_backed_int('reviewer_audio_padding_seconds', settings={})


def _payload_max_rss_bytes() -> int:
    return get_env_backed_int('max_rss_bytes', floor=MAX_RSS_BYTES_MIN,
                              settings={})


def _payload_max_audio_download_mb() -> int:
    return get_env_backed_int('max_audio_download_mb',
                              floor=MAX_AUDIO_DOWNLOAD_MB_MIN, settings={})


def _payload_segment_category_actions() -> dict[str, str]:
    return resolve_segment_category_actions_map(
        registry_default('segment_category_actions'))


def _payload_segment_override_actions() -> dict[str, str]:
    return resolve_segment_override_actions_map(
        registry_default('segment_override_actions'))


def _payload_community_sync_categories() -> list[str]:
    return resolve_community_sync_categories(
        registry_default('community_sync_categories'))


def _payload_jit_blocked_user_agents() -> list[str]:
    return resolve_jit_blocked_user_agents(registry_default('jit_blocked_user_agents'))


@dataclass(frozen=True)
class SettingSpec:
    """One global setting.

    default:        static DB-string default.
    env:            env var consulted by registry_default() before `default`.
    env_blank_is_unset: `os.environ.get(env) or default` semantics (blank env falls
                    through to `default`).
    env_unset_default: default used only while `env` is not set; a set env var still resolves normally.
    factory:        lazy default (prompts, operator env models); wins over
                    env/default. None skips seeding and clears the row at reset.
    reset_factory:  reset-time override when reset must differ from the seed-time
                    default (e.g. env-backed timeouts that re-read the env var).
    secret:         reset clears via clear_secret (SECRET_SETTING_KEYS).
    stage_tunable:  reset clears the row; DB > env > default at read time.
    env_backed:     ENV_BACKED_SETTINGS owns the default (env var, fallback,
                    validator) via resolve_env_backed_default(key), so these specs
                    carry no default/env of their own.
    seeded:         _seed_default_settings inserts this key.
    run_state:      instance-local run state of a sync integration: not exported, not in the demo snapshot.
    resettable:     False = reset_setting() refuses. feed_auth_key and the
                    *_prompt_override keys are deliberately not resettable; check
                    the original exclusion rationale before flipping.
    in_ad_reset:    member of the bulk POST /settings/ad-detection/reset list.
    in_youtube_reset: member of the POST /settings/youtube/reset list.
    payload_key:    camelCase name in the GET /settings 'defaults' block
                    (None = absent from it).
    payload_kind:   coercion for the defaults block: str|bool|int|float.
    payload_factory: overrides payload_kind coercion entirely.
    refresh_default: re-seed from the shipped default on startup while the row is
                    still is_default, so installs pick up a changed shipped default.
                    A user-edited row (is_default = 0) is never touched.
    validator:      checked against the resolved `env` value only; a failing value
                    is ignored (falls back to `default`) with one warning log.
    """
    default: str | None = None
    env: str | None = None
    env_blank_is_unset: bool = False
    env_unset_default: Callable[[], str] | None = None
    factory: Callable[[], str] | None = None
    reset_factory: Callable[[], str] | None = None
    secret: bool = False
    stage_tunable: bool = False
    env_backed: bool = False
    seeded: bool = False
    resettable: bool = True
    run_state: bool = False
    in_ad_reset: bool = False
    in_youtube_reset: bool = False
    payload_key: str | None = None
    payload_kind: str = 'str'
    payload_factory: Callable[[], Any] | None = None
    refresh_default: bool = False
    validator: Callable[[str], bool] | None = None
    # Declared limits; also the validator, the API payload check and GET's min/max/options.
    constraint: SettingConstraint | None = None

    def __post_init__(self):
        if self.constraint is not None and self.validator is None:
            object.__setattr__(self, 'validator', self.constraint.stored_valid)


SETTINGS_REGISTRY: dict[str, SettingSpec] = {
    # Prompts
    'system_prompt': SettingSpec(
        factory=_default_system_prompt, seeded=True, in_ad_reset=True,
        refresh_default=True,
        payload_key='systemPrompt'),
    'verification_prompt': SettingSpec(
        factory=_default_verification_prompt, seeded=True, in_ad_reset=True,
        refresh_default=True,
        payload_key='verificationPrompt'),
    'review_prompt': SettingSpec(
        factory=_default_review_prompt, seeded=True, refresh_default=True,
        payload_key='reviewPrompt'),
    'resurrect_prompt': SettingSpec(
        factory=_default_resurrect_prompt, seeded=True, refresh_default=True,
        payload_key='resurrectPrompt'),
    'chapter_prompt': SettingSpec(
        factory=_default_chapter_prompt, seeded=True, refresh_default=True,
        payload_key='chapterPrompt'),
    'pattern_cleanup_prompt': SettingSpec(
        factory=_default_pattern_cleanup_prompt, seeded=True, refresh_default=True,
        payload_key='patternCleanupPrompt'),
    # Per-pass prompt overrides: intentionally NOT resettable via
    # reset_setting (reset_prompts_only clears them explicitly; empty string
    # is the no-override default state, not a registry default).
    'system_prompt_override': SettingSpec(resettable=False),
    'verification_prompt_override': SettingSpec(resettable=False),
    'review_prompt_override': SettingSpec(resettable=False),
    'resurrect_prompt_override': SettingSpec(resettable=False),
    'chapter_prompt_override': SettingSpec(resettable=False),

    # Models: no shipped default, seed/reset only from operator env
    'claude_model': SettingSpec(
        factory=_seed_env_openai_model, seeded=True, in_ad_reset=True,
        payload_key='claudeModel', payload_kind='str', default=None),
    'verification_model': SettingSpec(
        factory=_seed_env_openai_model, seeded=True, in_ad_reset=True,
        payload_key='verificationModel', payload_kind='str', default=None),
    'chapters_model': SettingSpec(
        factory=_seed_env_openai_model, seeded=True, in_ad_reset=True,
        payload_key='chaptersModel', payload_kind='str', default=None),

    # Per-phase LLM provider routing (see llm_route.py): each stage picks a slot
    # (primary/secondary), not a provider type. Unset means primary; verification
    # and chapters follow detection's slot via the same_as_detection sentinel.
    'detection_provider': SettingSpec(default=None, seeded=True),
    'verification_provider': SettingSpec(default=None, seeded=True),
    'chapters_provider': SettingSpec(default=None, seeded=True),

    # Secondary provider: an optional second full provider config, disabled by
    # default; a stage using the 'secondary' slot while false falls back to primary
    # (see llm_route.py). Its api key lives in SECRET_SETTING_KEYS.
    'secondary_provider_enabled': SettingSpec(
        default='false', seeded=True, resettable=False,
        payload_key='secondaryProviderEnabled', payload_kind='bool'),
    'secondary_provider': SettingSpec(
        default=None, seeded=True, in_ad_reset=True,
        payload_key='secondaryProvider',
        validator=_one_of(PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER,
                           PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OLLAMA,
                           *SYSTEMONE_PROVIDERS)),
    'secondary_provider_base_url': SettingSpec(
        default=DEFAULT_OPENAI_BASE_URL, seeded=True, in_ad_reset=True,
        payload_key='secondaryProviderBaseUrl'),

    # Provider failover settings.
    'failover_llm_enabled': SettingSpec(
        default='false', seeded=True, resettable=False,
        payload_key='failoverLlmEnabled', payload_kind='bool'),
    'failover_llm_provider': SettingSpec(
        default=None, seeded=True,
        payload_key='failoverLlmProvider',
        validator=_one_of(PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER,
                           PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OLLAMA)),
    'failover_llm_base_url': SettingSpec(
        default=DEFAULT_OPENAI_BASE_URL, seeded=True,
        payload_key='failoverLlmBaseUrl'),
    'failover_llm_timeout_seconds': SettingSpec(
        default=None, seeded=True, payload_key='failoverLlmTimeoutSeconds',
        payload_kind='int'),
    'failover_llm_max_retries': SettingSpec(
        default=None, seeded=True, payload_key='failoverLlmMaxRetries',
        payload_kind='int'),
    'failover_llm_detection_model': SettingSpec(
        default='', seeded=True, payload_key='failoverLlmDetectionModel'),
    'failover_llm_review_model': SettingSpec(
        default='', seeded=True, payload_key='failoverLlmReviewModel'),
    'failover_llm_verification_model': SettingSpec(
        default='', seeded=True, payload_key='failoverLlmVerificationModel'),
    'failover_llm_chapters_model': SettingSpec(
        default='', seeded=True, payload_key='failoverLlmChaptersModel'),
    # Pattern cleanup: DB-only. Blank provider/model inherit detection.
    'pattern_cleanup_enabled': SettingSpec(
        default='false', payload_key='patternCleanupEnabled', payload_kind='bool'),
    'pattern_cleanup_auto_apply_new': SettingSpec(
        default='false', payload_key='patternCleanupAutoApplyNew', payload_kind='bool'),
    'pattern_cleanup_cron': SettingSpec(
        default='0 4 * * 0', payload_key='patternCleanupCron'),
    'pattern_cleanup_batch_size': SettingSpec(
        default='25', payload_key='patternCleanupBatchSize', payload_kind='int'),
    'pattern_cleanup_unused_days': SettingSpec(
        default='90', payload_key='patternCleanupUnusedDays', payload_kind='int'),
    'pattern_cleanup_provider': SettingSpec(default=None, payload_key='patternCleanupProvider'),
    'pattern_cleanup_model': SettingSpec(default=None, payload_key='patternCleanupModel'),
    # Set when scheduling turns on so the next run waits for a cron slot after it.
    'pattern_cleanup_schedule_anchor': SettingSpec(resettable=False),
    'failover_whisper_enabled': SettingSpec(
        default='false', seeded=True, resettable=False,
        payload_key='failoverWhisperEnabled', payload_kind='bool'),
    'failover_whisper_backend': SettingSpec(
        default='openai-api', seeded=True, payload_key='failoverWhisperBackend',
        validator=_one_of(WHISPER_BACKEND_LOCAL, WHISPER_BACKEND_API,
                          WHISPER_BACKEND_PARAKEET, WHISPER_BACKEND_MLX)),
    'failover_whisper_model': SettingSpec(
        default='', seeded=True, payload_key='failoverWhisperModel'),
    'failover_whisper_api_base_url': SettingSpec(
        default='', seeded=True, payload_key='failoverWhisperApiBaseUrl'),
    'failover_whisper_api_model': SettingSpec(
        default='whisper-1', seeded=True, payload_key='failoverWhisperApiModel'),
    'failover_whisper_api_timeout_seconds': SettingSpec(
        default='600', seeded=True, payload_key='failoverWhisperApiTimeoutSeconds',
        payload_kind='int'),
    'failover_whisper_max_attempts': SettingSpec(
        default=None, seeded=True, payload_key='failoverWhisperMaxAttempts',
        payload_kind='int', validator=_int_in_range((1, 10))),
    'failover_whisper_language': SettingSpec(
        default='', seeded=True, payload_key='failoverWhisperLanguage'),
    'failover_probe_interval_minutes': SettingSpec(
        default='5', seeded=True, validator=_int_in_range((1, 60)),
        payload_key='failoverProbeIntervalMinutes', payload_kind='int'),
    'failover_recovery_probes': SettingSpec(
        default='3', seeded=True, validator=_int_in_range((1, 10)),
        payload_key='failoverRecoveryProbes', payload_kind='int'),
    # Blank per-slot LLM overrides use the provider-type default.
    'llm_timeout_seconds': SettingSpec(
        default=None, seeded=True, payload_key='providerATimeoutSeconds',
        payload_kind='float'),
    'llm_max_retries': SettingSpec(
        default=None, seeded=True, payload_key='providerAMaxRetries',
        payload_kind='int'),
    'secondary_llm_timeout_seconds': SettingSpec(
        default=None, seeded=True, payload_key='providerBTimeoutSeconds',
        payload_kind='float'),
    'secondary_llm_max_retries': SettingSpec(
        default=None, seeded=True, payload_key='providerBMaxRetries',
        payload_kind='int'),
    'whisper_max_attempts': SettingSpec(
        default='2', seeded=True, in_ad_reset=True,
        validator=_int_in_range((1, 10)),
        payload_key='whisperMaxAttempts', payload_kind='int'),

    # Ad reviewer (seeded; only the prompts are resettable)
    'enable_ad_review': SettingSpec(
        default='true', seeded=True, resettable=False,
        payload_key='enableAdReview', payload_kind='bool'),
    'review_model': SettingSpec(
        default='same_as_pass', seeded=True, resettable=False,
        payload_key='reviewModel'),
    'review_provider': SettingSpec(
        default='same_as_pass', seeded=True, resettable=False,
        payload_key='reviewProvider'),
    'review_max_boundary_shift': SettingSpec(
        default=str(REVIEW_MAX_BOUNDARY_SHIFT_DEFAULT), seeded=True, resettable=False,
        payload_key='reviewMaxBoundaryShift', payload_kind='int'),

    # General processing
    'retention_period_minutes': SettingSpec(
        default='1440', env='RETENTION_PERIOD', seeded=True),
    'keep_original_audio': SettingSpec(
        default='true', seeded=True, resettable=False),
    'stream_jit_enabled': SettingSpec(
        env_backed=True, seeded=True, resettable=False,
        payload_key='streamJitEnabled',
        payload_factory=lambda: coerce_bool_setting(
            resolve_env_backed_default('stream_jit_enabled'))),
    'stream_followup_enabled': SettingSpec(
        env_backed=True, seeded=True, resettable=False,
        payload_key='streamFollowupEnabled',
        payload_factory=lambda: coerce_bool_setting(
            resolve_env_backed_default('stream_followup_enabled'))),
    'stream_bitrate': SettingSpec(
        env_backed=True, seeded=True, resettable=False,
        payload_key='streamBitrate',
        payload_factory=lambda: resolve_env_backed_default('stream_bitrate')),
    'stream_chunk_seconds': SettingSpec(
        env_backed=True, seeded=True, resettable=False,
        payload_key='streamChunkSeconds',
        payload_factory=lambda: int(resolve_env_backed_default('stream_chunk_seconds')),
        constraint=SETTING_CONSTRAINTS['stream_chunk_seconds']),
    'stream_first_chunk_seconds': SettingSpec(
        env_backed=True, seeded=True, resettable=False,
        payload_key='streamFirstChunkSeconds',
        payload_factory=lambda: int(resolve_env_backed_default('stream_first_chunk_seconds')),
        constraint=SETTING_CONSTRAINTS['stream_first_chunk_seconds']),
    'stream_slots': SettingSpec(
        env_backed=True, seeded=True, resettable=False,
        payload_key='streamSlots',
        payload_factory=lambda: int(resolve_env_backed_default('stream_slots')),
        constraint=SETTING_CONSTRAINTS['stream_slots']),
    'stream_holds_per_worker': SettingSpec(
        env_backed=True, seeded=True, resettable=False,
        payload_key='streamHoldsPerWorker',
        payload_factory=lambda: int(resolve_env_backed_default('stream_holds_per_worker')),
        constraint=SETTING_CONSTRAINTS['stream_holds_per_worker']),
    'episode_stream_player_enabled': SettingSpec(
        default='false', seeded=True, resettable=False,
        payload_key='episodeStreamPlayerEnabled', payload_kind='bool'),
    'offline_queue_enabled': SettingSpec(
        default='false', seeded=True, resettable=False),
    'offline_queue_ttl_hours': SettingSpec(
        default='48', seeded=True, resettable=False),
    # Weekly processing window (#992); read through processing_schedule.
    'processing_schedule_enabled': SettingSpec(
        default='false', seeded=True, resettable=False,
        validator=_one_of('true', 'false')),
    'processing_schedule_start': SettingSpec(
        default='00:00', seeded=True, resettable=False, validator=_valid_hhmm),
    'processing_schedule_end': SettingSpec(
        default='06:00', seeded=True, resettable=False, validator=_valid_hhmm),
    'processing_schedule_days': SettingSpec(
        default=','.join(PROCESSING_SCHEDULE_DAY_KEYS), seeded=True,
        resettable=False, validator=_valid_schedule_days),
    # Rate-limit queue hold (#696). hold_until is ephemeral runtime state
    # written by the failure handler and cleared on release; not seeded and
    # not exposed through the general settings payload.
    'rate_limit_hold_enabled': SettingSpec(
        default='false', seeded=True, resettable=False),
    # Rate-limit hold probe: re-checks an active hold instead of waiting out
    # the provider's stated reset, which can be wrong in either direction.
    'llm_usage_url': SettingSpec(
        default='', env='LLM_USAGE_URL', seeded=True, resettable=False),
    'rate_limit_probe_minutes': SettingSpec(
        default='5', env='RATE_LIMIT_PROBE_MINUTES', seeded=True, resettable=False,
        validator=_int_in_range((0, 60))),
    'provider_budget_enabled': SettingSpec(
        default='false', seeded=True, resettable=False,
        validator=_one_of('true', 'false')),
    'provider_budget_daily_limit_microusd': SettingSpec(
        default='0', seeded=True, resettable=False,
        validator=_int_in_range((0, 1_000_000_000_000))),
    'provider_budget_max_reservations': SettingSpec(
        default='1', seeded=True, resettable=False,
        validator=_int_in_range((1, 64))),
    'provider_budget_unknown_cost': SettingSpec(
        default='deny', seeded=True, resettable=False,
        validator=_one_of('deny', 'allow', 'reserve')),
    'provider_budget_unknown_reserve_microusd': SettingSpec(
        default='0', seeded=True, resettable=False,
        validator=_int_in_range((0, 1_000_000_000_000))),
    'provider_budget_display_currency': SettingSpec(
        default='USD', seeded=True, resettable=False,
        validator=lambda value: (
            isinstance(value, str) and len(value) == 3 and value.isascii()
            and value.isupper() and value.isalpha())),
    'provider_budget_fx_rate': SettingSpec(
        default='1', seeded=True, resettable=False, validator=_positive_decimal),
    'provider_budget_fx_source_date': SettingSpec(
        default='', seeded=True, resettable=False),
    'provider_budget_fx_fetched_at': SettingSpec(
        default='', seeded=True, resettable=False),
    'processing_soft_timeout_seconds': SettingSpec(
        default='3600', env='PROCESSING_SOFT_TIMEOUT', seeded=True,
        resettable=False),
    'processing_hard_timeout_seconds': SettingSpec(
        default='7200', env='PROCESSING_HARD_TIMEOUT', seeded=True,
        resettable=False),
    'max_feed_episodes': SettingSpec(
        default='300', seeded=True, resettable=False,
        payload_key='maxFeedEpisodes', payload_kind='int'),
    # Global per-category segment action overrides (issue #565): JSON map of
    # category -> action; unset categories fall back to DEFAULT_SEGMENT_ACTION.
    'segment_category_actions': SettingSpec(
        default='{}', seeded=True, resettable=False,
        payload_key='segmentCategoryActions',
        payload_factory=_payload_segment_category_actions),
    # Global segment action override rows: JSON map of known_pattern/inserted_ad -> action for
    # markers whose category resolves to keep or mark; 'category' leaves the category's action.
    # The segment_override_actions_from_differential_v1 migration folds a stored
    # dai_differential_overrides_keep into inserted_ad.
    'segment_override_actions': SettingSpec(
        default=json.dumps(DEFAULT_SEGMENT_OVERRIDE_ACTIONS), seeded=True, resettable=False,
        payload_key='segmentOverrideActions',
        payload_factory=_payload_segment_override_actions),
    # Per-category community-sync acceptance: JSON list of accepted
    # categories. Default is every SEGMENT_CATEGORIES entry so an upgrade
    # with an unset row imports exactly as before this setting existed.
    'community_sync_categories': SettingSpec(
        default=DEFAULT_COMMUNITY_SYNC_CATEGORIES_JSON, seeded=True,
        resettable=False, payload_key='communitySyncCategories',
        payload_factory=_payload_community_sync_categories),
    # Agents that must never trigger just-in-time processing. Empty by
    # default so an upgrade changes nothing until an operator opts in.
    'jit_blocked_user_agents': SettingSpec(
        default='[]', seeded=True, resettable=False,
        payload_key='jitBlockedUserAgents',
        payload_factory=_payload_jit_blocked_user_agents),
    'rss_refresh_interval_minutes': SettingSpec(
        default='15', seeded=True, resettable=False,
        payload_key='rssRefreshIntervalMinutes', payload_kind='int'),
    # Adaptive per-feed refresh: healthy feeds are checked between the global
    # interval (floor) and this maximum, based on how each feed publishes.
    'adaptive_refresh_enabled': SettingSpec(
        default='true', seeded=True, resettable=False,
        payload_key='adaptiveRefreshEnabled', payload_kind='bool'),
    'adaptive_refresh_max_minutes': SettingSpec(
        default='60', seeded=True, resettable=False,
        payload_key='adaptiveRefreshMaxMinutes', payload_kind='int'),
    # Days without a served-RSS request before a feed stops auto-processing
    # new episodes; 0 (default) turns dormancy off.
    'dormant_feed_days': SettingSpec(
        default='0', seeded=True, resettable=False,
        payload_key='dormantFeedDays', payload_kind='int'),
    # Queue boost sizes (#625). Manual covers single-episode user actions
    # (reprocess, JIT play); bulk covers Reprocess All and segment re-renders and
    # defaults to 0 so backlog work cannot starve them.
    'queue_manual_boost': SettingSpec(
        default='20', seeded=True, resettable=False,
        payload_key='queueManualBoost', payload_kind='int'),
    'queue_fresh_boost': SettingSpec(
        default='5', seeded=True, resettable=False,
        payload_key='queueFreshBoost', payload_kind='int'),
    'queue_bulk_boost': SettingSpec(
        default='0', seeded=True, resettable=False,
        payload_key='queueBulkBoost', payload_kind='int'),
    # Order of a feed's queued episodes within one priority; a feed's own
    # queue_order column overrides it. 'queued' keeps today's order.
    'queue_order': SettingSpec(
        default='queued', seeded=True, in_ad_reset=True,
        payload_key='queueOrder', constraint=SETTING_CONSTRAINTS['queue_order']),
    # Policy for deleting prior corrections on user-requested reruns: keep, delete, auto.
    'reprocess_corrections_policy': SettingSpec(
        default='keep', seeded=True, in_ad_reset=True,
        payload_key='reprocessCorrectionsPolicy',
        constraint=SETTING_CONSTRAINTS['reprocess_corrections_policy']),
    'podping_enabled': SettingSpec(
        default='false', seeded=True, resettable=False,
        payload_key='podpingEnabled', payload_kind='bool'),
    'podping_nodes': SettingSpec(default=None, resettable=False),
    'only_expose_processed_default': SettingSpec(
        default='false', seeded=True, resettable=False,
        payload_key='onlyExposeProcessedDefault', payload_kind='bool'),
    'feed_itunes_block': SettingSpec(
        default='true', seeded=True, resettable=False,
        payload_key='feedItunesBlock', payload_kind='bool'),
    'require_manual_approval_default': SettingSpec(
        default='false', seeded=True, resettable=False,
        payload_key='requireManualApprovalDefault', payload_kind='bool'),
    'whats_new_on_upgrade': SettingSpec(
        default='true', seeded=True, resettable=False,
        payload_key='whatsNewOnUpgrade', payload_kind='bool'),
    # Global default for show-segment (intro/outro/recap) detection. Per-feed
    # detect_show_segments (INTEGER) stays NULL = inherit this, 0 = explicit
    # off, 1 = explicit on; existing rows keep whatever they already stored.
    'detect_show_segments': SettingSpec(
        default='0', seeded=True, resettable=False,
        payload_key='detectShowSegments', payload_kind='bool'),
    # Global default for removing short host asks and sponsor thanks. Per-feed
    # snip_short_asks (INTEGER): NULL inherits this, 0 off, 1 on.
    'snip_short_asks': SettingSpec(
        default='0', seeded=True, resettable=False,
        payload_key='snipShortAsks', payload_kind='bool'),
    # Global default for holding uncertain detections for review. Per-feed
    # hold_for_review (INTEGER): NULL inherits this, 0 off, 1 on.
    'hold_for_review': SettingSpec(
        default='0', seeded=True, resettable=False,
        payload_key='holdForReview', payload_kind='bool'),
    # Global default: word-gap snap, sparse-hole repair, edge fade. Off keeps cut edges as before.
    'precise_cut_edges': SettingSpec(
        default='false', seeded=True, resettable=False,
        payload_key='preciseCutEdges', payload_kind='bool'),
    # Seed-sponsors toggles (issue: hushpod adoption). One per prompt that
    # takes the dynamic sponsor block; off renders that prompt with an empty
    # {sponsor_database}. All default on to preserve current behavior.
    'seed_sponsors_detection': SettingSpec(
        default='true', seeded=True, resettable=False,
        payload_key='seedSponsorsDetection', payload_kind='bool'),
    'seed_sponsors_verification': SettingSpec(
        default='true', seeded=True, resettable=False,
        payload_key='seedSponsorsVerification', payload_kind='bool'),
    'seed_sponsors_reviewer': SettingSpec(
        default='true', seeded=True, resettable=False,
        payload_key='seedSponsorsReviewer', payload_kind='bool'),
    'seed_sponsors_resurrect': SettingSpec(
        default='true', seeded=True, resettable=False,
        payload_key='seedSponsorsResurrect', payload_kind='bool'),
    # Cross-episode text recurrence hint (off until benchmarked).
    'text_recurrence_hints': SettingSpec(
        default='false', seeded=True, resettable=False,
        payload_key='textRecurrenceHints', payload_kind='bool'),
    # Experimental: LLM addresses ads by transcript segment id instead of
    # absolute timestamps. Default preserves current behavior; the benchmark
    # A/B (F0.5) decides whether the default ever flips.
    'ad_addressing_mode': SettingSpec(
        default='timestamps', seeded=True, resettable=False,
        payload_key='adAddressingMode'),
    # Whether the RSS-refresh enqueue path boosts episodes published within
    # FRESH_WINDOW_HOURS ahead of the rest of the auto-process queue.
    'process_new_episodes_first': SettingSpec(
        default='1', seeded=True, resettable=False,
        payload_key='processNewEpisodesFirst', payload_kind='bool'),
    'volume_threshold_db': SettingSpec(
        default='3.0', seeded=True, resettable=False,
        payload_key='volumeThresholdDb', payload_kind='float',
        constraint=SETTING_CONSTRAINTS['volume_threshold_db']),
    'transition_threshold_db': SettingSpec(
        default='3.5', seeded=True, resettable=False,
        payload_key='transitionThresholdDb', payload_kind='float',
        constraint=SETTING_CONSTRAINTS['transition_threshold_db']),
    'min_cut_confidence': SettingSpec(
        default='0.80', seeded=True, in_ad_reset=True,
        payload_key='minCutConfidence', payload_kind='float'),
    'vtt_transcripts_enabled': SettingSpec(
        default='true', seeded=True, in_ad_reset=True,
        payload_key='vttTranscriptsEnabled', payload_kind='bool'),
    'chapters_enabled': SettingSpec(
        default='true', seeded=True, in_ad_reset=True,
        payload_key='chaptersEnabled', payload_kind='bool'),
    'chapters_mode': SettingSpec(
        default='auto', seeded=True, in_ad_reset=True,
        payload_key='chaptersMode', validator=_one_of('auto', 'generate', 'off')),
    'chapters_in_notes': SettingSpec(
        default='false', seeded=True, in_ad_reset=True,
        payload_key='chaptersInNotes', payload_kind='bool'),
    'review_links_in_notes': SettingSpec(
        default='false', seeded=True, in_ad_reset=True,
        payload_key='reviewLinksInNotes', payload_kind='bool'),
    'processing_summary_in_notes': SettingSpec(
        default='false', seeded=True, in_ad_reset=True,
        payload_key='processingSummaryInNotes', payload_kind='bool'),
    'use_publisher_assets': SettingSpec(
        default='false', seeded=True, in_ad_reset=True,
        payload_key='usePublisherAssets', payload_kind='bool'),
    'skip_second_pass': SettingSpec(
        default='false', seeded=True, in_ad_reset=True,
        payload_key='skipSecondPass', payload_kind='bool'),
    'transcript_differential_enabled': SettingSpec(
        default='true', seeded=True, in_ad_reset=True,
        payload_key='transcriptDifferentialEnabled', payload_kind='bool'),
    'differential_fetch_mode': SettingSpec(
        default='auto', seeded=True, in_ad_reset=True,
        payload_key='differentialFetchMode',
        validator=_one_of('auto', 'on', 'off')),
    # Ad chapters: publish marked segments as skippable chapters. The enable
    # toggle/category list are retired (mark_action_from_ad_chapters_v1, 2.98.0).
    'ad_chapters_include_held': SettingSpec(
        default='false', seeded=True, in_ad_reset=True,
        payload_key='adChaptersIncludeHeld', payload_kind='bool'),
    'ad_chapter_title_format': SettingSpec(
        default='Ad: {label}', seeded=True, in_ad_reset=True,
        payload_key='adChapterTitleFormat',
        validator=valid_ad_chapter_title_format),
    'ad_chapter_held_title_format': SettingSpec(
        default='Possible ad: {label}', seeded=True, in_ad_reset=True,
        payload_key='adChapterHeldTitleFormat',
        validator=valid_ad_chapter_title_format),
    'ad_chapter_resume_title': SettingSpec(
        default='Show', seeded=True, in_ad_reset=True,
        payload_key='adChapterResumeTitle'),
    'ad_chapter_min_confidence': SettingSpec(
        default='0.9', seeded=True, in_ad_reset=True,
        payload_key='adChapterMinConfidence', payload_kind='float',
        validator=_float_in_range((0.0, 1.0))),
    'pricing_source_mode': SettingSpec(
        default='auto', in_ad_reset=True,
        payload_key='pricingSourceMode'),
    # feed_auth_key is deliberately not resettable: reset must never wipe a
    # live key (rotation is an explicit action).
    'feed_auth_key': SettingSpec(resettable=False),
    # Account identities in force before the provider was set to none.
    'llm_pre_none_identity': SettingSpec(resettable=False),
    # positional_prior_enabled has a GET default but no reset path today.
    'positional_prior_enabled': SettingSpec(
        default='false', resettable=False,
        payload_key='positionalPriorEnabled', payload_kind='bool'),

    # Audio output
    'audio_replacement_sound_enabled': SettingSpec(
        default=str(DEFAULT_AUDIO_REPLACEMENT_SOUND_ENABLED).lower(),
        seeded=True, in_ad_reset=True,
        payload_key='audioReplacementSoundEnabled', payload_kind='bool'),
    'audio_mp3_stream_copy_enabled': SettingSpec(
        default=str(DEFAULT_AUDIO_MP3_STREAM_COPY_ENABLED).lower(),
        seeded=True, in_ad_reset=True,
        payload_key='audioMp3StreamCopyEnabled', payload_kind='bool'),
    'audio_normalize_enabled': SettingSpec(
        default='false', seeded=True, in_ad_reset=True,
        payload_key='audioNormalizeEnabled', payload_kind='bool'),
    'audio_normalize_intensity': SettingSpec(
        default='normal', seeded=True, in_ad_reset=True,
        payload_key='audioNormalizeIntensity'),

    # Transcription (seed uses the static default; reset honors env)
    'whisper_api_timeout_seconds': SettingSpec(
        default='600', seeded=True, in_ad_reset=True,
        reset_factory=lambda: os.environ.get('WHISPER_API_TIMEOUT', '600'),
        payload_key='whisperApiTimeoutSeconds', payload_kind='int'),
    'local_model_idle_unload_seconds': SettingSpec(
        default=str(LOCAL_MODEL_IDLE_UNLOAD_SECONDS_DEFAULT), seeded=True, in_ad_reset=True,
        refresh_default=True,
        payload_key='localModelIdleUnloadSeconds', payload_kind='int'),
    'transcribe_max_chunk_seconds': SettingSpec(
        default='600', seeded=True, in_ad_reset=True,
        reset_factory=lambda: os.environ.get('TRANSCRIBE_MAX_CHUNK_SECONDS', '600'),
        payload_key='transcribeMaxChunkSeconds', payload_kind='int'),
    'transcribe_concurrent_chunks': SettingSpec(
        default='4', seeded=True, in_ad_reset=True,
        reset_factory=lambda: os.environ.get('TRANSCRIBE_CONCURRENT_CHUNKS', '4'),
        payload_key='transcribeConcurrentChunks', payload_kind='int'),
    'transcribe_chunk_overlap_seconds': SettingSpec(
        default='30', seeded=True, in_ad_reset=True,
        reset_factory=lambda: os.environ.get('TRANSCRIBE_CHUNK_OVERLAP_SECONDS', '30'),
        payload_key='transcribeChunkOverlapSeconds', payload_kind='int'),
    # Unseeded: an install only has these rows once an operator wrote them.
    'tail_retranscribe_min_seconds': SettingSpec(
        default=str(TAIL_RETRANSCRIBE_MIN_SECONDS), in_ad_reset=True,
        payload_key='tailRetranscribeMinSeconds', payload_kind='float',
        constraint=SETTING_CONSTRAINTS['tail_retranscribe_min_seconds']),
    'tail_retranscribe_max_seconds': SettingSpec(
        default=str(TAIL_RETRANSCRIBE_MAX_SECONDS), in_ad_reset=True,
        payload_key='tailRetranscribeMaxSeconds', payload_kind='float',
        constraint=SETTING_CONSTRAINTS['tail_retranscribe_max_seconds']),
    'whisper_device': SettingSpec(
        env_backed=True, in_ad_reset=True, payload_key='whisperDevice',
        constraint=SETTING_CONSTRAINTS['whisper_device']),
    'gpu_transcribe_max_concurrent': SettingSpec(
        env_backed=True, in_ad_reset=True, payload_key='gpuTranscribeMaxConcurrent', payload_kind='int',
        constraint=SETTING_CONSTRAINTS['gpu_transcribe_max_concurrent']),
    'community_snapshots_keep': SettingSpec(
        default=str(COMMUNITY_SNAPSHOTS_KEEP_MAX), seeded=True, resettable=False,
        constraint=SETTING_CONSTRAINTS['community_snapshots_keep']),
    'community_server_url': SettingSpec(
        default=DEFAULT_SERVER_URL, resettable=False,
        constraint=SETTING_CONSTRAINTS['community_server_url']),
    'culvert_enabled': SettingSpec(
        default='false', seeded=True, resettable=False,
        constraint=SETTING_CONSTRAINTS['culvert_enabled']),
    'culvert_server_url': SettingSpec(
        default=CULVERT_DEFAULT_SERVER_URL, resettable=False,
        constraint=SETTING_CONSTRAINTS['culvert_server_url']),
    **{key: SettingSpec(resettable=False, run_state=True) for key in (
        'culvert_status', 'culvert_rotate_request', 'culvert_reconnect_request')},
    'community_sync_frequency': SettingSpec(
        default='daily', seeded=True, resettable=False,
        constraint=SETTING_CONSTRAINTS['community_sync_frequency']),
    'community_sync_slot': SettingSpec(
        resettable=False, constraint=SETTING_CONSTRAINTS['community_sync_slot']),
    'community_consent': SettingSpec(
        resettable=False, constraint=SETTING_CONSTRAINTS['community_consent']),
    'community_sync_cursor': SettingSpec(default='0', resettable=False, run_state=True),
    **{key: SettingSpec(resettable=False, run_state=True) for key in (
        'community_sync_full_pending', 'community_sync_last_success_at', 'community_sync_last_changed',
        'community_sync_retry_at', 'community_ad_scopes_version', 'community_sync_languages',
        'community_server_reachable', 'community_server_checked_at', 'community_server_contract', 'community_server_contract_checked_at',
        'community_server_hold_until', 'community_server_hold_since', 'community_server_changed')},
    # gPodder sync: user settings are seeded, run state is not; the route names the API fields.
    **{key: SettingSpec(default=default, seeded=True, validator=validator, constraint=SETTING_CONSTRAINTS.get(key))
       for key, default, validator in (
           ('gpodder_enabled', 'false', _one_of('true', 'false')),
           ('gpodder_server_url', '', None),
           ('gpodder_username', '', None),
           ('gpodder_device_id', 'minuspod', _gpodder_device_id_valid),
           ('gpodder_target_devices', '[]', _gpodder_devices_valid),
           ('gpodder_sync_subscribed', 'true', _one_of('true', 'false')),
           ('gpodder_sync_youtube', 'true', _one_of('true', 'false')),
           ('gpodder_sync_local', 'false', _one_of('true', 'false')),
           ('gpodder_sync_recents', 'false', _one_of('true', 'false')),
           ('gpodder_replace_originals', 'false', _one_of('true', 'false')),
           ('gpodder_address', 'local', _one_of('local', 'remote')),
           ('gpodder_settle_seconds', '30', None),
           ('gpodder_full_check_hours', '24', None))},
    **{key: SettingSpec(resettable=False, run_state=True) for key in (
        'gpodder_change_seq', 'gpodder_changed_at', 'gpodder_synced_seq', 'gpodder_identity',
        'gpodder_last_success_at', 'gpodder_last_error', 'gpodder_attempts',
        'gpodder_next_attempt_at', 'gpodder_device_registered', 'gpodder_last_check_at')},
    # Audiobookshelf sync: user settings are seeded, run state is not; the route names the API fields.
    **{key: SettingSpec(default=default, seeded=True, validator=validator, constraint=SETTING_CONSTRAINTS.get(key))
       for key, default, validator in (
           ('abs_enabled', 'false', _one_of('true', 'false')),
           ('abs_server_url', '', None),
           ('abs_library_id', '', _resource_id_valid),
           ('abs_folder_id', '', _resource_id_valid),
           ('abs_sync_subscribed', 'true', _one_of('true', 'false')),
           ('abs_sync_youtube', 'true', _one_of('true', 'false')),
           ('abs_sync_local', 'false', _one_of('true', 'false')),
           ('abs_max_episodes_to_keep', '0', None),
           ('abs_update_max_episodes', 'false', _one_of('true', 'false')),
           ('abs_enforce_episode_limit', 'false', _one_of('true', 'false')),
           ('abs_remove_on_delete', 'false', _one_of('true', 'false')),
           ('abs_address', 'local', _one_of('local', 'remote')))},
    **{key: SettingSpec(resettable=False, run_state=True) for key in (
        'listening_seq', 'system_jobs_state')},
    **{key: SettingSpec(resettable=False, run_state=True) for key in (
        'abs_enabled_at', 'abs_identity', 'abs_last_error', 'abs_last_success_at', 'abs_next_attempt_at', 'abs_attempts')},
    'parakeet_cpu_workers': SettingSpec(
        default='1', seeded=True, in_ad_reset=True,
        payload_key='parakeetCpuWorkers', payload_kind='int',
        constraint=SETTING_CONSTRAINTS['parakeet_cpu_workers']),
    'parakeet_quantization': SettingSpec(
        default=PARAKEET_QUANTIZATION_DEFAULT, env='PARAKEET_QUANTIZATION',
        seeded=True, in_ad_reset=True,
        payload_key='parakeetQuantization',
        validator=_one_of(*PARAKEET_QUANTIZATIONS)),

    # Whisper pool (parallel processing against a remote backend)
    'whisper_cpu_threads': SettingSpec(
        env_backed=True, in_ad_reset=True, payload_key='whisperCpuThreads', payload_kind='int',
        constraint=SETTING_CONSTRAINTS['whisper_cpu_threads']),
    'whisper_pool_enabled': SettingSpec(
        default='false', env='WHISPER_POOL_ENABLED', seeded=True, in_ad_reset=True,
        payload_key='whisperPoolEnabled', payload_kind='bool'),
    'whisper_pool_max_requests': SettingSpec(
        default='4', env='WHISPER_POOL_MAX_REQUESTS', seeded=True, in_ad_reset=True,
        validator=_int_in_range(WHISPER_POOL_MAX_REQUESTS_RANGE),
        payload_key='whisperPoolMaxRequests', payload_kind='int'),
    'whisper_pool_max_episodes': SettingSpec(
        default='1', env='WHISPER_POOL_MAX_EPISODES', seeded=True, in_ad_reset=True,
        validator=_int_in_range(WHISPER_POOL_MAX_EPISODES_RANGE),
        payload_key='whisperPoolMaxEpisodes', payload_kind='int'),

    # Whisper
    'whisper_model': SettingSpec(
        default='small', env='WHISPER_MODEL', seeded=True, in_ad_reset=True,
        payload_key='whisperModel'),
    'whisper_language': SettingSpec(
        default='en', env='WHISPER_LANGUAGE', env_blank_is_unset=True,
        seeded=True, in_ad_reset=True, payload_key='whisperLanguage'),
    'whisper_backend': SettingSpec(
        default='local', env='WHISPER_BACKEND', env_unset_default=_first_run_whisper_backend, in_ad_reset=True,
        payload_key='whisperBackend',
        validator=_one_of(WHISPER_BACKEND_LOCAL, WHISPER_BACKEND_API,
                          WHISPER_BACKEND_PARAKEET, WHISPER_BACKEND_MLX)),
    'whisper_api_base_url': SettingSpec(
        default='', env='WHISPER_API_BASE_URL', in_ad_reset=True,
        payload_key='whisperApiBaseUrl'),
    'whisper_api_model': SettingSpec(
        default='whisper-1', env='WHISPER_API_MODEL', in_ad_reset=True,
        payload_key='whisperApiModel'),
    'whisper_compute_type': SettingSpec(
        default=WHISPER_COMPUTE_TYPE_DEFAULT, env='WHISPER_COMPUTE_TYPE',
        in_ad_reset=True, payload_key='whisperComputeType'),

    # VAD gap detection
    'vad_gap_detection_enabled': SettingSpec(
        default='true', env='VAD_GAP_DETECTION_ENABLED', in_ad_reset=True,
        payload_key='vadGapDetectionEnabled', payload_kind='bool'),
    'vad_gap_cut_speechless_adjacent': SettingSpec(
        default='false', in_ad_reset=True,
        payload_key='vadGapCutSpeechlessAdjacent', payload_kind='bool'),
    'vad_gap_start_min_seconds': SettingSpec(
        default='3.0', env='VAD_GAP_START_MIN_SECONDS', in_ad_reset=True,
        payload_key='vadGapStartMinSeconds', payload_kind='float'),
    'vad_gap_mid_min_seconds': SettingSpec(
        default='8.0', env='VAD_GAP_MID_MIN_SECONDS', in_ad_reset=True,
        payload_key='vadGapMidMinSeconds', payload_kind='float'),
    'vad_gap_tail_min_seconds': SettingSpec(
        default='3.0', env='VAD_GAP_TAIL_MIN_SECONDS', in_ad_reset=True,
        payload_key='vadGapTailMinSeconds', payload_kind='float'),
    'min_content_between_ads_seconds': SettingSpec(
        default=str(MIN_CONTENT_BETWEEN_ADS_SECONDS),
        payload_key='minContentBetweenAdsSeconds', payload_kind='float'),
    'ad_detection_exclude_start_seconds': SettingSpec(
        default='0', in_ad_reset=True,
        payload_key='adDetectionExcludeStartSeconds', payload_kind='float'),

    # Length past which an ad needs a confirmed sponsor, and the hard ceiling
    # even a confirmed one cannot pass. Over the first, an otherwise valid ad
    # is held for review rather than dropped.
    'max_ad_duration_seconds': SettingSpec(
        default=str(MAX_AD_DURATION),
        payload_key='maxAdDurationSeconds', payload_kind='float'),
    'max_ad_duration_confirmed_seconds': SettingSpec(
        default=str(MAX_AD_DURATION_CONFIRMED),
        payload_key='maxAdDurationConfirmedSeconds', payload_kind='float'),
    # Percent of an episode that uncorroborated cuts may remove before they are held; 0 disables.
    'max_uncorroborated_cut_share': SettingSpec(
        default=str(MAX_UNCORROBORATED_CUT_SHARE),
        payload_key='maxUncorroboratedCutShare', payload_kind='float'),
    # Longest single ad one LLM detection window may report; a feed's max ad
    # duration caps raise it for that feed.
    'max_llm_window_ad_seconds': SettingSpec(
        default=str(MAX_AD_DURATION_WINDOW),
        payload_key='maxLlmWindowAdSeconds', payload_kind='float'),

    # LLM provider (env-backed keys resolve via ENV_BACKED_SETTINGS)
    # Operator override: skip temperature on every LLM call, overriding
    # _ANTHROPIC_NO_SAMPLING_MODELS and the learned-rejection memo in
    # llm_capabilities.model_omits_temperature().
    'omit_temperature': SettingSpec(
        default='false', seeded=True, resettable=False,
        payload_key='omitTemperature', payload_kind='bool'),
    # Operator opt-in (#693): send response_format json_schema to
    # OpenAI-compatible and Ollama endpoints after a passing provider-level probe.
    'llm_json_schema_enabled': SettingSpec(
        default='false', seeded=True, resettable=False,
        payload_key='llmJsonSchemaEnabled', payload_kind='bool'),
    'llm_provider': SettingSpec(
        env_backed=True, seeded=True,
        in_ad_reset=True, payload_key='llmProvider',
        payload_factory=lambda: resolve_env_backed_default('llm_provider')),
    'openai_base_url': SettingSpec(
        default=DEFAULT_OPENAI_BASE_URL, env='OPENAI_BASE_URL', seeded=True,
        in_ad_reset=True, payload_key='openaiBaseUrl'),
    'systemone_base_url': SettingSpec(
        default=SYSTEMONE_COMPATIBLE_BASE_URL, env='SYSTEMONE_BASE_URL', seeded=True,
        in_ad_reset=True, payload_key='systemoneBaseUrl'),
    'auto_process_enabled': SettingSpec(
        env_backed=True, seeded=True, in_ad_reset=True,
        payload_key='autoProcessEnabled',
        payload_factory=lambda: coerce_bool_setting(
            resolve_env_backed_default('auto_process_enabled'))),
    'auto_process_max_age_hours': SettingSpec(
        default=str(AUTO_PROCESS_MAX_AGE_HOURS_DEFAULT), seeded=True,
        validator=_int_in_range(AUTO_PROCESS_MAX_AGE_HOURS_BOUNDS),
        payload_key='autoProcessMaxAgeHours', payload_kind='int'),
    'feed_add_backfill_count': SettingSpec(
        default=str(FEED_ADD_BACKFILL_COUNT_DEFAULT), seeded=True,
        validator=_int_in_range(FEED_ADD_BACKFILL_COUNT_BOUNDS),
        payload_key='feedAddBackfillCount', payload_kind='int'),
    'feed_auth_enabled': SettingSpec(
        env_backed=True,
        payload_key='feedAuthEnabled',
        payload_factory=lambda: coerce_bool_setting(
            resolve_env_backed_default('feed_auth_enabled'))),
    'download_history_enabled': SettingSpec(
        default='true',
        payload_key='downloadHistoryEnabled', payload_kind='bool'),
    'download_geo_lookup_enabled': SettingSpec(
        env_backed=True,
        payload_key='downloadGeoLookupEnabled',
        payload_factory=lambda: coerce_bool_setting(
            resolve_env_backed_default('download_geo_lookup_enabled'))),
    # Unfetched-episode retention, edited through /settings/retention.
    'unfetched_retention_days': SettingSpec(
        default='0', seeded=True, resettable=False, payload_kind='int'),
    'fetched_retention_grace_days': SettingSpec(
        default='3', seeded=True, resettable=False, payload_kind='int'),
    'download_history_retention_days': SettingSpec(
        default='90',
        payload_key='downloadHistoryRetentionDays', payload_kind='int'),
    'artwork_watermark_enabled': SettingSpec(
        env_backed=True,
        payload_key='artworkWatermarkEnabled',
        payload_factory=lambda: coerce_bool_setting(
            resolve_env_backed_default('artwork_watermark_enabled'))),
    'allow_public_processing': SettingSpec(
        env_backed=True,
        payload_key='allowPublicProcessing',
        payload_factory=lambda: coerce_bool_setting(
            resolve_env_backed_default('allow_public_processing'))),
    'artwork_badge_position': SettingSpec(
        env_backed=True,
        payload_key='artworkBadgePosition'),
    'audio_bitrate': SettingSpec(
        env_backed=True, seeded=True,
        in_ad_reset=True, payload_key='audioBitrate'),
    'audio_encoder_compression_level': SettingSpec(
        env_backed=True, seeded=True,
        in_ad_reset=True, payload_key='audioEncoderCompressionLevel'),
    'skip_flac_compression': SettingSpec(
        env_backed=True,
        in_ad_reset=True, payload_key='skipFlacCompression',
        payload_factory=lambda: coerce_bool_setting(
            resolve_env_backed_default('skip_flac_compression'))),
    'transcribe_raw_api_chunks': SettingSpec(
        env_backed=True,
        in_ad_reset=True, payload_key='transcribeRawApiChunks',
        payload_factory=lambda: coerce_bool_setting(
            resolve_env_backed_default('transcribe_raw_api_chunks'))),
    'ad_detection_parallel_windows': SettingSpec(
        env_backed=True,
        in_ad_reset=True, payload_key='adDetectionParallelWindows',
        payload_factory=lambda: AD_DETECTION_PARALLEL_WINDOWS_DEFAULT),
    'ad_detection_max_failed_window_ratio': SettingSpec(
        env_backed=True, payload_key='adDetectionMaxFailedWindowRatio',
        payload_factory=lambda: float(
            resolve_env_backed_default('ad_detection_max_failed_window_ratio')),
        constraint=SETTING_CONSTRAINTS['ad_detection_max_failed_window_ratio']),
    'ad_reviewer_parallel_ads': SettingSpec(
        env_backed=True,
        in_ad_reset=True, payload_key='adReviewerParallelAds',
        payload_factory=lambda: AD_REVIEWER_PARALLEL_ADS_DEFAULT),
    # Gates the reviewer calibration self-test auto-run on a review model change.
    'reviewer_calibration_on_change': SettingSpec(
        env_backed=True, payload_key='reviewerCalibrationOnChange',
        payload_factory=lambda: coerce_bool_setting(
            resolve_env_backed_default('reviewer_calibration_on_change')),
        constraint=SETTING_CONSTRAINTS['reviewer_calibration_on_change']),
    # Automatic response to a low-ad-yield pipeline run (nothing | redetect |
    # reprocess | full); per-feed overridable.
    'low_ad_yield_action': SettingSpec(
        env_backed=True, payload_key='lowAdYieldAction'),
    # Episode run logs (#660): retention days (0 disables storage) and the
    # minimum level kept in a run log.
    'episode_log_retention_days': SettingSpec(
        env_backed=True, payload_key='episodeLogRetentionDays',
        payload_kind='int'),
    'episode_log_level': SettingSpec(
        env_backed=True, payload_key='episodeLogLevel'),
    # Outbound User-Agent strings (see user_agent.py). Never seeded and
    # cleared rather than reset, so no row exists unless the operator set one
    # and _resolve keeps falling through to the env-backed default.
    'download_user_agent': SettingSpec(
        env_backed=True, payload_key='downloadUserAgent'),
    'feed_user_agent': SettingSpec(
        env_backed=True, payload_key='feedUserAgent'),
    'log_download_query': SettingSpec(
        env_backed=True, payload_key='logDownloadQuery', payload_kind='bool'),
    'reviewer_audio_enabled': SettingSpec(
        env_backed=True, payload_key='reviewerAudioEnabled', payload_kind='bool',
        constraint=SETTING_CONSTRAINTS['reviewer_audio_enabled']),
    'reviewer_audio_padding_seconds': SettingSpec(
        env_backed=True, payload_key='reviewerAudioPaddingSeconds',
        payload_factory=_payload_reviewer_audio_padding,
        constraint=SETTING_CONSTRAINTS['reviewer_audio_padding_seconds']),
    'session_lifetime_hours': SettingSpec(
        env_backed=True, payload_key='sessionLifetimeHours',
        payload_factory=_payload_session_lifetime_hours,
        constraint=SETTING_CONSTRAINTS['session_lifetime_hours']),
    'session_remember_days': SettingSpec(
        env_backed=True, payload_key='sessionRememberDays',
        payload_factory=_payload_session_remember_days,
        constraint=SETTING_CONSTRAINTS['session_remember_days']),
    'max_artwork_bytes': SettingSpec(
        env_backed=True, in_ad_reset=True, payload_key='maxArtworkBytes',
        payload_factory=_payload_max_artwork_bytes),
    'max_rss_bytes': SettingSpec(
        env_backed=True, in_ad_reset=True, payload_key='maxRssBytes',
        payload_factory=_payload_max_rss_bytes),
    'max_audio_download_mb': SettingSpec(
        env_backed=True, in_ad_reset=True, payload_key='maxAudioDownloadMb',
        payload_factory=_payload_max_audio_download_mb),
    'local_upload_max_mb': SettingSpec(
        default=str(LOCAL_UPLOAD_MAX_MB_DEFAULT), seeded=True,
        validator=_int_in_range((LOCAL_UPLOAD_MAX_MB_MIN, LOCAL_UPLOAD_MAX_MB_MAX)),
        payload_key='localUploadMaxMb', payload_kind='int'),
    'client_server_id': SettingSpec(resettable=False, run_state=True),
    'client_events_purged_id': SettingSpec(resettable=False, run_state=True),
    'client_server_name': SettingSpec(default=DEFAULT_SERVER_NAME, seeded=True),
    **{key: SettingSpec(default=str(default), seeded=True, validator=_int_in_range((lo, hi)))
       for key, default, lo, hi in (*CLIENT_LIMITS.values(), *CLIENT_INT_SETTINGS.values())},
    **{key: SettingSpec(default=str(default).lower(), seeded=True, validator=_one_of('true', 'false'))
       for key, default in CLIENT_BOOL_SETTINGS.values()},
    'client_feedback_mode': SettingSpec(
        default=DEFAULT_FEEDBACK_MODE, seeded=True, validator=_one_of(*FEEDBACK_MODES)),
    'client_poke_allowed_hosts': SettingSpec(default='[]', seeded=True),
    'client_addresses': SettingSpec(default='[]', seeded=True),
    'media_base_url': SettingSpec(default='', seeded=True),
    'media_send_feed_keys': SettingSpec(default='false', seeded=True, validator=_one_of('true', 'false')),
    'media_keys_origin': SettingSpec(default='', seeded=True),
    # YouTube feeds (#898)
    **{db_key: SettingSpec(default=str(yt_settings.DEFAULTS[db_key]), seeded=True, in_youtube_reset=True,
                           validator=_int_in_range(yt_settings.BOUNDS[camel]))
       for camel, db_key in yt_settings.INT_KEYS.items()},
    **{db_key: SettingSpec(default=str(default).lower(), seeded=True, validator=_one_of('true', 'false'),
                           in_youtube_reset=db_key != 'youtube_enabled',
                           **({'payload_key': 'youtubeEnabled', 'payload_kind': 'bool'}
                              if db_key == 'youtube_enabled' else {}))
       for db_key, default in yt_settings.DEFAULTS.items() if isinstance(default, bool)},
    'youtube_ytdlp_extra_args': SettingSpec(
        default=yt_settings.DEFAULTS['youtube_ytdlp_extra_args'], seeded=True, in_youtube_reset=True,
        validator=yt_settings.extra_args_valid),
    'youtube_proxy_url': SettingSpec(
        default=yt_settings.DEFAULTS['youtube_proxy_url'], seeded=True, in_youtube_reset=True,
        validator=yt_settings.proxy_url_valid),
    'youtube_ytdlp_version': SettingSpec(resettable=False),
    'youtube_ytdlp_last_update_at': SettingSpec(resettable=False),
    'youtube_ytdlp_last_check_at': SettingSpec(resettable=False),
    'youtube_ytdlp_last_error': SettingSpec(resettable=False),
    # Manual per-provider request-rate limits (#747); 0 = unlimited.
    'provider_requests_per_min': SettingSpec(
        env_backed=True, payload_key='providerRequestsPerMin', payload_kind='int'),
    'provider_requests_per_day': SettingSpec(
        env_backed=True, payload_key='providerRequestsPerDay', payload_kind='int'),
    'secondary_provider_requests_per_min': SettingSpec(
        env_backed=True, payload_key='secondaryProviderRequestsPerMin',
        payload_kind='int'),
    'secondary_provider_requests_per_day': SettingSpec(
        env_backed=True, payload_key='secondaryProviderRequestsPerDay',
        payload_kind='int'),
    'provider_requests_per_day_reset_timezone': SettingSpec(
        env_backed=True, payload_key='providerRequestsPerDayResetTimezone',
        validator=config.validate_day_reset_timezone),
    'secondary_provider_requests_per_day_reset_timezone': SettingSpec(
        env_backed=True, payload_key='secondaryProviderRequestsPerDayResetTimezone',
        validator=config.validate_day_reset_timezone),
    'provider_tokens_per_min': SettingSpec(
        env_backed=True, payload_key='providerTokensPerMin', payload_kind='int'),
    'secondary_provider_tokens_per_min': SettingSpec(
        env_backed=True, payload_key='secondaryProviderTokensPerMin',
        payload_kind='int'),

    # Audio cue detection (#350)
    'audio_cue_detection_enabled': SettingSpec(
        default='false', in_ad_reset=True,
        payload_key='audioCueDetectionEnabled', payload_kind='bool'),
    'audio_cue_create_from_pairs': SettingSpec(
        default='false', in_ad_reset=True,
        payload_key='audioCueCreateFromPairs', payload_kind='bool'),
    'audio_cue_cut_matches': SettingSpec(
        default='false', in_ad_reset=True,
        payload_key='audioCueCutMatches', payload_kind='bool'),
    'audio_cue_freq_min_hz': SettingSpec(
        default=str(AUDIO_CUE_FREQ_MIN_HZ), in_ad_reset=True,
        payload_key='audioCueFreqMinHz', payload_kind='int'),
    'audio_cue_freq_max_hz': SettingSpec(
        default=str(AUDIO_CUE_FREQ_MAX_HZ), in_ad_reset=True,
        payload_key='audioCueFreqMaxHz', payload_kind='int'),
    'audio_cue_prominence_db': SettingSpec(
        default=str(AUDIO_CUE_PROMINENCE_DB), in_ad_reset=True,
        payload_key='audioCueProminenceDb', payload_kind='float'),
    'audio_cue_min_confidence': SettingSpec(
        default=str(AUDIO_CUE_MIN_CONFIDENCE), in_ad_reset=True,
        payload_key='audioCueMinConfidence', payload_kind='float'),
    'audio_cue_template_score': SettingSpec(
        default=str(AUDIO_CUE_TEMPLATE_SCORE), in_ad_reset=True,
        payload_key='audioCueTemplateScore', payload_kind='float'),
    'audio_cue_formant_atten_db': SettingSpec(
        default=str(AUDIO_CUE_FORMANT_ATTEN_DB), in_ad_reset=True,
        payload_key='audioCueFormantAttenDb', payload_kind='float'),
    'audio_cue_snap_confidence': SettingSpec(
        default=str(AUDIO_CUE_SNAP_CONFIDENCE), in_ad_reset=True,
        payload_key='audioCueSnapConfidence', payload_kind='float'),
    'audio_cue_snap_lead_seconds': SettingSpec(
        default=str(AUDIO_CUE_SNAP_LEAD_SECONDS), in_ad_reset=True,
        payload_key='audioCueSnapLeadSeconds', payload_kind='float'),
    'audio_cue_snap_lag_seconds': SettingSpec(
        default=str(AUDIO_CUE_SNAP_LAG_SECONDS), in_ad_reset=True,
        payload_key='audioCueSnapLagSeconds', payload_kind='float'),
    'audio_cue_block_reach_seconds': SettingSpec(
        default=str(AUDIO_CUE_BLOCK_REACH_SECONDS), in_ad_reset=True,
        payload_key='audioCueBlockReachSeconds', payload_kind='float'),
    'audio_cue_capture_min_seconds': SettingSpec(
        default=str(AUDIO_CUE_CAPTURE_MIN_SECONDS), in_ad_reset=True,
        payload_key='audioCueCaptureMinSeconds', payload_kind='float'),
    'audio_cue_capture_max_seconds': SettingSpec(
        default=str(AUDIO_CUE_CAPTURE_MAX_SECONDS), in_ad_reset=True,
        payload_key='audioCueCaptureMaxSeconds', payload_kind='float'),
    'audio_cue_capture_max_intro_seconds': SettingSpec(
        default=str(AUDIO_CUE_CAPTURE_MAX_INTRO_SECONDS), in_ad_reset=True,
        payload_key='audioCueCaptureMaxIntroSeconds', payload_kind='float'),
    'audio_cue_capture_max_outro_seconds': SettingSpec(
        default=str(AUDIO_CUE_CAPTURE_MAX_OUTRO_SECONDS), in_ad_reset=True,
        payload_key='audioCueCaptureMaxOutroSeconds', payload_kind='float'),
    'audio_cue_pair_confidence': SettingSpec(
        default=str(AUDIO_CUE_PAIR_CONFIDENCE), in_ad_reset=True,
        payload_key='audioCuePairConfidence', payload_kind='float'),
    'audio_cue_pair_min_break_seconds': SettingSpec(
        default=str(AUDIO_CUE_PAIR_MIN_BREAK_SECONDS), in_ad_reset=True,
        payload_key='audioCuePairMinBreakSeconds', payload_kind='float'),
    'audio_cue_pair_max_break_seconds': SettingSpec(
        default=str(AUDIO_CUE_PAIR_MAX_BREAK_SECONDS), in_ad_reset=True,
        payload_key='audioCuePairMaxBreakSeconds', payload_kind='float'),
    'audio_cue_pair_max_break_fraction': SettingSpec(
        default=str(AUDIO_CUE_PAIR_MAX_BREAK_FRACTION), in_ad_reset=True,
        payload_key='audioCuePairMaxBreakFraction', payload_kind='float'),
    # No payload_key: absent from the GET defaults block today.
    'audio_cue_pair_orient_window_seconds': SettingSpec(
        default=str(AUDIO_CUE_PAIR_ORIENT_WINDOW_SECONDS), in_ad_reset=True),

    # Audio fingerprinting
    'fingerprint_enabled': SettingSpec(
        default='true', in_ad_reset=True,
        payload_key='fingerprintEnabled', payload_kind='bool',
        constraint=SETTING_CONSTRAINTS['fingerprint_enabled']),
    **{key: SettingSpec(
        default=str(FINGERPRINT_SETTING_RANGES[key][0]), in_ad_reset=True,
        payload_key=payload_key, payload_kind='float',
        constraint=SETTING_CONSTRAINTS[key])
       for key, payload_key in (
           ('fingerprint_match_strictness', 'fingerprintMatchStrictness'),
           ('fingerprint_min_coverage', 'fingerprintMinCoverage'),
           ('fingerprint_gap_tolerance_s', 'fingerprintGapToleranceS'),
           ('fingerprint_min_ad_length_s', 'fingerprintMinAdLengthS'))},

    # Silence snap (Phase B boundary snap; not in the bulk reset)
    'silence_snap_noise_db': SettingSpec(
        default=str(SILENCE_SNAP_NOISE_DB),
        payload_key='silenceSnapNoiseDb', payload_kind='float'),
    'silence_snap_min_duration_seconds': SettingSpec(
        default=str(SILENCE_SNAP_MIN_DURATION_SECONDS),
        payload_key='silenceSnapMinDurationSeconds', payload_kind='float'),
    'silence_snap_max_distance_seconds': SettingSpec(
        default=str(SILENCE_SNAP_MAX_DISTANCE_SECONDS),
        payload_key='silenceSnapMaxDistanceSeconds', payload_kind='float'),

    # Detection tuning (verification miss, learning, differential; 2.76.0)
    'verification_miss_hold_min_confidence': SettingSpec(
        default='0.60', seeded=True, in_ad_reset=True,
        payload_key='verificationMissHoldMinConfidence', payload_kind='float'),
    'verification_miss_autocut_min_confidence': SettingSpec(
        default='0', seeded=True, in_ad_reset=True,
        payload_key='verificationMissAutocutMinConfidence', payload_kind='float'),
    'learning_min_confidence': SettingSpec(
        default='0.85', seeded=True, in_ad_reset=True,
        payload_key='learningMinConfidence', payload_kind='float'),
    'learning_min_confidence_long': SettingSpec(
        default='0.92', seeded=True, in_ad_reset=True,
        payload_key='learningMinConfidenceLong', payload_kind='float'),
    'learning_min_pattern_duration': SettingSpec(
        default='15', seeded=True, in_ad_reset=True,
        payload_key='learningMinPatternDuration', payload_kind='int'),
    'learning_max_pattern_duration': SettingSpec(
        default='120', seeded=True, in_ad_reset=True,
        payload_key='learningMaxPatternDuration', payload_kind='int'),
    'differential_measured_corr_max': SettingSpec(
        default='0.60', seeded=True, in_ad_reset=True,
        payload_key='differentialMeasuredCorrMax', payload_kind='float'),
    # Local-processing switches: off means the stage's consumers see no evidence, as when it finds nothing.
    'audio_analysis_enabled': SettingSpec(
        default='true', seeded=True, in_ad_reset=True,
        payload_key='audioAnalysisEnabled', payload_kind='bool'),
    'splice_evidence_enabled': SettingSpec(
        default='true', seeded=True, in_ad_reset=True,
        payload_key='spliceEvidenceEnabled', payload_kind='bool'),
    'splice_veto_enabled': SettingSpec(
        default='true', seeded=True, in_ad_reset=True,
        payload_key='spliceVetoEnabled', payload_kind='bool'),
    'differential_hold_min_seconds': SettingSpec(
        default='10', seeded=True, in_ad_reset=True,
        payload_key='differentialHoldMinSeconds', payload_kind='float'),
    'held_widen_seconds': SettingSpec(
        default='0', seeded=True, in_ad_reset=True,
        payload_key='heldWidenSeconds', payload_kind='float'),
    'cut_edge_pause_drop_db': SettingSpec(
        default='15', seeded=True, in_ad_reset=True,
        payload_key='cutEdgePauseDropDb', payload_kind='float'),
    'cut_edge_crossfade_ms': SettingSpec(
        default='40', seeded=True, in_ad_reset=True,
        payload_key='cutEdgeCrossfadeMs', payload_kind='float'),

    # First retry level when a window exhausts its output budget on reasoning.
    'reasoning_fallback_level': SettingSpec(
        default=DEFAULT_REASONING_FALLBACK_LEVEL, seeded=True, in_ad_reset=True,
        payload_key='reasoningFallbackLevel',
        validator=_one_of(*REASONING_FALLBACK_LEVELS)),

    # Display preferences, applied by the web UI. Not part of the ad-detection reset.
    'date_format': SettingSpec(
        default='auto', seeded=True,
        payload_key='dateFormat', validator=_one_of(*DATE_FORMAT_VALUES)),
    'time_format': SettingSpec(
        default='auto', seeded=True,
        payload_key='timeFormat', validator=_one_of(*TIME_FORMAT_VALUES)),
    'week_start': SettingSpec(
        default='auto', seeded=True,
        payload_key='weekStart', validator=_one_of(*WEEK_START_VALUES)),

    # Web UI preferences: JSON object holding only the keys set explicitly (see ui_preferences.py).
    # Read and written through /settings/preferences, so it has no payload_key.
    'ui_preferences': SettingSpec(default='{}', resettable=False, payload_factory=dict),

    # Notifications
    # IANA zone for timestamp_local in webhook/email payloads: the container TZ
    # when valid, else UTC with a warning (notifications are never rejected).
    'notification_timezone': SettingSpec(
        default='UTC', env='TZ', validator=_valid_notification_timezone,
        payload_key='notificationTimezone'),
}

# Secrets: reset clears the row so env-var fallback takes over. Only the
# two provider-adjacent keys participate in the bulk ad-detection reset.
# A header set resets with its key.
_HEADER_KEY_OF = {header: key for key, header in REQUEST_HEADER_SETTINGS.items()}
for _key in sorted(SECRET_SETTING_KEYS):
    SETTINGS_REGISTRY[_key] = SettingSpec(
        secret=True, constraint=SETTING_CONSTRAINTS.get(_key),
        in_ad_reset=_HEADER_KEY_OF.get(_key, _key) in ('openrouter_api_key', 'whisper_api_key'))

# Stage tunables: reset clears the row (DB > env > default at read time) and all
# join the bulk reset. Defaults stay in config.STAGE_TUNABLE_DEFAULTS, exposed via
# the GET payload's stageTunableDefaults block.
for _key in STAGE_TUNABLE_DEFAULTS:
    SETTINGS_REGISTRY[_key] = SettingSpec(stage_tunable=True, in_ad_reset=True)

for (_slot, _provider), _key in SYSTEMONE_TUNABLE_PROFILE_KEYS.items():
    _defaults = SYSTEMONE_TUNABLE_DEFAULTS[_provider]
    SETTINGS_REGISTRY[_key] = SettingSpec(
        default=json.dumps(_defaults, separators=(',', ':'), sort_keys=True),
        seeded=True, in_ad_reset=True,
        payload_factory=lambda defaults=_defaults: dict(defaults),
    )

del _key
del _slot, _provider, _defaults

# Ordered key list for POST /settings/ad-detection/reset.
AD_RESET_SETTING_KEYS = tuple(
    key for key, spec in SETTINGS_REGISTRY.items() if spec.in_ad_reset)

# Ordered key list for POST /settings/youtube/reset.
YOUTUBE_RESET_SETTING_KEYS = tuple(
    key for key, spec in SETTINGS_REGISTRY.items() if spec.in_youtube_reset)


def _validate_registry():
    """Fail fast if the registry drifts from the mechanism catalogs."""
    env_backed = {k for k, _, _, _ in ENV_BACKED_SETTINGS}
    flagged = {k for k, s in SETTINGS_REGISTRY.items() if s.env_backed}
    if env_backed != flagged:
        raise RuntimeError(
            f"SETTINGS_REGISTRY env_backed mismatch: {env_backed ^ flagged}")
    flagged = {k for k, s in SETTINGS_REGISTRY.items() if s.secret}
    if set(SECRET_SETTING_KEYS) != flagged:
        raise RuntimeError(
            f"SETTINGS_REGISTRY secret mismatch: {set(SECRET_SETTING_KEYS) ^ flagged}")
    flagged = {k for k, s in SETTINGS_REGISTRY.items() if s.stage_tunable}
    if set(STAGE_TUNABLE_DEFAULTS) != flagged:
        raise RuntimeError(
            f"SETTINGS_REGISTRY stage_tunable mismatch: "
            f"{set(STAGE_TUNABLE_DEFAULTS) ^ flagged}")


_validate_registry()

# (source, key, bad_value) triples already warned about, so a bad value logs
# once per distinct value instead of once per call (every notification, every
# GET); source ('env' vs 'stored') keeps the two paths from colliding.
_warned_invalid_values: set[tuple[str, str, str]] = set()


def feed_itunes_block_enabled(db) -> bool:
    return db.get_setting_bool('feed_itunes_block', registry_default('feed_itunes_block') == 'true')


def registry_default(key: str) -> str | None:
    """DB-string default for a key (seed-time semantics)."""
    spec = SETTINGS_REGISTRY[key]
    if spec.env_backed:
        # ENV_BACKED_SETTINGS owns the env var, fallback, and validator.
        return resolve_env_backed_default(key)
    if spec.factory is not None:
        return spec.factory()
    if spec.env is not None:
        if spec.env_unset_default is not None and spec.env not in os.environ:
            return spec.env_unset_default()
        if spec.env_blank_is_unset:
            raw = os.environ.get(spec.env) or spec.default
        else:
            raw = os.environ.get(spec.env, spec.default)
        if spec.validator is not None and not spec.validator(raw):
            warn_key = ('env', key, raw)
            if warn_key not in _warned_invalid_values:
                _warned_invalid_values.add(warn_key)
                logger.warning(
                    "Ignoring invalid %s=%r for setting %r; using default %r",
                    spec.env, raw, key, spec.default)
            return spec.default
        return raw
    return spec.default


def registry_current_value(db, key: str) -> str | None:
    """Stored value for `key` if valid per its SettingSpec.validator, else the
    registry default: the one validated read path every consumer shares."""
    spec = SETTINGS_REGISTRY[key]
    value = db.get_setting(key)
    if isinstance(value, str) and value:
        if spec.validator is None or spec.validator(value):
            return value
        warn_key = ('stored', key, value)
        if warn_key not in _warned_invalid_values:
            _warned_invalid_values.add(warn_key)
            logger.warning("Ignoring invalid stored value %r for setting %r", value, key)
    return registry_default(key)


def instance_zone(db) -> tzinfo:
    """The instance time zone: the validated notification_timezone, UTC when it is unusable."""
    return resolve_display_timezone(registry_current_value(db, 'notification_timezone'))


def registry_bool(db, key: str) -> bool:
    """`registry_current_value` read as a bool."""
    return str(registry_current_value(db, key)).strip().lower() == 'true'


def registry_int(db, key: str) -> int:
    """`registry_current_value` read as an int; 0 when not numeric."""
    try:
        return int(registry_current_value(db, key))
    except (TypeError, ValueError):
        return 0


def registry_get_default(key: str) -> Any:
    """Python-typed default for the GET /settings 'defaults' block."""
    spec = SETTINGS_REGISTRY[key]
    if spec.payload_factory is not None:
        return spec.payload_factory()
    raw = registry_default(key)
    if raw is None:
        return None
    if spec.payload_kind == 'bool':
        return coerce_bool_setting(raw)
    if spec.payload_kind == 'int':
        try:
            return int(raw)
        except (TypeError, ValueError):
            return int(spec.default)
    if spec.payload_kind == 'float':
        try:
            return float(raw)
        except (TypeError, ValueError):
            return float(spec.default)
    return raw


def iter_seed_defaults():
    """(key, value) pairs for schema seeding, in registry order.

    Skips a None default (unset model keys): the value column is NOT NULL and an
    absent row is the correct unconfigured state.
    """
    result = []
    for key, spec in SETTINGS_REGISTRY.items():
        if not spec.seeded:
            continue
        value = registry_default(key)
        if value is None:
            continue
        result.append((key, value))
    return result


def iter_refreshable_defaults():
    """(key, value) pairs whose row should track the shipped default while the
    user has not edited it."""
    return [(key, registry_default(key))
            for key, spec in SETTINGS_REGISTRY.items() if spec.refresh_default]


HOLD_FOR_REVIEW_UPGRADE_MARKER = 'hold_for_review_default_upgrade'
ENABLE_AD_REVIEW_GATE = 'enable_ad_review_default_on_v1'
FEED_AUTH_DEFAULT_GATE = 'feed_auth_default_on_v1'


def migration_recorded(conn, name: str) -> bool:
    """Whether schema_migrations holds a row for `name`."""
    return conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (name,)).fetchone() is not None


REQUEST_SETTINGS_MAX_AGE_SECONDS = 1.0


def _request_settings(conn) -> dict | None:
    """Setting values read so far in this request; dropped on any in-process commit, or after 1 s for other processes' writes."""
    if not has_request_context():
        return None
    stamp = (conn.total_changes, write_generation.current())
    now = time.monotonic()
    cached = g.get('_settings_cache')
    if (cached is None or cached[0] is not conn or cached[1] != stamp
            or now - cached[3] >= REQUEST_SETTINGS_MAX_AGE_SECONDS):
        cached = g._settings_cache = (conn, stamp, {}, now)
    return cached[2]


class SettingsMixin:
    """Settings management methods."""

    def hold_for_review_upgrade_done(self) -> bool:
        """Whether the hold_for_review upgrade migration has run; only a True answer is cached."""
        if getattr(self, '_hold_upgrade_done', False):
            return True
        done = migration_recorded(self.get_connection(), HOLD_FOR_REVIEW_UPGRADE_MARKER)
        self._hold_upgrade_done = done
        return done

    @contextmanager
    def settings_transaction(self):
        """Commit every settings write inside the block together, or none.

        The writers below normally commit per call; inside this block they join it,
        so a multi-field payload can roll back as a whole.
        """
        conn = self.get_connection()
        if getattr(self._local, 'settings_txn', False):
            yield conn
            return
        if conn.in_transaction:
            logger.warning("Rolled back a leaked transaction before the settings transaction")
            conn.rollback()
        conn.execute("BEGIN IMMEDIATE")
        self._local.settings_txn = True
        try:
            yield conn
        except BaseException:
            conn.rollback()
            raise
        else:
            conn.commit()
        finally:
            self._local.settings_txn = False

    def in_settings_transaction(self) -> bool:
        """Whether this thread is inside settings_transaction()."""
        return bool(getattr(self._local, 'settings_txn', False))

    @contextmanager
    def _settings_write(self):
        """Connection for one settings write: the open settings transaction, else its own."""
        if self.in_settings_transaction():
            yield self.get_connection()
            return
        with self.transaction(immediate=True) as conn:
            yield conn

    def get_setting(self, key: str) -> str | None:
        """Get a setting value; within a request, repeat reads of a key are served until the connection writes."""
        conn = self.get_connection()
        cache = _request_settings(conn)
        if cache is not None and key in cache:
            return cache[key]
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        value = row['value'] if row else None
        if cache is not None:
            cache[key] = value
        return value

    def get_json_setting(self, key: str, default=None):
        """The setting decoded as a JSON object, or `default` when it is missing, not JSON or not an object."""
        try:
            value = json.loads(self.get_setting(key) or '')
        except ValueError:
            return default
        return value if isinstance(value, dict) else default

    def get_customized_setting(self, key: str) -> str | None:
        """Value an operator saved; None when the row is missing or still the seeded default."""
        row = self.get_connection().execute(
            "SELECT value, is_default FROM settings WHERE key = ?", (key,)).fetchone()
        return row['value'] if row is not None and not row['is_default'] else None

    def get_setting_bool(self, key: str, default: bool = False) -> bool:
        """Get a setting as bool. 'true'/'1'/'yes' -> True (case-insensitive)."""
        v = self.get_setting(key)
        if v is None:
            return default
        return str(v).strip().lower() in ('true', '1', 'yes', 'on')

    def get_setting_float(self, key: str, default: float = 0.0) -> float:
        """Get a setting as float, returning `default` on missing/invalid values."""
        v = self.get_setting(key)
        if v is None:
            return default
        try:
            return float(v)
        except (TypeError, ValueError):
            return default

    def get_setting_int(self, key: str, default: int = 0) -> int:
        """Get a setting as int, returning `default` on missing/invalid values."""
        v = self.get_setting(key)
        if v is None:
            return default
        try:
            return int(float(v))
        except (TypeError, ValueError):
            return default

    def settings_with_prefix(self, prefix: str) -> dict[str, str]:
        """Every settings row whose key starts with `prefix`, as key to value, in one query."""
        rows = self.get_connection().execute(
            "SELECT key, value FROM settings WHERE key LIKE ? ESCAPE '\\'",
            (prefix.replace('\\', '\\\\').replace('_', '\\_').replace('%', '\\%') + '%',)).fetchall()
        return {row['key']: row['value'] for row in rows}

    def get_all_settings(self) -> dict[str, Any]:
        """Get all settings as a dictionary."""
        conn = self.get_connection()
        cursor = conn.execute("SELECT key, value, is_default FROM settings")
        settings = {}
        for row in cursor:
            settings[row['key']] = {
                'value': row['value'],
                'is_default': bool(row['is_default'])
            }
        return settings

    def get_model_pricing_overrides(self) -> dict[str, dict[str, float | None]]:
        """Return valid operator pricing overrides keyed by model ID."""
        raw = self.get_setting('model_pricing_overrides')
        if not raw:
            return {}
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            logger.warning("Ignoring invalid model_pricing_overrides JSON")
            return {}
        if not isinstance(payload, dict):
            logger.warning("Ignoring non-object model_pricing_overrides")
            return {}

        overrides = {}
        for model_id, rates in payload.items():
            if not isinstance(model_id, str) or not model_id.strip() \
                    or not isinstance(rates, dict):
                continue
            entry = {f: _rate_or_none(rates.get(f)) for f in PRICING_OVERRIDE_REQUIRED}
            if None in entry.values():
                continue
            for field in PRICING_OVERRIDE_OPTIONAL:
                rate = _rate_or_none(rates.get(field))
                if rate is not None:
                    entry[field] = rate
            overrides[model_id] = entry
        return overrides

    def get_model_pricing_override(
            self, model_id: str,
            overrides: dict[str, dict[str, float | None]] | None = None,
    ) -> dict[str, float | None] | None:
        """Resolve an exact or normalized operator override for a model."""
        if overrides is None:
            overrides = self.get_model_pricing_overrides()
        if model_id in overrides:
            return overrides[model_id]
        match_key = normalize_model_key(model_id)
        if not match_key:
            return None
        matches = [
            rates for configured_id, rates in overrides.items()
            if normalize_model_key(configured_id) == match_key
        ]
        return matches[0] if len(matches) == 1 else None

    def merge_model_pricing_overrides(self, patch: dict[str, dict | None]) -> dict:
        """Atomically apply a partial model-pricing override map."""
        def merge(raw):
            try:
                current = json.loads(raw) if raw else {}
            except (TypeError, ValueError):
                current = {}
            if not isinstance(current, dict):
                current = {}
            for model_id, rates in patch.items():
                if rates is None:
                    current.pop(model_id, None)
                else:
                    current[model_id] = rates
            return json.dumps(current, separators=(',', ':'), sort_keys=True)

        return json.loads(self.merge_setting('model_pricing_overrides', merge))

    @staticmethod
    def _upsert_setting(conn, key: str, value: str, is_default: bool):
        value = redact_setting_value(key, value)
        conn.execute(
            """INSERT INTO settings (key, value, is_default, updated_at)
               VALUES (?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
               ON CONFLICT(key) DO UPDATE SET
                 value = excluded.value,
                 is_default = excluded.is_default,
                 updated_at = excluded.updated_at""",
            (key, value, 1 if is_default else 0)
        )

    def set_setting(self, key: str, value: str, is_default: bool = False):
        """Set a setting value."""
        conn = self.get_connection()
        self._upsert_setting(conn, key, value, is_default)
        if not self.in_settings_transaction():
            conn.commit()

    def get_or_create_setting(self, key: str, value: str,
                              is_default: bool = False) -> str:
        """Return the stored value, inserting ``value`` atomically if absent."""
        with self._settings_write() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            if row is not None:
                return row['value']
            self._upsert_setting(conn, key, value, is_default)
            return value

    def replace_setting_if_equal(self, key: str, expected: str,
                                 value: str) -> str:
        """Replace an expected value atomically and return the stored value."""
        with self._settings_write() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
            if row is not None and row['value'] == expected:
                self._upsert_setting(conn, key, value, is_default=False)
                return value
            return row['value'] if row is not None else ''

    @classmethod
    def add_setting_int(cls, conn, key: str, amount: int = 1, default: int = 0) -> int:
        """Add amount to an integer setting on the caller's connection and return the new value."""
        row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        try:
            current = int(row['value']) if row is not None else default
        except (TypeError, ValueError):
            current = default
        value = current + amount
        cls._upsert_setting(conn, key, str(value), is_default=False)
        return value

    def increment_setting_int(self, key: str, default: int = 0, conn=None) -> int:
        """Atomically increment an integer setting and return its new value; joins conn's transaction when given."""
        if conn is not None:
            return self.add_setting_int(conn, key, 1, default)
        with self.transaction(immediate=True) as own:
            return self.add_setting_int(own, key, 1, default)

    def auth_generation_if_password_equal(self, password_hash: str) -> int | None:
        """Return the generation only while the verified hash is current."""
        with self.transaction(immediate=True) as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = 'app_password'"
            ).fetchone()
            if row is None or row['value'] != password_hash:
                return None
            generation = conn.execute(
                "SELECT value FROM settings WHERE key = 'auth_session_generation'"
            ).fetchone()
            try:
                return int(generation['value']) if generation is not None else 0
            except (TypeError, ValueError):
                return 0

    def replace_password_and_revoke(self, expected_hash: str | None, new_hash: str,
                                    revoke_tokens: bool = True) -> tuple[int, int] | None:
        """Replace a matching password and revoke sessions atomically.

        Returns (session generation, API tokens revoked), or None if the hash moved.
        Removing the password (empty new_hash) always revokes tokens.
        """
        with self.transaction(immediate=True) as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = 'app_password'"
            ).fetchone()
            stored = row['value'] if row is not None else None
            if (stored or '') != (expected_hash or ''):
                return None
            generation = conn.execute(
                "SELECT value FROM settings WHERE key = 'auth_session_generation'"
            ).fetchone()
            try:
                current = int(generation['value']) if generation is not None else 0
            except (TypeError, ValueError):
                current = 0
            value = current + 1
            revoked = 0
            if not new_hash or revoke_tokens:
                # Without a password tokens must not revive on the next one.
                revoked = conn.execute(
                    "UPDATE api_tokens SET revoked_at = ? WHERE revoked_at IS NULL",
                    (utc_now_iso(),)).rowcount
            self._upsert_setting(conn, 'app_password', new_hash, is_default=False)
            self._upsert_setting(
                conn, 'auth_session_generation', str(value), is_default=False
            )
            if new_hash:
                # Same transaction as the password, so a crash cannot leave a live token behind it.
                conn.execute("DELETE FROM settings WHERE key = ?", (GENERATED_SETUP_TOKEN_KEY,))
            return value, revoked

    def get_or_create_generated_setup_token(self, candidate: str) -> str | None:
        """The stored one-time setup token, storing ``candidate`` if absent; None once a password exists."""
        with self._settings_write() as conn:
            password = conn.execute(
                "SELECT value FROM settings WHERE key = 'app_password'").fetchone()
            if password is not None and password['value']:
                return None
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (GENERATED_SETUP_TOKEN_KEY,)).fetchone()
            if row is not None and row['value']:
                return row['value']
            self._upsert_setting(conn, GENERATED_SETUP_TOKEN_KEY, candidate, is_default=False)
            return candidate

    def merge_setting(self, key: str, merge_fn) -> str:
        """Rewrite a setting as merge_fn(stored_value_or_None) -> new value.

        Read and write share one immediate transaction, so concurrent workers
        serialize instead of the second dropping the first's change. Returns the stored value.
        """
        with self._settings_write() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            merged = merge_fn(row['value'] if row else None)
            self._upsert_setting(conn, key, merged, is_default=False)
        return merged

    def clear_setting(self, key: str):
        """Delete a setting row outright so it reads as unset."""
        conn = self.get_connection()
        conn.execute("DELETE FROM settings WHERE key = ?", (key,))
        if not self.in_settings_transaction():
            conn.commit()

    def clear_setting_if_equal(self, key: str, expected: str) -> bool:
        """Delete a setting row only while it still holds `expected`.

        One statement, so a writer racing the caller's read keeps its value.
        Returns whether a row was deleted.
        """
        conn = self.get_connection()
        cursor = conn.execute(
            "DELETE FROM settings WHERE key = ? AND value = ?", (key, expected))
        conn.commit()
        return cursor.rowcount > 0

    def reset_setting(self, key: str):
        """Reset a setting to its default value (SETTINGS_REGISTRY-driven).

        Secret keys (provider api keys) are deleted so the ``llm_client`` env-var
        fallback takes over; an empty-string row would read as "configured but
        empty" and trip the plaintext-secret warning. Model keys with no operator
        env value resolve to None and are deleted the same way.
        """
        spec = SETTINGS_REGISTRY.get(key)
        if spec is None or not spec.resettable:
            return False

        if spec.secret:
            self.clear_secret(key)
            return True

        if spec.stage_tunable:
            # Clear the row (empty value, is_default=True) so read-time resolution takes
            # over; mirrors api.settings.ad_detection._apply_stage_tunables and avoids
            # stringifying None for the reasoning budget/level defaults.
            self.set_setting(key, "", is_default=True)
            return True

        # env_backed keys fall through: registry_default() resolves them via
        # resolve_env_backed_default (they carry no reset_factory).
        value = spec.reset_factory() if spec.reset_factory else registry_default(key)
        if value is None:
            self.clear_setting(key)
            return True
        self.set_setting(key, value, is_default=True)
        return True

    def get_secret(self, key: str) -> str | None:
        """Return a decrypted secret, or None if unset.

        Legacy plaintext rows (no envelope prefix) still work until re-saved.
        """
        return self.decode_secret(self.get_setting(key))

    def decode_secret(self, raw: str | None) -> str | None:
        """The plaintext of a stored secret value already read, or None when unset or unreadable."""
        if not raw:
            return None
        if not is_ciphertext(raw):
            return raw
        try:
            return decrypt(self, raw)
        except CryptoUnavailableError:
            logger.warning("secrets_crypto unavailable; skipping decrypt")
            return None
        except Exception:
            logger.exception("secrets_crypto decrypt failed")
            return None

    def set_secret(self, key: str, plaintext: str):
        """Encrypt and store a secret.

        An enc:v1: input (UI round-trip of a masked field) is kept verbatim only if
        it decrypts under the current DEK, else treated as plaintext, so a bogus
        envelope cannot become an undecryptable secret (creds-3)."""
        if is_ciphertext(plaintext):
            try:
                decrypt(self, plaintext)  # verify it round-trips under our DEK
                self.set_setting(key, plaintext)
                return
            except CryptoUnavailableError:
                # Crypto not configured; can't verify or re-encrypt. Preserve
                # the legacy behavior of storing the envelope verbatim.
                self.set_setting(key, plaintext)
                return
            except Exception:
                logger.warning("set_secret: enc:v1: value did not decrypt; treating as plaintext")
        self.set_setting(key, encrypt(self, plaintext))

    def clear_secret(self, key: str):
        """Remove a stored secret so env-var fallback takes over.

        Deletes the row rather than writing an empty string, which would leave a
        readable residue row.
        """
        self.clear_setting(key)

    # ========== System Settings Methods (for schema versioning) ==========

    def get_system_setting(self, key: str) -> str | None:
        """Get a system setting value."""
        conn = self.get_connection()
        cursor = conn.execute(
            "SELECT value FROM system_settings WHERE key = ?", (key,)
        )
        row = cursor.fetchone()
        return row['value'] if row else None

    def set_system_setting(self, key: str, value: str):
        """Set a system setting value."""
        value = redact_setting_value(key, value)
        conn = self.get_connection()
        conn.execute(
            """INSERT INTO system_settings (key, value, updated_at)
               VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
               ON CONFLICT(key) DO UPDATE SET
                 value = excluded.value,
                 updated_at = excluded.updated_at""",
            (key, value)
        )
        conn.commit()

    def get_pricing_last_updated(self) -> str | None:
        """Get the most recent updated_at from model_pricing table."""
        conn = self.get_connection()
        cursor = conn.execute("SELECT MAX(updated_at) as last_updated FROM model_pricing")
        row = cursor.fetchone()
        return row['last_updated'] if row else None

    def get_model_pricing(self, source: str = None) -> list[dict]:
        """Get model pricing entries, optionally filtered by source."""
        conn = self.get_connection()
        if source:
            cursor = conn.execute(
                """SELECT match_key, raw_model_id, display_name,
                          input_cost_per_mtok, output_cost_per_mtok,
                          cache_read_cost_per_mtok, source, updated_at
                   FROM model_pricing WHERE source = ?
                   ORDER BY display_name""",
                (source,)
            )
        else:
            cursor = conn.execute(
                """SELECT match_key, raw_model_id, display_name,
                          input_cost_per_mtok, output_cost_per_mtok,
                          cache_read_cost_per_mtok, source, updated_at
                   FROM model_pricing ORDER BY display_name"""
            )
        return [
            {
                'matchKey': row['match_key'],
                'rawModelId': row['raw_model_id'],
                'displayName': row['display_name'],
                'inputCostPerMtok': row['input_cost_per_mtok'],
                'outputCostPerMtok': row['output_cost_per_mtok'],
                'cacheReadCostPerMtok': row['cache_read_cost_per_mtok'],
                'source': row['source'],
                'updatedAt': row['updated_at'],
            }
            for row in cursor
        ]

    def seed_default_pricing(self):
        """Seed model_pricing from DEFAULT_MODEL_PRICING.

        Serves as the empty-table fallback when a live fetch fails and as a
        post-fetch backfill for known models the live source has not published yet.
        ON CONFLICT DO NOTHING leaves existing rows alone; rows get source='default'
        so a later live fetch overwrites them via DO UPDATE.
        """
        conn = self.get_connection()
        inserted = 0
        for model_id, info in DEFAULT_MODEL_PRICING.items():
            key = normalize_model_key(model_id)
            cursor = conn.execute(
                """INSERT INTO model_pricing
                       (model_id, match_key, raw_model_id, display_name,
                        input_cost_per_mtok, output_cost_per_mtok, source)
                   VALUES (?, ?, ?, ?, ?, ?, 'default')
                   ON CONFLICT(match_key) DO NOTHING""",
                (model_id, key, model_id, info['name'], info['input'], info['output'])
            )
            if cursor.rowcount > 0:
                inserted += 1
        conn.commit()
        if inserted > 0:
            logger.info(f"Seeded {inserted} default model pricing entries")

    def upsert_fetched_pricing(self, models: list[dict], source: str):
        """Bulk upsert pricing fetched from an external source. Rejects negative rows (#237).

        A row's '_source' key (set by fetch_pricing_chain) overrides the 'source'
        parameter so the stored source reflects true provenance.
        """
        conn = self.get_connection()
        # Deduplicate by match_key (last entry wins) to avoid PK/UNIQUE conflict
        seen = {}
        for m in models:
            seen[m['match_key']] = m
        models = list(seen.values())
        for m in models:
            if m['input_cost_per_mtok'] < 0 or m['output_cost_per_mtok'] < 0:
                logger.warning(
                    "Rejecting negative pricing for %s (in=%s out=%s, source=%s)",
                    m.get('raw_model_id'), m['input_cost_per_mtok'],
                    m['output_cost_per_mtok'], source,
                )
                continue
            row_source = m.get('_source') or source
            conn.execute(
                """INSERT INTO model_pricing
                       (model_id, match_key, raw_model_id, display_name,
                        input_cost_per_mtok, output_cost_per_mtok,
                        cache_read_cost_per_mtok, source)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(match_key) DO UPDATE SET
                     raw_model_id = excluded.raw_model_id,
                     display_name = excluded.display_name,
                     input_cost_per_mtok = excluded.input_cost_per_mtok,
                     output_cost_per_mtok = excluded.output_cost_per_mtok,
                     cache_read_cost_per_mtok = excluded.cache_read_cost_per_mtok,
                     source = excluded.source,
                     updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')""",
                (m['raw_model_id'], m['match_key'], m['raw_model_id'], m['display_name'],
                 m['input_cost_per_mtok'], m['output_cost_per_mtok'],
                 m.get('cache_read_cost_per_mtok'), row_source)
            )
        conn.commit()
