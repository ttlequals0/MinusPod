"""Portable runtime configuration export, validation, preview, and apply."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import re
from datetime import datetime, timezone
from collections.abc import Callable
from email.utils import parseaddr
from functools import partial
from typing import NamedTuple
from urllib.parse import urlsplit

import community_consent
import email_service
import audiobookshelf_sync
import gpodder_sync
import streaming_jit
import webhook_service
from config import (
    FETCHED_RETENTION_GRACE_DAYS_MAX, FETCHED_RETENTION_GRACE_DAYS_MIN,
    RSS_REFRESH_MINUTES_MAX, RSS_REFRESH_MINUTES_MIN,
    PRICING_OVERRIDE_OPTIONAL, PRICING_OVERRIDE_REQUIRED,
    PODCAST_SEARCH_PROVIDERS, STAGE_TUNABLE_PAYLOAD_KEYS, SETTING_CONSTRAINTS,
    SYSTEMONE_TUNABLE_DEFAULTS, SYSTEMONE_TUNABLE_PROFILE_KEYS,
    cue_only_missing_roles_for_feed,
    get_env_backed_int, get_stage_tunable, resolve_community_sync_categories,
    resolve_feed_processing_mode, resolve_jit_blocked_user_agents,
    skip_transcription_error,
    resolve_segment_category_actions_map, resolve_max_ad_duration_confirmed,
    resolve_segment_override_actions_map, segment_override_actions_error,
    inserted_ad_row_for_legacy_switch,
    SEARCH_PROVIDER_ITUNES, SEARCH_PROVIDER_PODCASTINDEX,
    AUTO_PROCESS_MAX_AGE_ERROR, valid_auto_process_max_age,
)
from db_backup_service import (
    DEFAULT_CRON as DB_BACKUP_DEFAULT_CRON,
    KEEP_COUNT_MAX, KEEP_COUNT_MIN, validate_backup_dest,
)
from database.ad_scope import UnknownPlatform, validate_platform_override
from database.client_settings import client_limit
from database.podcasts import FEED_TYPES, MAX_NETWORK_ID_CHARS, ONEOFF_KIND, ONEOFFS_SLUG, normalize_network_id
from database.listening_sessions import BACKUP_ROLLUP_FIELDS, BACKUP_ROLLUP_KEYS, backup_rollup
from database.profiles import ProfileError, validate_username
from database.settings import SETTINGS_REGISTRY, registry_default
from listening_sessions import MAX_ROLLUP_ROWS, check_rollup_row
import listening_sync
import ui_preferences
from sync_common import field_error
from systemone.tuning import (
    LEGACY_REVIEW_FIELDS, SystemOneSettingsError, drop_legacy_review_fields, merge_profile,
    profile_from_snapshot,
)
from fx_rates import FxRateError, get_usd_rate
from llm_route import SAME_AS_DETECTION, VALID_SLOTS
from pattern_cleanup import BATCH_SIZE_RANGE
from pattern_usage import UNUSED_DAYS_RANGE
from podping_listener import get_podping_nodes, normalize_podping_nodes
from youtube.settings import validate_yt_int
from rate_limit_hold import clear_holds_for_provider_change
from request_headers import HeaderValidationError, validate_stored_headers
from secrets_crypto import REQUEST_HEADER_SETTINGS, SECRET_SETTING_KEYS, decrypt, is_available, is_ciphertext
from utils.cron import is_valid_expression
from utils.safe_http import validate_feed_source_url
from utils.secret_writes import SecretWriteRejected, set_or_clear_secret
from utils.url import SSRFError, ssrf_reject_text, URL_SPACE_OR_CONTROL_RE, reject_url_whitespace
from utils.time import now_ms, utc_now_iso
from utils.validation import is_dangerous_slug, is_http_url, is_valid_slug
from utils.community_tags import server_origin
from utils.feed_guid import compute_feed_guid
from utils.opml import podcast_title

GPODDER_PASSWORD_REMOVED = (
    'The gPodder server or username changed without a password, so the saved password was removed. '
    'Enter it again in Settings.')
ABS_KEY_REMOVED = (
    'The Audiobookshelf server changed without an API key, so the saved key was removed. '
    'Enter it again in Settings.')
FORMAT = 'minuspod-runtime-config'
FORMAT_VERSION = 1
MAX_CONFIG_REQUEST_BYTES = 10 * 1024 * 1024
LISTENING_SECTION_KEYS = frozenset({'progress', 'upNext', 'statistics', 'items', 'libraryId', 'omitted',
                                    'sessions', 'rollups', 'countersClosed'})
LISTENING_OMISSIONS = ([], ['items'], ['items', 'sessions'], ['items', 'sessions', 'statistics'])  # what an oversize export drops, in order
LISTENING_SESSION_ROW_BYTES = 650  # estimated JSON size of one exported session (about 595 measured)
LISTENING_ITEM_ROW_BYTES = 150  # estimated JSON overhead of one exported item around its value
LISTENING_STATISTICS_ROW_BYTES = 200  # estimated JSON size of one exported statistics day
EXCLUDED_SETTING_PREFIXES = ('job_run_requested:',)
RUN_STATE_SETTINGS = frozenset(key for key, spec in SETTINGS_REGISTRY.items() if spec.run_state)
EXCLUDED_SETTINGS = RUN_STATE_SETTINGS | frozenset({
    'pattern_cleanup_schedule_anchor', 'provider_budget_fx_fetched_at',
    'provider_budget_fx_source_date', 'provider_budget_fx_rate',
    'provider_crypto_salt', 'provider_config_revision', 'config_transfer_revision',
    # instance-local setup state: saved address, generated token, key acknowledgement
    'base_url', 'setup_completed', 'generated_setup_token', 'encryption_key_backup_acknowledged',
    # pattern server consent and identity belong to this instance; its sync run state is flagged in the registry
    'community_consent', 'community_instance_id', 'community_sync_slot',
    # the relay identity and its on/off switch belong to this instance
    'culvert_enabled', 'culvert_server_url', 'culvert_route_token', 'culvert_instance_secret', 'culvert_slug_key',
    'culvert_pending_secret',
    # model fields to restore after none are tied to this instance's accounts
    'llm_pre_none_identity',
    # yt-dlp runtime status is instance state, not configuration
    'youtube_ytdlp_version', 'youtube_ytdlp_last_update_at',
    'youtube_ytdlp_last_check_at', 'youtube_ytdlp_last_error',
    # the addresses a client reaches this instance on belong to this instance
    'client_addresses', 'client_poke_allowed_hosts', 'client_poke_access_tokens',
    # the media address and the switch that sends it feed keys belong to this instance's delivery layer
    'media_base_url', 'media_send_feed_keys', 'media_keys_origin',
    # proxy URL may embed credentials
    'youtube_proxy_url',
})
EXTRA_SETTINGS = frozenset({
    'model_pricing_overrides', 'retention_days', 'original_retention_days',
    'podcast_search_provider', 'community_sync_enabled',
    'community_patterns_matching_enabled',
    'update_check_enabled', 'update_channel',
    'update_patterns_from_reviewer_adjustments', 'min_trim_threshold',
    'email_enabled', 'email_events', 'email_smtp_host', 'email_smtp_port',
    'email_smtp_security', 'email_smtp_username', 'email_smtp_from',
    'email_recipients', 'email_smtp_password', 'webhooks',
    'db_backup_enabled', 'db_backup_cron', 'db_backup_dest',
    'db_backup_keep_count', 'feed_auth_key', 'podping_nodes',
})
PORTABLE_SETTINGS = frozenset(SETTINGS_REGISTRY) | EXTRA_SETTINGS
PORTABLE_SETTINGS -= EXCLUDED_SETTINGS
PATTERN_CLEANUP_SETTINGS = frozenset({
    'pattern_cleanup_enabled', 'pattern_cleanup_auto_apply_new', 'pattern_cleanup_cron',
    'pattern_cleanup_batch_size', 'pattern_cleanup_unused_days', 'pattern_cleanup_provider',
    'pattern_cleanup_model',
})
RAW_TRANSFER_SETTINGS = PATTERN_CLEANUP_SETTINGS | {'notification_timezone'}
NULLABLE_OPTIONAL_SETTINGS = frozenset({
    'audio_replacement_sound_enabled', 'audio_mp3_stream_copy_enabled',
    'verification_model', 'chapters_model', 'pattern_cleanup_model',
    'secondary_provider', 'failover_llm_provider',
    'llm_timeout_seconds', 'llm_max_retries',
    'secondary_llm_timeout_seconds', 'secondary_llm_max_retries',
    'failover_llm_timeout_seconds', 'failover_llm_max_retries',
    'failover_whisper_max_attempts', 'detection_reasoning_budget',
    'detection_reasoning_level', 'verification_reasoning_budget',
    'verification_reasoning_level', 'reviewer_reasoning_budget',
    'reviewer_reasoning_level', 'chapter_boundary_reasoning_budget',
    'chapter_boundary_reasoning_level', 'chapter_title_reasoning_budget',
    'chapter_title_reasoning_level', 'ollama_num_ctx',
})
STRUCTURED_SETTING_TYPES = {
    'email_events': list,
    'jit_blocked_user_agents': list,
    'model_pricing_overrides': dict,
    'podping_nodes': list,
    'segment_category_actions': dict,
    'segment_override_actions': dict,
    'community_sync_categories': list,
    'webhooks': list,
    'ui_preferences': dict,
    **{key: dict for key in SYSTEMONE_TUNABLE_PROFILE_KEYS.values()},
}

SECRET_ENV = {
    'anthropic_api_key': 'ANTHROPIC_API_KEY',
    'openai_api_key': 'OPENAI_API_KEY',
    'systemone_api_key': 'SYSTEMONE_API_KEY',
    'typesafe_api_key': 'TYPESAFE_API_KEY',
    'openrouter_api_key': 'OPENROUTER_API_KEY',
    'ollama_api_key': 'OLLAMA_API_KEY',
    'secondary_provider_api_key': 'SECONDARY_PROVIDER_API_KEY',
    'whisper_api_key': 'WHISPER_API_KEY',
    'failover_llm_api_key': 'FAILOVER_LLM_API_KEY',
    'failover_whisper_api_key': 'FAILOVER_WHISPER_API_KEY',
    'podcast_index_api_key': 'PODCAST_INDEX_API_KEY',
    'podcast_index_api_secret': 'PODCAST_INDEX_API_SECRET',
    'email_smtp_password': 'EMAIL_SMTP_PASSWORD',
}
BOOLEAN_EXTRA_SETTINGS = frozenset({
    'community_sync_enabled', 'community_patterns_matching_enabled', 'update_check_enabled',
    'update_patterns_from_reviewer_adjustments', 'email_enabled', 'db_backup_enabled',
    'adaptive_refresh_enabled',
})

YT_INT_COLUMNS = {
    'yt_process_delay_minutes_override': 'processDelayMinutes',
    'yt_probe_attempts_override': 'sbProbeAttempts',
    'yt_probe_interval_minutes_override': 'sbProbeIntervalMinutes',
}
YOUTUBE_BOOL_COLUMNS = (
    'youtube_include_shorts', 'yt_llm_fallback_override', 'yt_ceiling_llm_fallback_override',
    'yt_llm_on_top_override',
    'yt_captions_override', 'yt_hide_private_override', 'yt_transcribe_override',
)
_YOUTUBE_COLUMN_ORDER = ('youtube_source_kind', 'youtube_source_id', *YOUTUBE_BOOL_COLUMNS, *YT_INT_COLUMNS,
                         'title_prefix_author')
YOUTUBE_COLUMNS = frozenset(_YOUTUBE_COLUMN_ORDER)
FEED_COLUMNS = (
    'title', 'description', 'source_url', 'network_id', 'dai_platform', 'dai_platform_override',
    'network_id_override', 'audio_analysis_override', 'auto_process_override', 'abs_sync_excluded',
    'auto_process_max_age_hours_override',
    'language_override', 'download_user_agent_override', 'feed_user_agent_override',
    'title_override', 'description_override', 'detection_notes', 'detection_mode', 'chapter_notes',
    'chapters_mode', 'chapters_in_notes', 'review_links_in_notes',
    'processing_summary_in_notes', 'use_publisher_assets',
    'show_notes_chapters', 'own_episode_guids',
    'cue_template_score_override', 'cue_create_from_pairs_override',
    'cue_cut_matches_override',
    'cue_pair_min_break_override', 'cue_pair_max_break_override',
    'cue_pair_max_break_fraction_override', 'cue_snap_confidence_override',
    'cue_snap_lead_override', 'cue_snap_lag_override', 'cue_block_reach_override',
    'silence_snap_enabled',
    'transition_snap_enabled', 'max_ad_duration_override',
    'max_ad_duration_reject_override', 'ad_detection_exclude_start_override',
    'splice_veto_enabled', 'cue_gated_approval', 'differential_fetch_enabled',
    'differential_fetch_mode', 'max_episodes', 'only_expose_processed_episodes',
    'require_manual_approval',
    'website_url', 'passthrough_enabled', 'direct_enabled', 'device_added', 'skip_ad_detection',
    'segment_category_actions', 'segment_override_actions', 'detect_show_segments', 'skip_second_pass',
    'snip_short_asks', 'hold_for_review',
    'transcript_differential', 'skip_transcription', 'cue_only_safety',
    'queue_priority', 'queue_order', 'title_skip_patterns', 'title_include_patterns',
    'description_skip_patterns',
    'description_trim_pattern', 'description_trim_mode',
    'title_skip_action', 'min_duration_seconds', 'max_duration_seconds',
    'low_ad_yield_action', 'episode_logs', 'retention_days_override',
    'keep_original_audio_override', 'author', 'explicit',
    'audio_replacement_sound_override', 'audio_mp3_stream_copy_override',
    'audio_normalize_override', 'vad_gap_cut_speechless_override',
    'stream_jit_override', 'stream_followup_override', 'media_address_override',
    'categories', 'p20_channel_json',
    *_YOUTUBE_COLUMN_ORDER,
)
# Feed settings an older export carries that are accepted and ignored on import.
RETIRED_FEED_COLUMNS = frozenset({'user_tags'})
YOUTUBE_SOURCE_RE = re.compile(r'youtube://(playlist|channel|video|oneoff)/[A-Za-z0-9_-]+')
YOUTUBE_ID_RE = re.compile(r'[A-Za-z0-9_-]+')
FEED_JSON_COLUMNS = frozenset({
    'segment_category_actions', 'segment_override_actions', 'title_skip_patterns', 'title_include_patterns',
    'description_skip_patterns', 'categories', 'p20_channel_json',
})
FEED_BOOL_COLUMNS = frozenset({
    'abs_sync_excluded', 'own_episode_guids', 'silence_snap_enabled', 'transition_snap_enabled',
    'splice_veto_enabled', 'cue_gated_approval', 'only_expose_processed_episodes',
    'title_prefix_author', 'show_notes_chapters',
    'require_manual_approval',
    'passthrough_enabled', 'direct_enabled', 'device_added', 'skip_ad_detection', 'detect_show_segments',
    'snip_short_asks', 'hold_for_review',
    'skip_second_pass', 'transcript_differential', 'skip_transcription',
    'explicit', 'cue_create_from_pairs_override', 'cue_cut_matches_override',
    'differential_fetch_enabled',
    'keep_original_audio_override',
    'audio_replacement_sound_override', 'audio_mp3_stream_copy_override',
    'audio_normalize_override', 'vad_gap_cut_speechless_override',
    'stream_jit_override', 'stream_followup_override', 'media_address_override',
    *YOUTUBE_BOOL_COLUMNS,
})


class ConfigTransferError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _setting_raw_value(db, key, raw_settings=None):
    raw_settings = raw_settings if raw_settings is not None else db.get_all_settings()
    raw_entry = raw_settings.get(key)
    raw_value = raw_entry.get('value') if isinstance(raw_entry, dict) else None
    if key in {
            'system_prompt_override', 'verification_prompt_override',
            'review_prompt_override', 'resurrect_prompt_override',
            'chapter_prompt_override'}:
        return raw_value or ''
    if key == 'claude_model':
        return raw_value or ''
    if key == 'detection_provider':
        return raw_value or 'primary'
    if key in ('verification_provider', 'chapters_provider'):
        return raw_value or SAME_AS_DETECTION
    if key in {'verification_model', 'chapters_model', 'pattern_cleanup_model',
               'secondary_provider', 'failover_llm_provider'}:
        return raw_value
    if key == 'podping_nodes':
        return get_podping_nodes(db)
    if key == 'model_pricing_overrides':
        return db.get_model_pricing_overrides()
    if key == 'pattern_cleanup_provider':
        return db.get_setting(key) or ''
    if key in {
            'email_enabled', 'email_events', 'email_smtp_host', 'email_smtp_port',
            'email_smtp_security', 'email_smtp_username', 'email_smtp_from',
            'email_recipients'}:
        email_config = email_service.load_email_config(db)
        return {
            'email_enabled': email_config.enabled,
            'email_events': email_config.events,
            'email_smtp_host': email_config.host,
            'email_smtp_port': email_config.port,
            'email_smtp_security': email_config.security,
            'email_smtp_username': email_config.username,
            'email_smtp_from': email_config.from_addr,
            'email_recipients': ', '.join(email_config.recipients),
        }[key]
    if key == 'webhooks':
        return webhook_service.load_webhooks(db)
    if key == 'retention_days':
        return int(db.get_setting('retention_days') or '30')
    if key == 'original_retention_days':
        retention_days = _setting_raw_value(db, 'retention_days', raw_settings)
        return int(db.get_setting('original_retention_days') or retention_days)
    if key == 'min_trim_threshold':
        return db.get_setting_float('min_trim_threshold', default=20.0)
    if key == 'update_patterns_from_reviewer_adjustments':
        return db.get_setting_bool(key, default=True)
    if key == 'community_sync_enabled':
        return False
    if key == 'community_patterns_matching_enabled':
        return db.get_setting_bool(key, default=True)
    if key == 'db_backup_enabled':
        return db.get_setting_bool(key, default=False)
    if key == 'db_backup_cron':
        return db.get_setting(key) or DB_BACKUP_DEFAULT_CRON
    if key == 'db_backup_dest':
        return db.get_setting(key) or ''
    if key == 'db_backup_keep_count':
        return int(db.get_setting(key) or str(KEEP_COUNT_MIN))
    if key == 'update_check_enabled':
        return db.get_setting_bool(key, default=True)
    if key == 'update_channel':
        return db.get_setting(key) or 'stable'
    if key == 'podcast_search_provider':
        explicit = db.get_setting(key)
        if explicit in PODCAST_SEARCH_PROVIDERS:
            return explicit
        api_key = _setting_raw_value(db, 'podcast_index_api_key', raw_settings)
        api_secret = _setting_raw_value(db, 'podcast_index_api_secret', raw_settings)
        return (SEARCH_PROVIDER_PODCASTINDEX if api_key and api_secret
                else SEARCH_PROVIDER_ITUNES)
    spec = SETTINGS_REGISTRY.get(key)
    if spec and spec.stage_tunable:
        return get_stage_tunable(key, settings=raw_settings)
    entry = (raw_settings or {}).get(key)
    value = entry.get('value') if isinstance(entry, dict) else db.get_setting(key)
    if key in SECRET_SETTING_KEYS:
        if value and is_ciphertext(value):
            value = decrypt(db, value)
        if not value:
            value = os.environ.get(SECRET_ENV.get(key, ''), '')
        if key == 'openai_api_key' and value == 'not-needed':
            return None
        return value if value else None
    if key == 'segment_category_actions':
        return resolve_segment_category_actions_map(value)
    if key == 'segment_override_actions':
        return resolve_segment_override_actions_map(value)
    if key == 'community_sync_categories':
        return resolve_community_sync_categories(value)
    if key == 'jit_blocked_user_agents':
        return resolve_jit_blocked_user_agents(value)
    if value is None and key in SETTINGS_REGISTRY:
        value = registry_default(key)
    return value


def _current_setting_value(db, key, setting_snapshot):
    value = setting_snapshot.get(key)
    if key in SECRET_SETTING_KEYS and value and is_ciphertext(value):
        return decrypt(db, value)
    return value


def _email_address_invalid(address):
    if any(char in address for char in '\r\n '):
        return True
    _, parsed = parseaddr(address)
    return parsed != address or '@' not in parsed.strip('@')


def _portable_integer(key, value):
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and re.fullmatch(r'[+-]?\d+', value.strip()):
        return int(value)
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        raise ConfigTransferError(f'{key} has an invalid stored integer', 409) from None
    if not math.isfinite(numeric) or not numeric.is_integer():
        raise ConfigTransferError(f'{key} has an invalid stored integer', 409)
    return int(numeric)


def _portable_value(key, value):
    if value is None:
        return None
    if key == 'provider_budget_display_currency':
        return str(value).upper()
    if key in SECRET_SETTING_KEYS:
        return str(value)
    if not isinstance(value, str):
        return value
    spec = SETTINGS_REGISTRY.get(key)
    if spec and spec.env_backed and key in SETTING_CONSTRAINTS and SETTING_CONSTRAINTS[key].kind == 'int':
        # Same read-time fallback as every other reader: a blank or bad row means the default.
        return get_env_backed_int(key, settings={key: {'value': value}})
    if key in {'llm_timeout_seconds', 'secondary_llm_timeout_seconds'}:
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ConfigTransferError(f'{key} has an invalid stored timeout', 409) from None
        if not math.isfinite(number) or number <= 0:
            raise ConfigTransferError(f'{key} has an invalid stored timeout', 409)
        return int(number) if number.is_integer() else number
    structured_type = STRUCTURED_SETTING_TYPES.get(key)
    if structured_type:
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    if spec and spec.payload_factory:
        contract = spec.payload_factory()
        if isinstance(contract, bool):
            return value.strip().lower() in ('true', '1', 'yes', 'on')
        if isinstance(contract, int):
            return _portable_integer(key, value)
        if isinstance(contract, float):
            return float(value)
        if isinstance(contract, (dict, list)):
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError:
                return value
            return parsed
    kind = spec.payload_kind if spec else ''
    if key == 'email_smtp_port':
        return _portable_integer(key, value)
    if key in ('retention_days', 'original_retention_days', 'db_backup_keep_count'):
        return _portable_integer(key, value)
    if kind == 'bool':
        return value.strip().lower() in ('true', '1', 'yes', 'on')
    if kind == 'int':
        return _portable_integer(key, value)
    if kind == 'float':
        return float(value)
    if key == 'min_trim_threshold':
        return float(value)
    if key in BOOLEAN_EXTRA_SETTINGS:
        return value.strip().lower() == 'true'
    return value


def _decode_feed_value(column, value):
    if value is None:
        return None
    if column in FEED_JSON_COLUMNS:
        try:
            return json.loads(value) if isinstance(value, str) else value
        except (TypeError, ValueError):
            raise ConfigTransferError(f'Feed field {column} contains invalid JSON') from None
    if column in FEED_BOOL_COLUMNS:
        return bool(value)
    return value


def export_config(db, app_version):
    settings = {}
    raw_settings = db.get_all_settings()
    for key in sorted(PORTABLE_SETTINGS):
        value = _setting_raw_value(db, key, raw_settings)
        if value is not None or key in NULLABLE_OPTIONAL_SETTINGS:
            settings[key] = _portable_value(key, value)
            if key in SYSTEMONE_TUNABLE_PROFILE_KEYS.values() and isinstance(settings[key], dict):
                settings[key] = drop_legacy_review_fields(settings[key])
    cols = ', '.join(('slug', 'feed_type', *FEED_COLUMNS))
    rows = db.get_connection().execute(
        f'SELECT {cols} FROM podcasts ORDER BY slug'  # noqa: S608
    ).fetchall()
    feeds = []
    for row in rows:
        columns = FEED_COLUMNS
        if row['feed_type'] not in ('local', 'youtube'):
            columns = tuple(column for column in columns
                            if column not in {'author', 'explicit', 'categories', 'p20_channel_json'})
        if row['feed_type'] != 'youtube':
            columns = tuple(column for column in columns if column not in YOUTUBE_COLUMNS)
        elif row['youtube_source_kind'] != ONEOFF_KIND:
            columns = tuple(column for column in columns if column != 'title_prefix_author')
        if row['feed_type'] == 'recents':
            columns = ('title', 'description', 'source_url')
        feeds.append({
            'slug': row['slug'],
            'feedType': row['feed_type'],
            'settings': {column: _decode_feed_value(column, row[column])
                         for column in columns},
        })
    document = {
        'format': FORMAT,
        'formatVersion': FORMAT_VERSION,
        'appVersion': str(app_version),
        'exportedAt': datetime.now(timezone.utc).isoformat(),
        'containsSecrets': True,
        'settings': settings,
        'feeds': feeds,
    }
    selected = [feed['slug'] for feed in feeds]
    with db.transaction(immediate=False) as conn:
        profiles = [(p['id'], p['username']) for p in db.list_profiles()]
        step, bases = _first_listening_step(db, conn, document, selected, profiles)
        steps = LISTENING_OMISSIONS[step:]
        for omit in steps:
            sections = {}
            for profile_id, username in profiles:
                # A profile with no sessions has none to leave out, so it never reports them.
                names = [n for n in omit if n != 'sessions' or db.listening_session_count(conn, profile_id=profile_id)]
                listening = db.listening_export(
                    items='items' not in names, statistics='statistics' not in names,
                    conn=conn, base=bases[profile_id], profile_id=profile_id)
                if 'sessions' not in names:
                    sessions = db.listening_backup_sessions(conn, profile_id=profile_id)
                    if sessions:
                        listening['sessions'] = sessions
                if names:
                    listening['omitted'] = names
                    listening.pop('libraryId', None)  # the importing server keeps its own id, so apps send their data again
                if any(listening.get(key) for key in ('progress', 'statistics', 'items', 'sessions', 'rollups', 'countersClosed')) \
                        or listening.get('upNext', {}).get('items') or names:
                    sections[username] = listening
            if sections:
                document['listening'] = {'profiles': sections}
            try:
                _validate_request_envelope(document, 'everything', selected)
                break
            except ConfigTransferError as exc:
                if exc.status != 413 or omit is steps[-1]:
                    raise
    return document


def _first_listening_step(db, conn, document, selected, profiles):
    """Index into LISTENING_OMISSIONS of the first attempt whose estimated size fits, plus each profile's base data."""
    base = dict(document)
    bases, sections, item_size, statistics, session_size = {}, {}, 0, 0, 0
    for profile_id, username in profiles:
        section = db.listening_export(items=False, statistics=False, conn=conn, profile_id=profile_id)
        rollups = [backup_rollup(r) for r in db.listening_export_rollups(conn, profile_id=profile_id)]
        if rollups:
            section['rollups'] = rollups
        if db.listening_counters_closed(conn, profile_id=profile_id):
            section['countersClosed'] = True
        bases[profile_id] = section
        if section['progress'] or section.get('upNext', {}).get('items') or rollups or section.get('countersClosed'):
            sections[username] = section
        _, item_bytes, item_rows = db.listening_item_totals(conn, profile_id=profile_id)
        item_size += item_bytes + item_rows * LISTENING_ITEM_ROW_BYTES
        statistics += db.listening_statistics_count(conn, profile_id=profile_id) * LISTENING_STATISTICS_ROW_BYTES
        session_size += db.listening_session_count(conn, profile_id=profile_id) * LISTENING_SESSION_ROW_BYTES
    if sections:
        base['listening'] = {'profiles': sections}
    size = _envelope_size(base, 'everything', selected)
    for step, rest in enumerate((item_size + session_size + statistics, session_size + statistics, statistics)):
        if size + rest <= MAX_CONFIG_REQUEST_BYTES:
            return step, bases
    return len(LISTENING_OMISSIONS) - 1, bases


def _has_surrogate(text: str) -> bool:
    return any('\ud800' <= char <= '\udfff' for char in text)


def _canonical_json(value):
    try:
        text = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
        text.encode('utf-8')
        return text
    except (RecursionError, UnicodeEncodeError, ValueError, TypeError):
        raise ConfigTransferError('Configuration contains invalid JSON values') from None


def _input_json_bytes(value) -> bytes:
    """Encode untrusted input for sizing or hashing; listening items may carry bad values skipped per item."""
    try:
        return json.dumps(
            value, sort_keys=True, separators=(',', ':'), ensure_ascii=False,
        ).encode('utf-8', errors='surrogatepass')
    except (RecursionError, ValueError, TypeError):
        raise ConfigTransferError('Configuration contains invalid JSON values') from None


def _envelope_size(document, scope, selected_feeds):
    envelope = {
        'document': document,
        'scope': scope,
        'selectedFeeds': selected_feeds,
        'previewToken': '0' * 64,
    }
    return len(_input_json_bytes(envelope))


def _validate_request_envelope(document, scope, selected_feeds=None):
    if _envelope_size(document, scope, selected_feeds) > MAX_CONFIG_REQUEST_BYTES:
        raise ConfigTransferError('Configuration transfer exceeds the 10 MiB request limit', 413)


def _percent_encode(match: re.Match) -> str:
    return ''.join(f'%{byte:02X}' for byte in match.group().encode('utf-8'))


def _import_source_url(url: str) -> str:
    """The URL trimmed, with only its whitespace and control chars percent-encoded; older versions stored them raw."""
    return URL_SPACE_OR_CONTROL_RE.sub(_percent_encode, url.strip())


def _validate_document(document):
    if len(_input_json_bytes(document)) > MAX_CONFIG_REQUEST_BYTES:
        raise ConfigTransferError('Configuration file exceeds the 10 MiB request limit', 413)
    if not isinstance(document, dict) or document.get('format') != FORMAT:
        raise ConfigTransferError('File is not a MinusPod runtime configuration export')
    if set(document) - {'format', 'formatVersion', 'appVersion', 'exportedAt',
                        'containsSecrets', 'settings', 'feeds', 'listening'}:
        raise ConfigTransferError('File contains unsupported top-level fields')
    version = document.get('formatVersion')
    if isinstance(version, bool) or not isinstance(version, int) or version > FORMAT_VERSION or version < 1:
        raise ConfigTransferError('Unsupported configuration format version')
    settings = document.get('settings', {})
    feeds = document.get('feeds', [])
    if not isinstance(settings, dict) or not isinstance(feeds, list):
        raise ConfigTransferError('settings must be an object and feeds must be an array')
    settings = _translate_retired_settings(settings)
    unknown = sorted(set(settings) - PORTABLE_SETTINGS)
    # Reviewer tuning from older exports is accepted and ignored.
    unknown += sorted(
        f'{key}.{field}' for key in SYSTEMONE_TUNABLE_PROFILE_KEYS.values()
        if isinstance(settings.get(key), dict) for field in LEGACY_REVIEW_FIELDS & set(settings[key]))
    if any(key in EXCLUDED_SETTINGS or key.startswith(EXCLUDED_SETTING_PREFIXES) or key in {
            'flask_secret_key', 'app_password', 'provider_crypto_salt',
            'provider_config_revision'} for key in settings):
        raise ConfigTransferError('File contains non-transferable runtime or account settings')
    seen = set()
    checked_feeds = []
    for feed in feeds:
        if not isinstance(feed, dict) or not isinstance(feed.get('settings', {}), dict):
            raise ConfigTransferError('Each feed must be an object with a settings object')
        slug = feed.get('slug')
        feed_type = feed.get('feedType')
        if is_dangerous_slug(slug):
            raise ConfigTransferError('Feed slug is invalid')
        if slug in seen:
            raise ConfigTransferError('File contains duplicate feed slugs')
        seen.add(slug)
        if feed_type not in FEED_TYPES:
            raise ConfigTransferError(f'Unsupported feed type for {slug}')
        fields = {k: v for k, v in feed.get('settings', {}).items() if k not in RETIRED_FEED_COLUMNS}
        feed = {**feed, 'settings': fields}
        if set(fields) - set(FEED_COLUMNS):
            raise ConfigTransferError(f'Feed {slug} contains unsupported settings')
        source_url = fields.get('source_url', '')
        if feed_type == 'subscribed':
            if not isinstance(source_url, str):
                raise ConfigTransferError(f'Feed {slug} needs an HTTP(S) source_url')
            source_url = _import_source_url(source_url)
            feed = {**feed, 'settings': {**fields, 'source_url': source_url}}
            try:
                parsed_url = urlsplit(source_url)
                port = parsed_url.port
            except ValueError:
                raise ConfigTransferError(f'Feed {slug} has an invalid source_url') from None
            if (parsed_url.scheme not in ('http', 'https') or not parsed_url.hostname
                    or (port is not None and not 1 <= port <= 65535)):
                raise ConfigTransferError(f'Feed {slug} needs an HTTP(S) source_url')
        for key, value in fields.items():
            _validate_feed_value(slug, key, value)
        if feed_type == 'local' and (not isinstance(fields.get('title'), str)
                                     or not fields['title'].strip()):
            raise ConfigTransferError(f'Local feed {slug} needs a title')
        if feed_type == 'local' and fields.get('source_url') != f'local://{slug}':
            raise ConfigTransferError(f'Local feed {slug} has an invalid identity')
        if feed_type == 'recents' and set(fields) - {'title', 'description', 'source_url'}:
            raise ConfigTransferError(f'Recents feed {slug} contains unsupported settings')
        if feed_type == 'recents' and fields.get('source_url') != 'recents://':
            raise ConfigTransferError(f'Recents feed {slug} has an invalid identity')
        if feed_type == 'youtube':
            if not isinstance(source_url, str) or not YOUTUBE_SOURCE_RE.fullmatch(source_url):
                raise ConfigTransferError(f'YouTube feed {slug} has an invalid identity')
            yt_kind, yt_id = fields.get('youtube_source_kind'), fields.get('youtube_source_id')
            if (yt_kind not in ('playlist', 'channel', 'video', ONEOFF_KIND) or not isinstance(yt_id, str)
                    or not YOUTUBE_ID_RE.fullmatch(yt_id) or source_url != f'youtube://{yt_kind}/{yt_id}'
                    or (yt_kind == ONEOFF_KIND) != (yt_id == ONEOFFS_SLUG)
                    or (yt_kind == ONEOFF_KIND and slug != ONEOFFS_SLUG)):
                raise ConfigTransferError(
                    f'Feed {slug} has a YouTube source that does not match its source_url')
        if feed_type != 'youtube' and not YOUTUBE_COLUMNS.isdisjoint(fields):
            raise ConfigTransferError(f'Feed {slug} contains YouTube-only settings')
        if feed_type not in ('local', 'youtube') and set(fields) & {
                'author', 'explicit', 'categories', 'p20_channel_json'}:
            raise ConfigTransferError(f'Feed {slug} contains local-only metadata')
        checked_feeds.append(feed)
    if isinstance(settings.get('ui_preferences'), dict):
        kept = _importable_ui_preferences(settings['ui_preferences'])
        unknown += sorted(f'ui_preferences.{key}' for key in set(settings['ui_preferences']) - set(kept))
        settings = {**settings, 'ui_preferences': kept}
    for key, value in settings.items():
        if key in PORTABLE_SETTINGS:
            _validate_setting_value(key, value)
    _validate_pattern_cleanup_settings(settings)
    listening, skipped_listening = _validate_listening(document.get('listening'))
    return {'settings': settings, 'feeds': checked_feeds, 'unknown': unknown + skipped_listening,
            'listening': listening}


def _validate_listening(section):
    """The well-formed profile sections of the optional listening section, keyed by username (None: a 2.x file's one section)."""
    if section is None:
        return [], []
    if not isinstance(section, dict):
        raise ConfigTransferError('listening must be an object')
    if 'profiles' not in section:
        kept, skipped = _validate_profile_listening(section, 'listening')
        return [{'username': None, **kept}], skipped
    if LISTENING_SECTION_KEYS & set(section):
        raise ConfigTransferError('listening cannot hold both profiles and a single-profile section')
    profiles = section['profiles']
    if not isinstance(profiles, dict):
        raise ConfigTransferError('listening.profiles must be an object')
    sections, skipped = [], []
    for name, entry in profiles.items():
        try:
            username = validate_username(name)
        except ProfileError:
            username = None
        if username is None or not isinstance(entry, dict) or any(s['username'] == username for s in sections):
            skipped.append(f'listening.profiles.{name}')
            continue
        kept, profile_skipped = _validate_profile_listening(entry, f'listening.profiles.{username}')
        sections.append({'username': username, **kept})
        skipped += profile_skipped
    return sections, skipped


def _validate_profile_listening(section, prefix):
    """Validate one profile's listening section; skipped labels start with prefix."""
    skipped = []
    kept = _validate_listening_list(section, 'progress', skipped, listening_sync.validate_progress_item, prefix)
    up_next = None
    raw_up_next = section.get('upNext')
    if raw_up_next is not None:
        is_legacy_unset = (
            isinstance(raw_up_next, dict)
            and type(raw_up_next.get('changedAt')) is int
            and raw_up_next.get('changedAt') == 0
            and raw_up_next.get('deviceId') == ''
            and raw_up_next.get('items') == []
        )
        if not is_legacy_unset:
            try:
                up_next = {**listening_sync.validate_up_next(raw_up_next),
                           'deviceId': listening_sync.validate_device_id(raw_up_next.get('deviceId'))}
            except ValueError:
                skipped.append(f'{prefix}.upNext')
    statistics = _validate_listening_list(
        section, 'statistics', skipped, listening_sync.validate_stat_day, prefix, include_device_id=False)
    items = _validate_listening_list(section, 'items', skipped, listening_sync.validate_shared_item, prefix)
    sessions = _validate_listening_list(
        section, 'sessions', skipped, listening_sync.validate_backup_session, prefix, include_device_id=False)
    rollups = _validate_listening_list(section, 'rollups', skipped, _validate_rollup, prefix, include_device_id=False)
    counters_closed = section.get('countersClosed', False)
    if not isinstance(counters_closed, bool):
        counters_closed = False
        skipped.append(f'{prefix}.countersClosed')
    library_id = section.get('libraryId')
    if library_id is not None:
        try:
            library_id = listening_sync.validate_device_id(library_id)
        except ValueError:
            library_id = None
            skipped.append(f'{prefix}.libraryId')
    omitted = []
    raw_omitted = section.get('omitted', [])
    if not isinstance(raw_omitted, list):
        skipped.append(f'{prefix}.omitted')
    else:
        for index, name in enumerate(raw_omitted):
            if name in ('items', 'sessions', 'statistics'):
                omitted.append(name)
            else:
                skipped.append(f'{prefix}.omitted[{index}]')
    return {'progress': kept, 'upNext': up_next, 'statistics': statistics, 'items': items, 'sessions': sessions,
            'rollups': rollups, 'countersClosed': counters_closed, 'libraryId': library_id, 'omitted': list(dict.fromkeys(omitted)), 'prefix': prefix}, skipped


def _validate_rollup(entry):
    """A rollup row of the export with its key and every figure checked."""
    if not isinstance(entry, dict):
        raise ValueError('must be an object')
    out = {'showKey': _rollup_text(entry.get('showKey'), 'showKey', allow_empty=True), 'month': entry.get('month'),
           'importId': _rollup_text(entry.get('importId', ''), 'importId', allow_empty=True)}
    title = entry.get('showTitle')
    out['showTitle'] = None if title in (None, '') else _rollup_text(title, 'showTitle')
    for name in BACKUP_ROLLUP_KEYS:
        out[name] = entry.get(name)
    check_rollup_row(out['month'], out['daysMask'], {column: out[name] for column, name in BACKUP_ROLLUP_FIELDS})
    return out


def _rollup_text(value, what, *, allow_empty=False):
    if value == '' and allow_empty:
        return ''
    return listening_sync._text(value, what, listening_sync.MAX_TITLE_CHARS)


def _omitted_warnings(sections):
    """One warning when the export left out blocks, which an import never treats as empty."""
    names = {'items': 'shared items', 'sessions': 'sessions', 'statistics': 'statistics'}
    omitted = [names[n] for n in names if any(n in s['omitted'] for s in sections)]
    if not omitted:
        return []
    what = omitted[0] if len(omitted) == 1 else f"{', '.join(omitted[:-1])} and {omitted[-1]}"
    return [f'The export left out the {what} because they were too large. The destination keeps its own.']


def _validate_listening_list(section, key, skipped, check, prefix, *, include_device_id=True):
    """Keep the well-formed entries of one list as (input_index, entry) tuples."""
    entries = section.get(key, [])
    if not isinstance(entries, list):
        raise ConfigTransferError(f'{prefix}.{key} must be an array')
    kept = []
    for index, entry in enumerate(entries):
        try:
            validated = check(entry)
            if include_device_id:
                validated = {**validated, 'deviceId': listening_sync.validate_device_id(entry.get('deviceId'))}
            kept.append((index, validated))
        except ValueError:
            skipped.append(f'{prefix}.{key}[{index}]')
    return kept


def _resolve_listening(db, conn, listening, profile_id):
    """Return the progress rows and Up next entries the destination has, and labels for what it lacks."""
    skipped = []
    prefix = listening['prefix']
    progress_indexed = listening['progress']
    resolved = listening_sync.resolve_items(
        db, conn, [entry for _, entry in progress_indexed],
        lambda i, _item, _reason: skipped.append(f"{prefix}.progress[{progress_indexed[i][0]}]"))
    now = now_ms()
    clamp = partial(listening_sync.correct_time, offset=0, now_ms=now)  # a stamp past server time would overflow changed_at + 1
    rows = [listening_sync.progress_row(item, podcast_id, device_id=item['deviceId'], changed_at=clamp(item['changedAt']),
                                        processed_version=item['processedVersion'])
            for item, podcast_id, _ in resolved]
    up_next = listening['upNext']
    entries = None if up_next is None else listening_sync.up_next_entries(
        db, conn, up_next['items'],
        lambda index, _item, _reason: skipped.append(f'{prefix}.upNext.items[{index}]'))
    stats_indexed = listening['statistics']
    days, days_rejected = listening_sync.fit_statistics(
        db, conn, [entry for _, entry in stats_indexed], profile_id=profile_id)
    items_indexed = listening['items']
    items, items_rejected = listening_sync.fit_items(
        db, conn, [{**entry, 'changedAt': clamp(entry['changedAt'])} for _, entry in items_indexed],
        profile_id=profile_id)
    rollups_indexed = listening['rollups']
    have = db.listening_rollup_keys(conn, profile_id=profile_id)
    rollups_rejected = []
    for index, (_, entry) in enumerate(rollups_indexed):
        key = (entry['showKey'], entry['month'], entry['importId'])
        if key not in have and len(have) >= MAX_ROLLUP_ROWS:
            rollups_rejected.append(index)
        else:
            have.add(key)
    sessions_indexed = listening['sessions']
    sessions, sessions_rejected = listening_sync.fit_sessions(
        db, conn, [entry for _, entry in sessions_indexed], profile_id=profile_id)
    skipped += ([f'{prefix}.statistics[{stats_indexed[i][0]}]' for i in days_rejected]
                + [f'{prefix}.items[{items_indexed[i][0]}]' for i in items_rejected]
                + [f'{prefix}.sessions[{sessions_indexed[i][0]}]' for i in sessions_rejected]
                + [f'{prefix}.rollups[{rollups_indexed[i][0]}]' for i in rollups_rejected])
    up_next_at = None if up_next is None else clamp(up_next['changedAt'])
    rollups = [entry for i, (_, entry) in enumerate(rollups_indexed) if i not in set(rollups_rejected)]
    return rows, entries, skipped, days, items, up_next_at, sessions, rollups


def _listening_targets(db, conn, sections):
    """Pair each section with its profile id (None: created on apply); sections past the profile limit are skipped."""
    targets, skipped = [], []
    limit = client_limit(db, 'profiles')
    total = conn.execute("SELECT COUNT(*) FROM profiles").fetchone()[0]
    for section in sections:
        if section['username'] is None:
            targets.append((section, db.first_profile_id(conn)))
            continue
        row = conn.execute("SELECT id FROM profiles WHERE username = ?", (section['username'],)).fetchone()
        if row is not None:
            targets.append((section, row['id']))
        elif total < limit:
            total += 1
            targets.append((section, None))
        else:
            skipped.append(f"listening.profiles.{section['username']}")
    return targets, skipped


def _listening_skips(db, conn, sections):
    """Labels of the listening entries an import would skip, for the preview."""
    targets, skipped = _listening_targets(db, conn, sections)
    for section, profile_id in targets:
        skipped += _resolve_listening(db, conn, section, -1 if profile_id is None else profile_id)[2]
    return skipped


def _apply_listening(db, conn, sections):
    for listening, profile_id in _listening_targets(db, conn, sections)[0]:
        if profile_id is None:
            profile_id = db.insert_profile(conn, listening['username'], listening['username'])
        rows, entries, _, days, items, up_next_at, sessions, rollups = _resolve_listening(db, conn, listening, profile_id)
        db.listening_apply_many(conn, rows, profile_id=profile_id)
        db.listening_apply_statistics(conn, days, profile_id=profile_id)
        db.listening_apply_items(conn, items, planned=True, profile_id=profile_id)
        for device_id in dict.fromkeys(s['deviceId'] for s in sessions):
            db.listening_add_sessions(conn, [s for s in sessions if s['deviceId'] == device_id],
                                      profile_id=profile_id, device_id=device_id)
        db.listening_merge_rollups(conn, rollups, profile_id=profile_id)
        if listening['countersClosed']:
            db.listening_close_counters(conn, profile_id=profile_id)
        if listening['libraryId'] and not listening['omitted']:
            db.listening_set_library_id(conn, listening['libraryId'], profile_id=profile_id)
        if entries is not None and (entries or not listening['upNext']['items']):
            up_next = listening['upNext']
            db.listening_replace_up_next(conn, entries, device_id=up_next['deviceId'], changed_at=up_next_at,
                                         profile_id=profile_id)


def _translate_retired_settings(settings):
    """Map settings an older export carries onto the settings that replaced them.

    dai_differential_overrides_keep becomes the Inserted ads row of segment_override_actions
    (true: remove, false: 'category') unless the file also carries segment_override_actions.
    The partial map is merged over the destination's rows on import.
    """
    legacy = settings.get('dai_differential_overrides_keep')
    if not isinstance(legacy, bool):
        return settings
    translated = {key: value for key, value in settings.items()
                  if key != 'dai_differential_overrides_keep'}
    if 'segment_override_actions' not in translated:
        translated['segment_override_actions'] = {
            'inserted_ad': inserted_ad_row_for_legacy_switch(legacy)}
    return translated


def _importable_ui_preferences(value):
    """Keep the preferences this build knows and accepts, as ui_preferences.stored() does."""
    kept = {}
    for key, item in value.items():
        try:
            kept[key] = ui_preferences.validate_value(key, item)
        except ValueError:
            continue
    return kept


def _validate_segment_override_actions_setting(value):
    issue = segment_override_actions_error(value)
    if issue:
        raise ConfigTransferError(f'segment_override_actions: {issue}')


def _validate_pattern_cleanup_settings(settings):
    for key in ('pattern_cleanup_enabled', 'pattern_cleanup_auto_apply_new'):
        if key in settings and not isinstance(settings[key], bool):
            raise ConfigTransferError(f'{key} must be a boolean')
    if 'pattern_cleanup_cron' in settings:
        cron = settings['pattern_cleanup_cron']
        if not isinstance(cron, str) or not is_valid_expression(cron.strip()):
            raise ConfigTransferError('pattern_cleanup_cron is invalid')
    if 'pattern_cleanup_batch_size' in settings:
        value = settings['pattern_cleanup_batch_size']
        if (not isinstance(value, int) or isinstance(value, bool)
                or not BATCH_SIZE_RANGE[0] <= value <= BATCH_SIZE_RANGE[1]):
            raise ConfigTransferError('pattern_cleanup_batch_size is out of range')
    if 'pattern_cleanup_unused_days' in settings:
        value = settings['pattern_cleanup_unused_days']
        if (not isinstance(value, int) or isinstance(value, bool)
                or not UNUSED_DAYS_RANGE[0] <= value <= UNUSED_DAYS_RANGE[1]):
            raise ConfigTransferError('pattern_cleanup_unused_days is out of range')
    if 'pattern_cleanup_provider' in settings:
        provider = settings['pattern_cleanup_provider']
        if provider is not None and (
                not isinstance(provider, str)
                or provider not in (*VALID_SLOTS, SAME_AS_DETECTION, '', 'a', 'b')):
            raise ConfigTransferError('pattern_cleanup_provider is invalid')
    if 'pattern_cleanup_model' in settings:
        model = settings['pattern_cleanup_model']
        if model is not None and not isinstance(model, str):
            raise ConfigTransferError('pattern_cleanup_model must be a string or null')
        if isinstance(model, str) and len(model.strip()) > 200:
            raise ConfigTransferError('pattern_cleanup_model must be 200 characters or fewer')
    if 'notification_timezone' in settings:
        timezone_value = settings['notification_timezone']
        spec = SETTINGS_REGISTRY['notification_timezone']
        if (not isinstance(timezone_value, str)
                or not spec.validator(timezone_value.strip())):
            raise ConfigTransferError('notification_timezone is invalid')


def _validate_setting_value(key, value):
    if isinstance(value, float) and not math.isfinite(value):
        raise ConfigTransferError(f'{key} must be finite')
    if isinstance(value, str) and _has_surrogate(value):
        raise ConfigTransferError(f'{key} contains invalid unicode characters')
    if isinstance(value, (dict, list)):
        _validate_json_tree(value, key)
    if value is None:
        if (key not in SECRET_SETTING_KEYS and key != 'feed_auth_key'
                and key not in NULLABLE_OPTIONAL_SETTINGS
                and key not in SYSTEMONE_TUNABLE_PROFILE_KEYS.values()):
            raise ConfigTransferError(f'{key} cannot be null')
        return
    spec = SETTINGS_REGISTRY.get(key)
    if spec and spec.stage_tunable:
        kind = next(kind for _, setting_key, kind in STAGE_TUNABLE_PAYLOAD_KEYS
                    if setting_key == key)
        if kind == 'float' and (isinstance(value, bool) or not isinstance(value, (int, float))):
            raise ConfigTransferError(f'{key} must be a number')
        if kind in ('int', 'budget', 'ollama_ctx') and (
                isinstance(value, bool) or not isinstance(value, int)):
            raise ConfigTransferError(f'{key} must be an integer')
        if kind == 'level' and not isinstance(value, str):
            raise ConfigTransferError(f'{key} must be a string')
    if key in STRUCTURED_SETTING_TYPES and not isinstance(value, STRUCTURED_SETTING_TYPES[key]):
        raise ConfigTransferError(f'{key} must be a {STRUCTURED_SETTING_TYPES[key].__name__}')
    if key == 'segment_override_actions':
        _validate_segment_override_actions_setting(value)
    if spec:
        if spec.payload_factory:
            contract = spec.payload_factory()
            if isinstance(contract, bool):
                if not isinstance(value, bool):
                    raise ConfigTransferError(f'{key} must be boolean')
            elif isinstance(contract, int):
                if isinstance(value, bool) or not isinstance(value, int):
                    raise ConfigTransferError(f'{key} must be an integer')
            elif isinstance(contract, float):
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ConfigTransferError(f'{key} must be a number')
            elif isinstance(contract, str):
                if not isinstance(value, str):
                    raise ConfigTransferError(f'{key} must be a string')
            elif isinstance(contract, (dict, list)) and not isinstance(value, type(contract)):
                raise ConfigTransferError(f'{key} must be a {type(contract).__name__}')
        elif spec.stage_tunable or key == 'podping_nodes':
            pass
        elif spec.payload_kind == 'bool' and not isinstance(value, bool):
            raise ConfigTransferError(f'{key} must be boolean')
        elif spec.payload_kind == 'int' and (isinstance(value, bool) or not isinstance(value, int)):
            raise ConfigTransferError(f'{key} must be an integer')
        elif spec.payload_kind == 'float' and (isinstance(value, bool)
                                               or not isinstance(value, (int, float))):
            raise ConfigTransferError(f'{key} must be a number')
        elif spec.payload_kind == 'str' and not isinstance(value, str):
            raise ConfigTransferError(f'{key} must be a string')
    if spec and spec.constraint is not None and spec.payload_key:
        _checked, issue = spec.constraint.payload_issue(key, value)
        if issue is not None:
            raise ConfigTransferError(issue)
    elif spec and spec.validator and not spec.validator(_setting_to_storage(value)):
        if key != 'provider_budget_display_currency':
            raise ConfigTransferError(f'{key} has an invalid value')
    if key == 'provider_budget_display_currency' and (
            not isinstance(value, str) or len(value.strip()) != 3
            or not value.strip().isascii() or not value.strip().isalpha()):
        raise ConfigTransferError('provider_budget_display_currency must be a three-letter currency code')
    if key in SECRET_SETTING_KEYS and not isinstance(value, str):
        raise ConfigTransferError(f'{key} must be a string or null')
    if key in SECRET_SETTING_KEYS and is_ciphertext(value):
        raise ConfigTransferError(f'{key} must contain a decrypted credential value')
    if key in REQUEST_HEADER_SETTINGS.values() and value:
        try:
            validate_stored_headers(value)
        except HeaderValidationError as exc:
            raise ConfigTransferError(f'{key} is invalid: {exc}') from None
    if key in ('podping_nodes', 'email_events') and not isinstance(value, list):
        raise ConfigTransferError(f'{key} must be an array')
    if key == 'model_pricing_overrides' and not isinstance(value, dict):
        raise ConfigTransferError(f'{key} must be an object')
    if key == 'model_pricing_overrides':
        for model_id, rates in value.items():
            if not isinstance(model_id, str) or not model_id.strip():
                raise ConfigTransferError('model_pricing_overrides contains an invalid model')
            if rates is None:
                continue
            if not isinstance(rates, dict):
                raise ConfigTransferError('model_pricing_overrides contains an invalid model')
            if not PRICING_OVERRIDE_REQUIRED <= set(rates) <= (
                    PRICING_OVERRIDE_REQUIRED | PRICING_OVERRIDE_OPTIONAL):
                raise ConfigTransferError('model_pricing_overrides contains invalid rate fields')
            for field, rate in rates.items():
                if field in PRICING_OVERRIDE_OPTIONAL and rate is None:
                    continue
                if (isinstance(rate, bool) or not isinstance(rate, (int, float))
                        or not math.isfinite(rate) or rate < 0):
                    raise ConfigTransferError('model_pricing_overrides rates must be finite and non-negative')
    if key == 'webhooks':
        _validate_webhooks(value)
    if key == 'feed_auth_key' and (not isinstance(value, str)
                                   or not re.fullmatch(r'[0-9a-f]{64}', value)):
        raise ConfigTransferError('feed_auth_key has an invalid format')
    if key == 'db_backup_cron':
        if not isinstance(value, str) or not is_valid_expression(value):
            raise ConfigTransferError(f'{key} is not a valid cron expression')
    if key == 'db_backup_dest' and not isinstance(value, str):
        raise ConfigTransferError('db_backup_dest must be a string')
    if key == 'email_smtp_port' and (not isinstance(value, int) or isinstance(value, bool)
                                     or not 1 <= value <= 65535):
        raise ConfigTransferError('email_smtp_port must be between 1 and 65535')
    if key == 'email_smtp_security':
        if value not in email_service.VALID_SECURITY:
            raise ConfigTransferError('email_smtp_security is invalid')
    if key == 'email_events':
        if any(not isinstance(event, str) or event not in webhook_service.VALID_EVENTS for event in value):
            raise ConfigTransferError('email_events contains an unsupported event')
    if key == 'email_recipients' and not isinstance(value, str):
        raise ConfigTransferError('email_recipients must be a string')
    if key == 'email_smtp_host' and (not isinstance(value, str)
                                     or any(char in value for char in '\r\n ')):
        raise ConfigTransferError('email_smtp_host is invalid')
    if key == 'email_smtp_from':
        if not isinstance(value, str) or (value and (
                any(char in value for char in '\r\n ') or parseaddr(value)[1] != value
                or '@' not in value.strip('@'))):
            raise ConfigTransferError('email_smtp_from is not a valid email address')
    if key == 'email_smtp_username' and (
            not isinstance(value, str) or any(char in value for char in '\r\n')):
        raise ConfigTransferError('email_smtp_username must be a string without line breaks')
    if key == 'email_recipients':
        recipients = email_service.parse_recipients(value)
        if any(_email_address_invalid(address) for address in recipients):
            raise ConfigTransferError('email_recipients contains an invalid address')
    if key in ('retention_days', 'original_retention_days', 'unfetched_retention_days'):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigTransferError(f'{key} must be an integer')
        if not 0 <= value <= 3650:
            raise ConfigTransferError(f'{key} must be between 0 and 3650')
    if key in ('rss_refresh_interval_minutes', 'adaptive_refresh_max_minutes'):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigTransferError(f'{key} must be an integer')
        if not RSS_REFRESH_MINUTES_MIN <= value <= RSS_REFRESH_MINUTES_MAX:
            raise ConfigTransferError(
                f'{key} must be between {RSS_REFRESH_MINUTES_MIN} and {RSS_REFRESH_MINUTES_MAX}')
    if key == 'fetched_retention_grace_days':
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigTransferError(f'{key} must be an integer')
        if not FETCHED_RETENTION_GRACE_DAYS_MIN <= value <= FETCHED_RETENTION_GRACE_DAYS_MAX:
            raise ConfigTransferError(
                f'{key} must be between {FETCHED_RETENTION_GRACE_DAYS_MIN} '
                f'and {FETCHED_RETENTION_GRACE_DAYS_MAX}')
    if key == 'db_backup_keep_count':
        if (isinstance(value, bool) or not isinstance(value, int)
                or not KEEP_COUNT_MIN <= value <= KEEP_COUNT_MAX):
            raise ConfigTransferError('db_backup_keep_count is out of range')
    if key == 'update_channel' and value not in ('stable', 'edge'):
        raise ConfigTransferError('update_channel must be stable or edge')
    if key == 'podcast_search_provider':
        if value not in PODCAST_SEARCH_PROVIDERS:
            raise ConfigTransferError('podcast_search_provider is invalid')
    if key == 'min_trim_threshold' and (isinstance(value, bool)
                                        or not isinstance(value, (int, float))
                                        or not 0 < value <= 120):
        raise ConfigTransferError('min_trim_threshold must be greater than 0 and at most 120')
    if key in BOOLEAN_EXTRA_SETTINGS and not isinstance(value, bool):
        raise ConfigTransferError(f'{key} must be boolean')


def _validate_json_tree(value, key):
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, float) and not math.isfinite(node):
            raise ConfigTransferError(f'{key} must contain finite numbers')
        if isinstance(node, str) and _has_surrogate(node):
            raise ConfigTransferError(f'{key} contains invalid unicode characters')
        if isinstance(node, dict):
            for child_key, child in node.items():
                if isinstance(child_key, str) and _has_surrogate(child_key):
                    raise ConfigTransferError(f'{key} contains invalid unicode characters')
                stack.append(child)
        elif isinstance(node, list):
            stack.extend(node)


def _validate_webhooks(webhooks):
    if not isinstance(webhooks, list) or len(webhooks) > 10:
        raise ConfigTransferError('webhooks must be an array with at most 10 entries')
    seen = set()
    for webhook in webhooks:
        if not isinstance(webhook, dict):
            raise ConfigTransferError('Each webhook must be an object')
        if set(webhook) - {'id', 'url', 'events', 'secret', 'enabled', 'payloadTemplate', 'contentType'}:
            raise ConfigTransferError('Webhook contains unsupported fields')
        if not isinstance(webhook.get('id'), str) or not webhook['id'] or webhook['id'] in seen:
            raise ConfigTransferError('Webhook IDs must be unique strings')
        seen.add(webhook['id'])
        url = webhook.get('url')
        try:
            parsed = urlsplit(url) if isinstance(url, str) else None
            port = parsed.port if parsed else None
        except ValueError:
            parsed, port = None, None
        if (not parsed or parsed.scheme not in ('https', 'http') or not parsed.hostname
                or parsed.username or parsed.password or (port is not None and not 1 <= port <= 65535)):
            raise ConfigTransferError('Webhook URL must be an HTTP(S) URL without credentials')
        events = webhook.get('events')
        if (not isinstance(events, list) or not events
                or any(event not in webhook_service.VALID_EVENTS for event in events)):
            raise ConfigTransferError('Webhook events are invalid')
        if not isinstance(webhook.get('enabled', True), bool):
            raise ConfigTransferError('Webhook enabled must be boolean')
        if 'secret' in webhook and webhook['secret'] is not None and not isinstance(webhook['secret'], str):
            raise ConfigTransferError('Webhook secret must be a string or null')
        template = webhook.get('payloadTemplate')
        if template is not None:
            if not isinstance(template, str):
                raise ConfigTransferError('Webhook payloadTemplate must be a string or null')
            try:
                webhook_service.render_template_preview(template)
            except Exception:
                raise ConfigTransferError('Webhook payloadTemplate is invalid') from None
def _validate_feed_value(slug, key, value):
    if value is None:
        return
    if isinstance(value, float) and not math.isfinite(value):
        raise ConfigTransferError(f'{slug}.{key} must be finite')
    if isinstance(value, str) and _has_surrogate(value):
        raise ConfigTransferError(f'{slug}.{key} contains invalid unicode characters')
    if isinstance(value, (dict, list)):
        _validate_json_tree(value, f'{slug}.{key}')
    if isinstance(value, bool) and key not in FEED_BOOL_COLUMNS:
        raise ConfigTransferError(f'{slug}.{key} has an invalid type')
    if key in FEED_JSON_COLUMNS:
        if not isinstance(value, (dict, list, str)):
            raise ConfigTransferError(f'{slug}.{key} has an invalid type')
    elif key in FEED_BOOL_COLUMNS and not isinstance(value, bool):
        raise ConfigTransferError(f'{slug}.{key} must be boolean or null')
    elif key == 'source_url' and not isinstance(value, str):
        raise ConfigTransferError(f'{slug}.source_url must be a string')
    elif key not in FEED_JSON_COLUMNS | FEED_BOOL_COLUMNS and not isinstance(value, (str, int, float)):
        raise ConfigTransferError(f'{slug}.{key} has an invalid type')


def _setting_for_key(key, value):
    # An imported true must not switch a client on: community sync is retired, a sync integration pushes only when enabled here.
    return 'false' if key in NEVER_IMPORTED_ENABLED else _setting_to_storage(value)


def _setting_to_storage(value):
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, (dict, list)):
        return _canonical_json(value)
    if value is None:
        return ''
    return str(value)


def _destination_snapshot(db, settings, feeds):
    raw_settings = db.get_all_settings()
    setting_snapshot = {
        key: raw_settings.get(key, {}).get('value') for key in settings
    }
    setting_snapshot['config_transfer_revision'] = raw_settings.get(
        'config_transfer_revision', {}).get('value')
    feed_snapshot = {slug: None for slug in feeds}
    if feeds:
        placeholders = ', '.join('?' for _ in feeds)
        rows = db.get_connection().execute(
            f"SELECT slug, feed_type, {', '.join(FEED_COLUMNS)} FROM podcasts "  # noqa: S608
            f"WHERE slug IN ({placeholders})",
            tuple(feeds),
        ).fetchall()
        feed_snapshot.update({row['slug']: _canonical_json(dict(row)) for row in rows})
    return setting_snapshot, feed_snapshot


def _resolve_scope(plan, scope, selected_feeds):
    if scope not in ('everything', 'global', 'feeds'):
        raise ConfigTransferError('scope must be everything, global, or feeds')
    feeds = plan['feeds'] if scope in ('everything', 'feeds') else []
    if scope == 'feeds':
        if selected_feeds is None:
            selected = {feed['slug'] for feed in feeds}
        else:
            if not isinstance(selected_feeds, list) or any(not isinstance(s, str) for s in selected_feeds):
                raise ConfigTransferError('selectedFeeds must be an array of feed slugs')
            selected = set(selected_feeds)
            unknown = selected - {feed['slug'] for feed in feeds}
            if unknown:
                raise ConfigTransferError('Selection contains feeds absent from the file')
        feeds = [feed for feed in feeds if feed['slug'] in selected]
    settings = ({key: value for key, value in plan['settings'].items()
                 if key in PORTABLE_SETTINGS}
                if scope in ('everything', 'global') else {})
    return settings, feeds


def _normalize_import_settings(settings, db=None):
    from api.settings import ad_detection

    normalized = dict(settings)
    snapshot = db.get_all_settings() if db is not None else {}
    for (slot, provider), key in SYSTEMONE_TUNABLE_PROFILE_KEYS.items():
        if key not in normalized:
            continue
        try:
            value = normalized[key]
            defaults = SYSTEMONE_TUNABLE_DEFAULTS[provider]
            normalized[key] = (dict(defaults) if value is None else merge_profile(
                defaults, profile_from_snapshot(snapshot, slot, provider), value))
        except SystemOneSettingsError as exc:
            raise ConfigTransferError(f'{key} is invalid: {exc}') from None
    if 'model_pricing_overrides' in normalized:
        pricing, issue = ad_detection._model_pricing_patch(normalized['model_pricing_overrides'])
        if issue:
            raise ConfigTransferError(*issue)
        normalized['model_pricing_overrides'] = {
            model: rates for model, rates in pricing.items() if rates is not None}
    if 'segment_override_actions' in normalized:
        current = (snapshot.get('segment_override_actions') or {}).get('value')
        normalized['segment_override_actions'] = resolve_segment_override_actions_map(
            normalized['segment_override_actions'],
            baseline=resolve_segment_override_actions_map(current))
    if 'ui_preferences' in normalized and isinstance(normalized['ui_preferences'], dict) and db is not None:
        normalized['ui_preferences'] = {**ui_preferences.stored(db), **normalized['ui_preferences']}
    if 'pattern_cleanup_cron' in normalized:
        normalized['pattern_cleanup_cron'] = normalized['pattern_cleanup_cron'].strip()
    if 'pattern_cleanup_provider' in normalized:
        normalized['pattern_cleanup_provider'] = {
            'a': 'primary', 'b': 'secondary',
        }.get(normalized['pattern_cleanup_provider'], normalized['pattern_cleanup_provider'])
    if 'pattern_cleanup_model' in normalized and normalized['pattern_cleanup_model'] is not None:
        normalized['pattern_cleanup_model'] = normalized['pattern_cleanup_model'].strip()
    if 'notification_timezone' in normalized:
        normalized['notification_timezone'] = normalized['notification_timezone'].strip()
    if 'provider_budget_display_currency' in normalized:
        normalized['provider_budget_display_currency'] = normalized[
            'provider_budget_display_currency'].upper()
    _normalize_gpodder_settings(normalized, db)
    _normalize_audiobookshelf_settings(normalized)
    if 'podping_nodes' in normalized:
        try:
            normalized['podping_nodes'] = normalize_podping_nodes(normalized['podping_nodes'], check_hosts=True)
        except ValueError as exc:
            raise ConfigTransferError(f'podping_nodes is invalid: {exc}') from None
    return normalized


def _decode_json_list(value):
    """A stored JSON-string list as a list; anything else unchanged."""
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except ValueError:
        return value


def _normalize_gpodder_settings(settings, db):
    """Apply the gPodder settings route's rules to imported values; invalid ones reject the file."""
    checks = (('gpodder_server_url', gpodder_sync.server_url_text),
              ('gpodder_username', gpodder_sync.username_text),
              ('gpodder_device_id', gpodder_sync.device_id_text),
              ('gpodder_target_devices', lambda value: gpodder_sync.target_devices_text(
                  _decode_json_list(value), gpodder_sync.own_device(db, settings.get('gpodder_device_id')))))
    for key, check in checks:
        if key in settings:
            try:
                settings[key] = check(settings[key])
            except ValueError as exc:
                raise ConfigTransferError(field_error(key, exc)) from None


def _normalize_audiobookshelf_settings(settings):
    """Apply the Audiobookshelf settings route's URL rule to an imported server; no DNS lookup, since sync stays off."""
    if 'abs_server_url' in settings:
        try:
            settings['abs_server_url'] = audiobookshelf_sync.server_url_text(settings['abs_server_url'], resolve=False)
        except ValueError as exc:
            raise ConfigTransferError(field_error('abs_server_url', exc)) from None


def _wake_gpodder(db, conn):
    db.clear_setting('gpodder_next_attempt_at')
    db.bump_gpodder_change(conn)


def _wake_audiobookshelf(db, conn):
    for key in ('abs_next_attempt_at', 'abs_last_error', 'abs_attempts'):
        db.clear_setting(key)


class SyncIntegration(NamedTuple):
    """One sync integration as the import sees it."""
    prefix: str
    enabled_key: str
    secret_key: str
    identity: Callable
    secret_removed_warning: str
    imported_off_warning: str
    wake: Callable


SYNC_INTEGRATIONS = (
    SyncIntegration(
        'gpodder_', 'gpodder_enabled', 'gpodder_password', gpodder_sync.saved_account, GPODDER_PASSWORD_REMOVED,
        'gPodder sync was imported turned off. Turn it on in Settings when this instance should push its feeds.',
        _wake_gpodder),
    SyncIntegration(
        'abs_', 'abs_enabled', 'abs_api_key', audiobookshelf_sync.saved_server, ABS_KEY_REMOVED,
        'Audiobookshelf sync was imported turned off. Turn it on in Settings when this instance should push its episodes.',
        _wake_audiobookshelf),
)
NEVER_IMPORTED_ENABLED = frozenset({'community_sync_enabled', *(i.enabled_key for i in SYNC_INTEGRATIONS)})


def _apply_sync_side_effects(integration, db, conn, settings, before, warnings):
    """After a sync import: drop a secret that no longer matches the account or server, then wake the sync."""
    if integration.identity(db) != before and not (settings.get(integration.secret_key) or '').strip():
        if db.get_setting(integration.secret_key):
            warnings.append(integration.secret_removed_warning)
        db.clear_secret(integration.secret_key)
        db.set_setting(integration.enabled_key, 'false', is_default=False)
    integration.wake(db, conn)


class EndpointCredential(NamedTuple):
    """Endpoint settings and the stored secrets that belong to the server they name."""
    url_keys: tuple
    secret_keys: tuple
    label: str


def _with_headers(*key_settings):
    """Key settings plus their custom header sets, which follow the key when the endpoint moves."""
    return (*key_settings, *(REQUEST_HEADER_SETTINGS[key] for key in key_settings))


ENDPOINT_CREDENTIALS = (
    EndpointCredential(('openai_base_url',), _with_headers('openai_api_key', 'ollama_api_key'), 'OpenAI-compatible and Ollama provider'),
    EndpointCredential(('secondary_provider_base_url',), _with_headers('secondary_provider_api_key'), 'secondary provider'),
    EndpointCredential(('failover_llm_base_url',), _with_headers('failover_llm_api_key'), 'failover provider'),
    EndpointCredential(('whisper_api_base_url',), _with_headers('whisper_api_key'), 'Whisper API'),
    EndpointCredential(('failover_whisper_api_base_url',), _with_headers('failover_whisper_api_key'), 'failover Whisper API'),
    EndpointCredential(('systemone_base_url',), _with_headers('systemone_api_key'), 'System One'),
    EndpointCredential(('email_smtp_host', 'email_smtp_port'), ('email_smtp_password',), 'SMTP'),
    EndpointCredential(('community_server_url',), ('community_instance_id',), 'AdSieve instance ID'),
)
ENDPOINT_KEY_REMOVED = 'The {label} server changed without a new key, so the saved key was removed. Enter it again in Settings.'
SMTP_DEFAULT_PORT = 587


# Secrets the runtime falls back to from the environment when no stored one exists.
ENV_FALLBACK_SECRETS = {key: SECRET_ENV[key] for key in (
    'openai_api_key', 'ollama_api_key', 'systemone_api_key', 'whisper_api_key')}
ENDPOINT_HELD_BY_ENV = (
    'The {label} server was not changed because its key is set by the environment. '
    'Change the key there, or import the key with the server.')


class CredentialClear(NamedTuple):
    credential: EndpointCredential
    moved: list  # endpoint keys whose effective server changes
    stale: list  # stored secrets to drop
    env_blocked: bool  # an environment key would follow the move, so the endpoint is held back


def _endpoint_identity(key, value):
    """Comparable form of an endpoint value, falling back to the environment then the default as the runtime does."""
    text = '' if value is None else str(value).strip()
    if key == 'email_smtp_port':
        try:
            return int(text or SMTP_DEFAULT_PORT)
        except ValueError:
            return text
    if key == 'email_smtp_host':
        return text.lower()
    spec = SETTINGS_REGISTRY.get(key)
    text = text or (os.environ.get(spec.env, '').strip() if spec and spec.env else '') or registry_default(key) or ''
    try:
        return server_origin(text) if text else ''
    except ValueError:
        return text.lower()


def _env_secret_set(key):
    value = os.environ.get(ENV_FALLBACK_SECRETS.get(key, ''), '').strip()
    return bool(value) and not (key == 'openai_api_key' and value == 'not-needed')


def _credential_clears(db, settings):
    """One CredentialClear per import that moves an endpoint without a new secret for it."""
    clears = []
    for credential in ENDPOINT_CREDENTIALS:
        moved = [key for key in credential.url_keys if key in settings
                 and _endpoint_identity(key, settings[key]) != _endpoint_identity(key, db.get_setting(key))]
        unsupplied = [key for key in credential.secret_keys if not str(settings.get(key) or '').strip()]
        stale = [key for key in unsupplied if db.get_setting(key)]
        env_blocked = any(_env_secret_set(key) for key in unsupplied)
        if moved and (stale or env_blocked):
            clears.append(CredentialClear(credential, moved, [] if env_blocked else stale, env_blocked))
    return clears


def _stored_source(row):
    """The destination row's source URL in the form an imported one takes."""
    return _import_source_url(row['source_url']) if row['feed_type'] == 'subscribed' else row['source_url']


def _source_owners(conn):
    """Stored source URLs, normalized as on import, mapped to the slugs holding them."""
    owners = {}
    for row in conn.execute('SELECT slug, feed_type, source_url FROM podcasts WHERE source_url IS NOT NULL'):
        owners.setdefault(_stored_source(row), []).append(row['slug'])
    return owners


def _source_owner(owners, source, slug):
    """Another feed whose stored source URL equals source."""
    return next((other for other in owners.get(source, ()) if other != slug), None)


def _validate_import_feed_urls(feeds):
    for feed in feeds:
        if feed['feedType'] != 'subscribed':
            continue
        source_url = feed['settings'].get('source_url', '')
        try:
            reject_url_whitespace(source_url)
            validate_feed_source_url(source_url)
        except SSRFError as exc:
            raise ConfigTransferError(ssrf_reject_text(
                exc, f"source URL of feed {feed['slug']}",
                f"Feed {feed['slug']} source URL failed security validation: {exc}")) from None


def build_preview(db, document, scope, selected_feeds=None, *, _include_listening_skips=True):
    _validate_request_envelope(document, scope, selected_feeds)
    plan = _validate_document(document)
    settings, feeds = _resolve_scope(plan, scope, selected_feeds)
    settings = _normalize_import_settings(settings, db)
    _validate_retention_pair(db, settings)
    if any(key.startswith('provider_budget_') for key in settings):
        enabled = settings.get('provider_budget_enabled', db.get_setting('provider_budget_enabled'))
        action = settings.get('provider_budget_unknown_cost', db.get_setting('provider_budget_unknown_cost'))
        reserve = settings.get('provider_budget_unknown_reserve_microusd',
                               db.get_setting('provider_budget_unknown_reserve_microusd') or '0')
        if str(enabled).lower() == 'true' and action == 'reserve' and int(reserve) == 0:
            raise ConfigTransferError('provider_budget_unknown_reserve_microusd must be positive for reserve')
    issue = _settings_validation_error(db, _setting_payload(settings), feeds)
    if issue:
        raise issue
    if 'db_backup_dest' in settings:
        try:
            validate_backup_dest(settings['db_backup_dest'], db.data_dir)
        except ValueError as exc:
            raise ConfigTransferError(f'db_backup_dest is invalid: {exc}') from None
    if settings.get('email_enabled') is True:
        current_email = email_service.load_email_config(db)
        host = settings.get('email_smtp_host', current_email.host)
        from_addr = settings.get('email_smtp_from', current_email.from_addr)
        recipients_raw = settings.get('email_recipients', ', '.join(current_email.recipients))
        recipients = email_service.parse_recipients(recipients_raw)
        if not (host and from_addr and recipients):
            raise ConfigTransferError('Enabled email notifications require an SMTP host, from address, and recipient')
    setting_snapshot, feed_snapshot = _destination_snapshot(
        db, settings, [feed['slug'] for feed in feeds])
    changes = []
    warnings = []
    credential_clears = _credential_clears(db, settings)
    clearing_keys = {key for c in credential_clears if not c.env_blocked for key in c.moved}
    blocked_keys = {key for c in credential_clears if c.env_blocked for key in c.moved}
    for key, value in settings.items():
        current = _current_setting_value(db, key, setting_snapshot)
        clears_row = (value is None or value == '' and key in (
            SECRET_SETTING_KEYS | {'pattern_cleanup_provider', 'secondary_provider',
                                   'failover_llm_provider'}))
        desired = None if clears_row else _setting_for_key(key, value)
        if current != desired:
            changes.append({'kind': 'setting', 'key': key, 'secret': key in SECRET_SETTING_KEYS,
                            'clearsCredential': key in clearing_keys,
                            'blockedByEnvCredential': key in blocked_keys})
    added, updated = [], []
    confirmed_ceiling = settings.get(
        'max_ad_duration_confirmed_seconds', resolve_max_ad_duration_confirmed(db))
    source_owners = _source_owners(db.get_connection())
    for feed in feeds:
        slug = feed['slug']
        current = db.get_connection().execute(
            f"SELECT slug, feed_type, {', '.join(FEED_COLUMNS)} "  # noqa: S608
            "FROM podcasts WHERE slug = ?",
            (slug,),
        ).fetchone()
        if current is None:
            if feed['feedType'] == 'recents':
                raise ConfigTransferError('A recents feed must already exist on the destination')
            if slug == ONEOFFS_SLUG and feed['settings'].get('youtube_source_kind') != ONEOFF_KIND:
                raise ConfigTransferError(f'Feed address {slug} is reserved for the one-offs feed')
            if not is_valid_slug(slug):
                raise ConfigTransferError(f'Feed {slug} cannot be created with this slug')
            added.append(slug)
        else:
            if current['feed_type'] != feed['feedType']:
                raise ConfigTransferError(f'Feed identity conflict for {slug}')
            source = feed.get('settings', {}).get('source_url', '')
            if _stored_source(current) != source:
                raise ConfigTransferError(f'Feed source conflict for {slug}')
            updated.append(slug)
        source = feed.get('settings', {}).get('source_url', '')
        if feed['feedType'] in ('subscribed', 'youtube'):
            source = _stored_source({'feed_type': feed['feedType'], 'source_url': source})
            if _source_owner(source_owners, source, slug):
                raise ConfigTransferError('Source URL already belongs to another feed')
            if current is None:
                source_owners.setdefault(source, []).append(slug)
        if feed.get('settings', {}).get('detection_mode') == 'cue_only':
            cue_templates = []
            podcast = None
            if current is not None:
                podcast = db.get_podcast_row(slug)
                cue_templates = db.list_cue_templates_for_feed_ui(podcast['id']) if podcast else []
            if cue_only_missing_roles_for_feed(db, podcast['id'] if podcast else None, cue_templates):
                warnings.append(f'{slug} uses cue-only processing and needs enabled start and end cue templates on the destination.')
        _validated_feed_updates(
            db, dict(current) if current is not None else None,
            feed['settings'], feed['feedType'], confirmed_ceiling=confirmed_ceiling)
    skipped = plan['unknown']
    if scope == 'everything':
        if _include_listening_skips:
            skipped = skipped + _listening_skips(db, db.get_connection(), plan['listening'])
        warnings.extend(_omitted_warnings(plan['listening']))
    token_input = {
        'document': document,
        'scope': scope,
        'selected': sorted(feed['slug'] for feed in feeds),
        'destination': [setting_snapshot, feed_snapshot],
    }
    digest = hashlib.sha256(_input_json_bytes(token_input)).hexdigest()
    return {
        'previewToken': digest,
        'scope': scope,
        'settings': [key for key in settings],
        'changedSettings': changes,
        'addedFeeds': added,
        'updatedFeeds': updated,
        'skippedUnknownSettings': skipped,
        'preservesTargetOnlyFeeds': True,
        'warning': 'The JSON file contains configured credentials and private feed URLs. It excludes administrator sign-in credentials and media assets.',
        'warnings': warnings,
        'selectedFeedSlugs': [feed['slug'] for feed in feeds],
    }


def _validated_feed_updates(db, podcast, payload, feed_type, *, confirmed_ceiling=None):
    from api import feeds as feed_api

    float_columns = {
        column: (api_field, lo, hi)
        for api_field, column, lo, hi in feed_api._CUE_FLOAT_OVERRIDE_FIELDS
    }
    updates = {}
    for key, value in payload.items():
        if key == 'p20_channel_json' and value is not None:
            if isinstance(value, (dict, list)):
                if not isinstance(value, dict):
                    raise ConfigTransferError('p20_channel_json must be an object or null')
                p20_value = dict(value)
            else:
                try:
                    parsed = json.loads(value)
                except (TypeError, ValueError):
                    raise ConfigTransferError('p20_channel_json must contain valid JSON') from None
                if not isinstance(parsed, dict):
                    raise ConfigTransferError('p20_channel_json must contain an object')
                p20_value = parsed
            guid = p20_value.pop('guid', None)
            p20_value, error = feed_api._validate_p20(p20_value)
            if error:
                raise ConfigTransferError(f'{key} is invalid: {error}')
            if guid is not None:
                if not isinstance(guid, str) or not feed_api._P20_FEED_GUID_RE.fullmatch(guid):
                    raise ConfigTransferError('p20 channel guid is invalid')
                p20_value['guid'] = guid
            value = _canonical_json(p20_value)
        elif key == 'categories' and value is not None:
            value, error = feed_api._validate_local_categories(value)
            if error:
                raise ConfigTransferError(error)
        elif key in YT_INT_COLUMNS:
            error = validate_yt_int(key, value, YT_INT_COLUMNS[key])
            if error:
                raise ConfigTransferError(error)
        elif key in YOUTUBE_BOOL_COLUMNS:
            value, error = feed_api._normalize_cue_bool_override(value, key)
            if error:
                raise ConfigTransferError(error)
        elif key in ('cue_create_from_pairs_override', 'cue_cut_matches_override',
                     'differential_fetch_enabled',
                     'keep_original_audio_override', 'audio_replacement_sound_override',
                     'audio_mp3_stream_copy_override', 'audio_normalize_override',
                     'vad_gap_cut_speechless_override', 'stream_jit_override',
                     'stream_followup_override', 'media_address_override'):
            value, error = feed_api._normalize_cue_bool_override(value, key)
            if error:
                raise ConfigTransferError(error)
        elif key in FEED_JSON_COLUMNS and key not in (
                'title_skip_patterns', 'title_include_patterns', 'description_skip_patterns',
                'segment_category_actions', 'segment_override_actions') and value is not None:
            value = _canonical_json(value) if not isinstance(value, str) else value
        elif key == 'abs_sync_excluded':
            value = int(bool(value))  # the column is NOT NULL
        elif key in FEED_BOOL_COLUMNS and value is not None:
            value = int(value)
        if key == 'max_episodes':
            value, error = feed_api._normalize_max_episodes(value, feed_type in ('local', 'recents'))
            if error:
                raise ConfigTransferError(error)
        elif key == 'retention_days_override':
            value, error = feed_api._validate_retention_override(value)
            if error:
                raise ConfigTransferError(error)
        elif key in ('queue_priority', 'own_episode_guids') and value is not None:
            if key == 'queue_priority' and (isinstance(value, bool) or value not in (-10, 0, 10)):
                raise ConfigTransferError('queue_priority must be -10, 0, 10, or null')
        elif key in ('language_override', 'download_user_agent_override', 'feed_user_agent_override',
                     'title_override', 'description_override', 'detection_notes', 'chapter_notes'):
            normalizer = {
                'language_override': feed_api._normalize_language_override,
                'download_user_agent_override': feed_api._normalize_download_user_agent_override,
                'feed_user_agent_override': feed_api._normalize_feed_user_agent_override,
                'title_override': feed_api._normalize_title_override,
                'description_override': feed_api._normalize_description_override,
                'detection_notes': feed_api._normalize_detection_notes,
                'chapter_notes': feed_api._normalize_chapter_notes,
            }[key]
            value, error = normalizer(value)
            if error:
                raise ConfigTransferError(error)
        elif key == 'detection_mode':
            value, error = feed_api._normalize_detection_mode(value)
            if error:
                raise ConfigTransferError(error)
        elif key == 'queue_order':
            value, error = feed_api._normalize_override(
                value, SETTING_CONSTRAINTS['queue_order'].options, 'queue_order')
            if error:
                raise ConfigTransferError(error)
        elif key == 'chapters_mode':
            value, error = feed_api._normalize_chapters_mode(value)
            if error:
                raise ConfigTransferError(error)
        elif key in ('chapters_in_notes', 'review_links_in_notes', 'processing_summary_in_notes',
                     'use_publisher_assets'):
            value, error = feed_api._normalize_override(
                value, feed_api.CHAPTERS_IN_NOTES_VALUES,
                {'chapters_in_notes': 'chaptersInNotes',
                 'review_links_in_notes': 'reviewLinksInNotes',
                 'processing_summary_in_notes': 'processingSummaryInNotes',
                 'use_publisher_assets': 'usePublisherAssets'}[key])
            if error:
                raise ConfigTransferError(error)
        elif key == 'title_skip_patterns':
            value, error = feed_api._normalize_title_skip_patterns(value)
            if error:
                raise ConfigTransferError(error)
        elif key == 'title_include_patterns':
            value, error = feed_api._normalize_title_include_patterns(value)
            if error:
                raise ConfigTransferError(error)
        elif key == 'description_skip_patterns':
            value, error = feed_api._normalize_description_skip_patterns(value)
            if error:
                raise ConfigTransferError(error)
        elif key == 'description_trim_pattern':
            value, error = feed_api._normalize_description_trim_pattern(value)
            if error:
                raise ConfigTransferError(error)
        elif key == 'description_trim_mode':
            value, error = feed_api._normalize_description_trim_mode(
                'to_end' if value is None else value)
            if error:
                raise ConfigTransferError(error)
        elif key in ('min_duration_seconds', 'max_duration_seconds'):
            field = 'minDurationSeconds' if key == 'min_duration_seconds' else 'maxDurationSeconds'
            value, error = feed_api._normalize_duration_limit(value, field)
            if error:
                raise ConfigTransferError(error)
        elif key == 'title_skip_action':
            value, error = feed_api._normalize_title_skip_action(value)
            if error:
                raise ConfigTransferError(error)
        elif key == 'segment_category_actions':
            value, error = feed_api._normalize_segment_category_actions(value)
            if error:
                raise ConfigTransferError(error)
        elif key == 'segment_override_actions':
            value, error = feed_api._normalize_segment_override_actions(value)
            if error:
                raise ConfigTransferError(error)
        elif key == 'low_ad_yield_action':
            value, error = feed_api._normalize_low_ad_yield_action(value)
            if error:
                raise ConfigTransferError(error)
        elif key == 'episode_logs':
            value, error = feed_api._normalize_episode_logs(value)
            if error:
                raise ConfigTransferError(error)
        elif key == 'cue_only_safety':
            value, error = feed_api._normalize_cue_only_safety(value)
            if error:
                raise ConfigTransferError(error)
        elif key == 'differential_fetch_mode':
            if value not in (None, 'auto', 'on', 'off'):
                raise ConfigTransferError('differential_fetch_mode is invalid')
        elif key == 'auto_process_max_age_hours_override':
            if value is not None and not valid_auto_process_max_age(value):
                raise ConfigTransferError(
                    f'auto_process_max_age_hours_override {AUTO_PROCESS_MAX_AGE_ERROR}')
        elif key == 'dai_platform_override':
            try:
                value = validate_platform_override(db, value)
            except UnknownPlatform:
                raise ConfigTransferError('dai_platform_override must be a known ad platform id or null') from None
        elif key in ('title', 'description', 'author', 'network_id', 'dai_platform',
                     'network_id_override', 'website_url', 'auto_process_override'):
            if value is not None and not isinstance(value, str):
                raise ConfigTransferError(f'{key} must be a string or null')
            if (key == 'network_id_override' and value is not None and len(value.strip()) > MAX_NETWORK_ID_CHARS
                    and normalize_network_id(value) != normalize_network_id((podcast or {}).get(key))):
                raise ConfigTransferError(f'network_id_override must be at most {MAX_NETWORK_ID_CHARS} characters')
            if key == 'website_url' and value is not None:
                value = value.strip() or None
                if value is not None and not is_http_url(value):
                    raise ConfigTransferError('website_url must be an http or https URL or null')
            if key == 'auto_process_override' and value not in (None, 'true', 'false', '1', '0'):
                raise ConfigTransferError('auto_process_override is invalid')
        if key in float_columns:
            api_field, lo, hi = float_columns[key]
            value, error = feed_api._normalize_cue_float_override(value, api_field, lo, hi)
            if error:
                raise ConfigTransferError(error)
            if (key == 'ad_detection_exclude_start_override'
                    and value is not None and 0 < value < 1):
                raise ConfigTransferError(
                    'ad_detection_exclude_start_override must be 0 or between 1 and 600')
            if key == 'max_ad_duration_reject_override' and value is not None:
                ceiling = (confirmed_ceiling if confirmed_ceiling is not None
                           else resolve_max_ad_duration_confirmed(db))
                if value > ceiling:
                    raise ConfigTransferError(
                        'max_ad_duration_reject_override exceeds the global limit')
        if key in FEED_BOOL_COLUMNS and value is not None and not isinstance(value, int):
            raise ConfigTransferError(f'{key} must be boolean or null')
        if key in ('source_url', 'title') and value is not None and not str(value).strip():
            raise ConfigTransferError(f'{key} cannot be empty')
        updates[key] = value
    range_error = feed_api._validate_duration_range({**(podcast or {}), **updates})
    if range_error:
        raise ConfigTransferError(range_error)
    if updates.get('direct_enabled') and feed_type != 'subscribed':
        raise ConfigTransferError('direct_enabled is only for subscribed feeds')
    if updates.get('skip_transcription'):
        effective = {**(podcast or {}), **updates}
        skip_error = skip_transcription_error(
            resolve_feed_processing_mode(effective), effective.get('description_trim_pattern'))
        if skip_error:
            raise ConfigTransferError(f'skip_transcription {skip_error}')
    if podcast and 'source_url' in updates and updates['source_url'] != _stored_source(podcast):
        raise ConfigTransferError('Import cannot repoint an existing feed')
    return updates


def _setting_payload(settings):
    payload = {}
    for key, value in settings.items():
        spec = SETTINGS_REGISTRY.get(key)
        if (key not in RAW_TRANSFER_SETTINGS and spec and spec.payload_key
                and not (value is None and key in ('verification_model', 'chapters_model'))):
            payload[spec.payload_key] = value
    secret_payload_keys = {
        'typesafe_api_key': 'typesafeApiKey',
        'systemone_api_key': 'systemoneApiKey',
        'openrouter_api_key': 'openrouterApiKey',
        'secondary_provider_api_key': 'secondaryProviderApiKey',
        'whisper_api_key': 'whisperApiKey',
        'failover_llm_api_key': 'failoverLlmApiKey',
        'failover_whisper_api_key': 'failoverWhisperApiKey',
        'podcast_index_api_key': 'podcastIndexApiKey',
    }
    for setting_key, payload_key in secret_payload_keys.items():
        if setting_key in settings:
            payload[payload_key] = settings[setting_key]
    for payload_key, setting_key in (
            ('detectionProvider', 'detection_provider'),
            ('verificationProvider', 'verification_provider'),
            ('chaptersProvider', 'chapters_provider')):
        if setting_key in settings:
            payload[payload_key] = settings[setting_key] or ''
    if settings.get('model_pricing_overrides') is not None:
        payload['modelPricingOverrides'] = settings['model_pricing_overrides']
    for payload_key, setting_key, _kind in STAGE_TUNABLE_PAYLOAD_KEYS:
        if setting_key in settings:
            payload[payload_key] = settings[setting_key]
    profiles = {}
    for (slot, provider), key in SYSTEMONE_TUNABLE_PROFILE_KEYS.items():
        if key in settings:
            profiles.setdefault(slot, {})[provider] = settings[key]
    if profiles:
        payload['systemOneTunables'] = profiles
    return payload


def _settings_validation_error(db, payload, feeds=None):
    from api.settings import ad_detection
    feed_modes = {
        feed['slug']: feed.get('settings', {}).get('chapters_mode')
        for feed in (feeds or ()) if 'chapters_mode' in feed.get('settings', {})
    }
    if not payload and not feed_modes:
        return None
    issue = ad_detection.validate_settings_payload(
        db, payload, allow_inactive_tunables=True,
        prospective_feed_modes=feed_modes)
    if issue is not None:
        return ConfigTransferError(*issue)
    return None


def _validate_retention_pair(db, settings):
    if not {'retention_days', 'original_retention_days'} & settings.keys():
        return
    try:
        stored_retention = int(db.get_setting('retention_days') or '30')
        stored_original = db.get_setting('original_retention_days')
        retention = settings.get('retention_days', stored_retention)
        original = settings.get(
            'original_retention_days',
            int(stored_original) if stored_original else retention)
    except (TypeError, ValueError):
        raise ConfigTransferError('Destination retention settings are invalid', 409) from None
    if retention > 0 and original > retention:
        raise ConfigTransferError(
            'original_retention_days must not exceed retention_days when retention is enabled')


def _phase_applied_setting_keys(settings):
    managed = {
        key for key, value in settings.items()
        if (spec := SETTINGS_REGISTRY.get(key))
        and spec.payload_key and key not in RAW_TRANSFER_SETTINGS
        and not (value is None and key in ('verification_model', 'chapters_model'))
    }
    managed.update({
        key for key in (
            'openrouter_api_key', 'secondary_provider_api_key', 'whisper_api_key',
            'failover_llm_api_key', 'failover_whisper_api_key', 'podcast_index_api_key',
        ) if key in settings
    })
    managed.update({
        key for key in ('detection_provider', 'verification_provider', 'chapters_provider')
        if settings.get(key) is not None
    })
    managed.update({
        key for key in settings
        if SETTINGS_REGISTRY.get(key) and SETTINGS_REGISTRY[key].stage_tunable
    })
    managed.update(key for key in settings if key in SYSTEMONE_TUNABLE_PROFILE_KEYS.values())
    managed.update(key for key in settings if key in (
        'systemone_base_url', 'typesafe_api_key', 'systemone_api_key'))
    return managed


def apply_config(db, document, scope, selected_feeds, preview_token):
    from api.settings import ad_detection, common, provider_phases

    plan = _validate_document(document)
    settings, feeds = _resolve_scope(plan, scope, selected_feeds)
    _validate_request_envelope(document, scope, selected_feeds)
    reset_profiles = {key for key in SYSTEMONE_TUNABLE_PROFILE_KEYS.values()
                      if key in settings and settings[key] is None}
    settings = _normalize_import_settings(settings, db)
    held = [c for c in _credential_clears(db, settings) if c.env_blocked]
    held_keys = {key for c in held for key in c.moved}
    settings = {key: value for key, value in settings.items() if key not in held_keys}
    _validate_import_feed_urls(feeds)
    payload = _setting_payload({key: None if key in reset_profiles else value
                                for key, value in settings.items()})
    issue = _settings_validation_error(db, payload, feeds)
    if issue:
        raise issue
    endpoint_issue = provider_phases.validate_provider_endpoint_security(payload)
    if endpoint_issue:
        raise ConfigTransferError(*endpoint_issue)
    if any(key in SECRET_SETTING_KEYS and value for key, value in settings.items()) and not is_available():
        raise ConfigTransferError('Destination secret encryption is unavailable', 409)
    fx_rate = None
    if 'provider_budget_display_currency' in settings:
        try:
            fx_rate = get_usd_rate(settings['provider_budget_display_currency'])
        except FxRateError as exc:
            raise ConfigTransferError(str(exc), 503) from exc
    changed_stages = []
    previous_calibration = None
    changed_feeds = []
    added_feeds = []
    priority_changes = []
    refresh_slugs = set()
    mode_before = {}
    sync_warnings = [ENDPOINT_HELD_BY_ENV.format(label=c.credential.label) for c in held]
    rss_fields = {
        'max_episodes', 'only_expose_processed_episodes', 'title_prefix_author', 'title_override',
        'description_override',
        'require_manual_approval',
        'source_url', 'own_episode_guids', 'title_skip_patterns', 'title_include_patterns',
        'description_skip_patterns',
        'title_skip_action', 'min_duration_seconds', 'max_duration_seconds',
        'title', 'author', 'explicit', 'categories',
        'p20_channel_json', 'description', 'chapters_in_notes',
        'review_links_in_notes', 'processing_summary_in_notes',
    }
    with common.post_commit_scope() as _deferred:
        try:
            with db.settings_transaction() as conn:
                current = build_preview(db, document, scope, selected_feeds, _include_listening_skips=False)
                if current['previewToken'] != preview_token:
                    raise ConfigTransferError('Destination changed since preview; preview again', 409)
                credential_clears = _credential_clears(db, settings)
                previous_identities = ad_detection._model_identity_snapshot(db)
                model_settings = {
                    'detection': 'claude_model', 'review': 'review_model',
                    'verification': 'verification_model', 'chapters': 'chapters_model',
                }
                old_models = {stage: db.get_setting(key) for stage, key in model_settings.items()
                              if key in settings}
                if old_models and previous_calibration is None:
                    previous_calibration = ad_detection.calibration_revision()
                if payload:
                    changed_stages, previous_calibration = ad_detection.apply_settings_payload_in_transaction(
                        db, payload, allow_inactive_tunables=True)
                phase_applied_setting_keys = _phase_applied_setting_keys(settings)
                primary_credentials = {
                    'anthropic_api_key': 'anthropic',
                    'openai_api_key': 'openai-compatible',
                    'ollama_api_key': 'ollama',
                    'typesafe_api_key': 'typesafe',
                    'systemone_api_key': 'systemone-compatible',
                }
                sync_before = {i.prefix: i.identity(db) for i in SYNC_INTEGRATIONS
                               if any(key.startswith(i.prefix) for key in settings)}
                for key, value in settings.items():
                    if key in phase_applied_setting_keys:
                        continue
                    if (key == 'pattern_cleanup_enabled' and value is True
                            and not db.get_setting_bool(key, default=False)):
                        db.set_setting('pattern_cleanup_schedule_anchor', utc_now_iso(), is_default=False)
                    if key in SECRET_SETTING_KEYS:
                        old_secret = db.get_setting(key)
                        if old_secret and is_ciphertext(old_secret):
                            old_secret = decrypt(db, old_secret)
                        try:
                            set_or_clear_secret(db, key, value)
                        except SecretWriteRejected:
                            raise ConfigTransferError('Destination secret encryption is unavailable', 409) from None
                        if key in primary_credentials and (old_secret or '') != (value or ''):
                            common.after_commit(
                                partial(clear_holds_for_provider_change, db, 'Provider credentials restored',
                                        [primary_credentials[key]]), bucket='holds')
                    elif key == 'community_server_url':
                        community_consent.save_server_url(db, None if value == registry_default(key) else value)
                    elif key == 'pattern_cleanup_provider' and value == '':
                        db.clear_setting(key)
                    elif value is None:
                        db.clear_setting(key)
                    else:
                        db.set_setting(key, _setting_for_key(key, value), is_default=False)
                        if key == 'community_snapshots_keep':
                            db.prune_community_snapshots()
                for integration in SYNC_INTEGRATIONS:
                    if integration.prefix in sync_before:
                        _apply_sync_side_effects(
                            integration, db, conn, settings, sync_before[integration.prefix], sync_warnings)
                for clear in credential_clears:
                    for key in clear.stale:
                        db.clear_secret(key)
                    sync_warnings.append(ENDPOINT_KEY_REMOVED.format(label=clear.credential.label))
                if credential_clears:
                    common.after_commit(provider_phases.invalidate_provider_cache)
                if fx_rate is not None:
                    for key, value in {
                        'provider_budget_display_currency': fx_rate.currency,
                        'provider_budget_fx_rate': str(fx_rate.local_per_usd),
                        'provider_budget_fx_source_date': fx_rate.source_date,
                        'provider_budget_fx_fetched_at': utc_now_iso(),
                    }.items():
                        if value is None:
                            db.clear_setting(key)
                        else:
                            db.set_setting(key, value, is_default=False)
                if any(key in settings for key in (
                        'anthropic_api_key', 'openai_api_key', 'ollama_api_key',
                        'typesafe_api_key', 'systemone_api_key', 'systemone_base_url',
                        *REQUEST_HEADER_SETTINGS.values())):
                    common.after_commit(provider_phases.invalidate_provider_cache)
                null_keys = {key for key, value in settings.items() if value is None}
                if null_keys & {'llm_provider', 'openai_base_url', 'claude_model',
                                'verification_model', 'review_model', 'chapters_model',
                                'detection_provider', 'verification_provider', 'chapters_provider',
                                'anthropic_api_key', 'openai_api_key', 'openrouter_api_key',
                                'ollama_api_key', 'secondary_provider_api_key', 'failover_llm_api_key',
                                'typesafe_api_key', 'systemone_api_key', 'systemone_base_url'}:
                    common.after_commit(provider_phases.invalidate_provider_cache)
                if null_keys & {'whisper_model', 'whisper_backend', 'whisper_api_base_url',
                                'whisper_api_key', 'whisper_api_model', 'failover_whisper_api_key'}:
                    common.after_commit(provider_phases._mark_whisper_for_reload)
                    common.after_commit(provider_phases._refresh_whisper_pool)
                if null_keys & {'download_user_agent', 'feed_user_agent'}:
                    common.after_commit(ad_detection.invalidate_user_agent_cache)
                if 'feed_auth_key' in settings:
                    common.after_commit(db.clear_all_podcast_etags)
                source_owners = _source_owners(conn)
                for feed in feeds:
                    slug = feed['slug']
                    current_row = conn.execute(
                        f"SELECT slug, id, feed_type, {', '.join(FEED_COLUMNS)} "  # noqa: S608
                        "FROM podcasts WHERE slug = ?",
                        (slug,),
                    ).fetchone()
                    if current_row and (current_row['feed_type'] != feed['feedType']
                                        or _stored_source(current_row) != feed.get('settings', {}).get('source_url', '')):
                        raise ConfigTransferError(f'Feed identity conflict for {slug}')
                    source_url = feed.get('settings', {}).get('source_url', '')
                    if feed['feedType'] in ('subscribed', 'youtube') and _source_owner(source_owners, source_url, slug):
                        raise ConfigTransferError('Source URL already belongs to another feed')
                    updates = _validated_feed_updates(
                        db, dict(current_row) if current_row else None,
                        feed['settings'], feed['feedType'])
                    if current_row and feed['feedType'] == 'subscribed':
                        updates.pop('title', None)
                    if current_row is None:
                        if feed['feedType'] == 'recents':
                            raise ConfigTransferError('A recents feed must already exist on the destination')
                        title = updates.pop('title', None)
                        source_url = updates.pop('source_url', f'local://{slug}')
                        db.create_podcast(slug, source_url, title, feed['feedType'], conn=conn)
                        source_owners.setdefault(
                            _stored_source({'feed_type': feed['feedType'], 'source_url': source_url}), []).append(slug)
                        if feed['feedType'] in ('local', 'youtube') and 'p20_channel_json' not in updates:
                            from api.feeds import _apply_p20_merge, _public_feed_url
                            feed_url = _public_feed_url(slug, db.get_setting('feed_auth_key'))
                            channel = _apply_p20_merge(
                                {'medium': 'podcast', 'locked': 'yes'}, {})
                            channel['guid'] = compute_feed_guid(feed_url)
                            updates['p20_channel_json'] = _canonical_json(channel)
                        db.update_podcast(slug, conn=conn, **updates)
                        added_feeds.append(slug)
                        refresh_slugs.add(slug)
                    else:
                        updates.pop('source_url', None)
                        # An import never lifts the strict tier of a feed a device added.
                        if current_row['device_added']:
                            updates.pop('device_added', None)
                        db.update_podcast(slug, conn=conn, **updates)
                        changed_feeds.append(slug)
                        mode_before[slug] = dict(current_row)
                        if rss_fields & updates.keys():
                            refresh_slugs.add(slug)
                        if ('queue_priority' in updates
                                and updates['queue_priority'] != current_row['queue_priority']):
                            priority_changes.append((current_row['id'], updates['queue_priority'] or 0))
                    fresh = conn.execute('SELECT id, network_id, network_id_override, queue_priority FROM podcasts WHERE slug = ?', (slug,)).fetchone()
                    if 'network_id' in updates or 'network_id_override' in updates:
                        effective_network = fresh['network_id_override'] or fresh['network_id']
                        db.retag_network_cue_templates(fresh['id'], effective_network, conn=conn)
                if scope == 'everything':
                    _apply_listening(db, conn, plan['listening'])
                for stage, key in model_settings.items():
                    if stage in old_models and db.get_setting(key) != old_models[stage]:
                        changed_stages.append(stage)
                supplied_models = dict(payload)
                for key, value in settings.items():
                    spec = SETTINGS_REGISTRY.get(key)
                    if spec and spec.payload_key:
                        supplied_models[spec.payload_key] = value
                if 'pattern_cleanup_model' in settings:
                    supplied_models['patternCleanupModel'] = settings['pattern_cleanup_model']
                changed_stages.extend(ad_detection._clear_models_for_identity_changes(
                    db, previous_identities, supplied_models))
                changed_stages = sorted(set(changed_stages))
                try:
                    transfer_revision = int(db.get_setting('config_transfer_revision') or 0)
                except (TypeError, ValueError):
                    transfer_revision = 0
                db.set_setting('config_transfer_revision', str(transfer_revision + 1), is_default=False)
        except common._PhaseRejected as rejected:
            response = rejected.response
            body = response.get_json(silent=True) if hasattr(response, 'get_json') else {}
            status = getattr(response, 'status_code', 400)
            raise ConfigTransferError(
                (body or {}).get('error', 'Settings failed validation'), status) from rejected
    common.run_post_commit(_deferred)
    streaming_jit.release_unrunnable_streams(db)
    if previous_calibration is not None:
        ad_detection.finish_settings_payload_after_commit(db, changed_stages, previous_calibration)
    warnings = _after_feed_commit(
        db, changed_feeds + added_feeds, priority_changes, refresh_slugs, mode_before)
    warnings.extend(sync_warnings)
    _fire_feeds_imported(db, added_feeds)
    if scope == 'everything':
        warnings.extend(_omitted_warnings(plan['listening']))
    warnings.extend(i.imported_off_warning for i in SYNC_INTEGRATIONS if settings.get(i.enabled_key) in (True, 'true'))
    return {'message': 'Configuration imported', 'addedFeeds': added_feeds,
            'updatedFeeds': changed_feeds, 'warnings': warnings}


def _fire_feeds_imported(db, slugs):
    """One Feeds Imported event for the feeds a config import created, after it commits."""
    created = []
    for slug in slugs:
        row = db.get_podcast_row(slug) if slug != ONEOFFS_SLUG else None
        if row:
            created.append(webhook_service.imported_feed_entry(
                slug, podcast_title(row), row.get('feed_type') or 'subscribed', row.get('source_url')))
    webhook_service.fire_feeds_imported_event('config', created)


def _after_feed_commit(db, slugs, priority_changes, refresh_slugs, mode_before):
    if not slugs:
        return []
    from main_app.feeds import invalidate_feed_cache, on_feed_mode_changed, refresh_rss_feed
    warnings = []
    invalidate_feed_cache()
    for podcast_id, priority in priority_changes:
        try:
            db.restamp_pending_priorities(podcast_id, priority)
        except Exception:
            warnings.append('Pending queue priorities could not be refreshed.')
    for slug in slugs:
        if slug not in refresh_slugs and slug not in mode_before:
            continue
        try:
            podcast = db.get_podcast_row(slug)
            outcome = on_feed_mode_changed(slug, mode_before[slug], podcast) if slug in mode_before and podcast else None
            if outcome is None and slug in refresh_slugs:
                db.update_podcast_etag(slug, None, None)
                outcome = refresh_rss_feed(slug, podcast.get('source_url'), force=True) if podcast else None
            if outcome is not None:
                if not outcome.success:
                    warnings.append('One or more served feeds could not be refreshed after commit.')
        except Exception:
            logging.getLogger('podcast.config_transfer').exception(
                'Imported feed refresh failed for %s after commit', slug)
            warnings.append('One or more served feeds could not be refreshed after commit.')
    return sorted(set(warnings))
