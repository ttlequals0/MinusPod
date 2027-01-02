"""Settings registry regression tests.

Pin the byte-level behavior of the SETTINGS_REGISTRY consumers (schema seeding, reset_setting defaults, the
bulk reset key list, the GET /settings defaults block) against pre-registry snapshots. Long prompts are
compared via sha256.
"""
import hashlib
import os
import sys
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from config import (
    SEGMENT_CATEGORIES, DEFAULT_SEGMENT_ACTION,
    DEFAULT_COMMUNITY_SYNC_CATEGORIES_JSON,
)
from database import Database
from database.settings import (
    AD_RESET_SETTING_KEYS, SETTINGS_REGISTRY,
    registry_current_value, registry_default, registry_get_default,
)

# Env vars that influence seed/reset defaults; cleared for determinism.
_SEED_ENV_VARS = (
    'RETENTION_PERIOD', 'PROCESSING_SOFT_TIMEOUT', 'PROCESSING_HARD_TIMEOUT',
    'WHISPER_MODEL', 'WHISPER_LANGUAGE', 'WHISPER_BACKEND',
    'WHISPER_API_BASE_URL', 'WHISPER_API_MODEL', 'WHISPER_COMPUTE_TYPE', 'PARAKEET_QUANTIZATION',
    'LLM_PROVIDER', 'OPENAI_MODEL', 'OPENAI_BASE_URL', 'SYSTEMONE_BASE_URL',
    'AUDIO_BITRATE', 'SKIP_FLAC_COMPRESSION',
    'AD_DETECTION_PARALLEL_WINDOWS', 'AD_REVIEWER_PARALLEL_ADS',
    'MINUSPOD_MAX_ARTWORK_BYTES', 'MINUSPOD_MAX_RSS_BYTES',
    'MAX_AUDIO_DOWNLOAD_MB', 'AUTO_PROCESS_ENABLED', 'FEED_AUTH_ENABLED',
    'ARTWORK_WATERMARK_ENABLED', 'ARTWORK_BADGE_POSITION', 'DOWNLOAD_GEO_LOOKUP_ENABLED',
    'VAD_GAP_DETECTION_ENABLED', 'VAD_GAP_START_MIN_SECONDS',
    'VAD_GAP_MID_MIN_SECONDS', 'VAD_GAP_TAIL_MIN_SECONDS',
    'TRANSCRIBE_MAX_CHUNK_SECONDS', 'TRANSCRIBE_CONCURRENT_CHUNKS', 'GPU_TRANSCRIBE_MAX_CONCURRENT', 'WHISPER_DEVICE',
    'TRANSCRIBE_CHUNK_OVERLAP_SECONDS', 'TZ',
    'LLM_USAGE_URL', 'RATE_LIMIT_PROBE_MINUTES',
)

# Snapshot of _seed_default_settings output captured from the pre-registry
# code (fresh DB, settings table emptied, env vars above unset).
# value entries: plain string, or ('sha256', hexdigest) for prompt bodies.
SEED_SNAPSHOT = {    '_review_prompt_migrated': 'true',
    'audio_bitrate': '128k',
    'audio_encoder_compression_level': 'default',
    'chapter_prompt': ('sha256', '775fa7d9ed7bbd75b45d7b0471519c9e5f6142e8aa5ae1ff979f4f7492407fe5'),
    'pattern_cleanup_prompt': ('sha256', '9afdc1f10e265d421a8d39f04ff0a13e00275ac436aa51517c2b3a7d2213f145'),
    'audio_normalize_enabled': 'false',
    'audio_replacement_sound_enabled': 'true',
    'audio_mp3_stream_copy_enabled': 'false',
    'audio_normalize_intensity': 'normal',
    'auto_process_enabled': 'true',
    'chapters_enabled': 'true',
    'chapters_mode': 'auto',
    'chapters_in_notes': 'false',
    'date_format': 'auto',
    'time_format': 'auto',
    'week_start': 'auto',
    'reasoning_fallback_level': 'auto',
    'review_links_in_notes': 'false',
    'processing_summary_in_notes': 'false',
    'use_publisher_assets': 'false',
    'ad_chapters_include_held': 'false',
    'ad_chapter_title_format': 'Ad: {label}',
    'ad_chapter_held_title_format': 'Possible ad: {label}',
    'ad_chapter_resume_title': 'Show',
    'ad_chapter_min_confidence': '0.9',
    'community_sync_categories': DEFAULT_COMMUNITY_SYNC_CATEGORIES_JSON,
    'detect_show_segments': '0',
    'snip_short_asks': '0',
    'hold_for_review': '0',
    'seed_sponsors_detection': 'true',
    'seed_sponsors_verification': 'true',
    'seed_sponsors_reviewer': 'true',
    'seed_sponsors_resurrect': 'true',
    'text_recurrence_hints': 'false',
    'ad_addressing_mode': 'timestamps',
    'jit_blocked_user_agents': '[]',
    'process_new_episodes_first': '1',
    'queue_order': 'queued',
    'reprocess_corrections_policy': 'keep',
    'splice_veto_enabled': 'true',
    'audio_analysis_enabled': 'true',
    'splice_evidence_enabled': 'true',
    'differential_hold_min_seconds': '10',
    'held_widen_seconds': '0',
    'cut_edge_pause_drop_db': '15',
    'cut_edge_crossfade_ms': '40',
    'differential_measured_corr_max': '0.60',
    'differential_fetch_mode': 'auto',
    'skip_second_pass': 'false',
    'transcript_differential_enabled': 'true',
    'enable_ad_review': 'true',
    'keep_original_audio': 'true',
    'stream_jit_enabled': 'false',
    'stream_followup_enabled': 'true',
    'stream_bitrate': 'auto',
    'stream_chunk_seconds': '60',
    'stream_first_chunk_seconds': '30',
    'stream_slots': '1',
    'stream_holds_per_worker': '4',
    'episode_stream_player_enabled': 'false',
    'learning_min_confidence': '0.85',
    'learning_min_confidence_long': '0.92',
    'learning_min_pattern_duration': '15',
    'learning_max_pattern_duration': '120',
    'llm_provider': 'anthropic',
    'max_feed_episodes': '300',
    'min_cut_confidence': '0.80',
    'offline_queue_enabled': 'false',
    'llm_json_schema_enabled': 'false',
    'rate_limit_hold_enabled': 'false',
    'processing_schedule_enabled': 'false',
    'processing_schedule_start': '00:00',
    'processing_schedule_end': '06:00',
    'processing_schedule_days': 'mon,tue,wed,thu,fri,sat,sun',
    'llm_usage_url': '',
    'rate_limit_probe_minutes': '5',
    'provider_budget_enabled': 'false',
    'provider_budget_daily_limit_microusd': '0',
    'provider_budget_max_reservations': '1',
    'provider_budget_unknown_cost': 'deny',
    'provider_budget_unknown_reserve_microusd': '0',
    'provider_budget_display_currency': 'USD',
    'provider_budget_fx_rate': '1',
    'provider_budget_fx_source_date': '',
    'provider_budget_fx_fetched_at': '',
    'offline_queue_ttl_hours': '48',
    'omit_temperature': 'false',
    'only_expose_processed_default': 'false',
    'feed_itunes_block': 'true',
    'require_manual_approval_default': 'false',
    'precise_cut_edges': 'false',
    'whats_new_on_upgrade': 'true',
    'openai_base_url': 'http://localhost:8000/v1',
    'systemone_base_url': '',
    'systemone_tunables_primary_typesafe': '{"categoryContext":2,"categoryPass":true,"defaultCategory":"sponsor","detectionEnter":0.95,"detectionStay":0.4,"maxChoiceOptions":255,"maxConcurrentOperations":4,"maxPromptTokens":null,"maxQuestionsPerRequest":null,"maxRequestBytes":null,"requestDeadlineSeconds":75.0,"retryAfterMaxSeconds":5.0}',
    'systemone_tunables_primary_compatible': '{"categoryContext":2,"categoryPass":true,"defaultCategory":"sponsor","detectionEnter":0.95,"detectionStay":0.4,"maxChoiceOptions":null,"maxConcurrentOperations":4,"maxPromptTokens":null,"maxQuestionsPerRequest":null,"maxRequestBytes":null,"requestDeadlineSeconds":75.0,"retryAfterMaxSeconds":5.0}',
    'systemone_tunables_secondary_typesafe': '{"categoryContext":2,"categoryPass":true,"defaultCategory":"sponsor","detectionEnter":0.95,"detectionStay":0.4,"maxChoiceOptions":255,"maxConcurrentOperations":4,"maxPromptTokens":null,"maxQuestionsPerRequest":null,"maxRequestBytes":null,"requestDeadlineSeconds":75.0,"retryAfterMaxSeconds":5.0}',
    'systemone_tunables_secondary_compatible': '{"categoryContext":2,"categoryPass":true,"defaultCategory":"sponsor","detectionEnter":0.95,"detectionStay":0.4,"maxChoiceOptions":null,"maxConcurrentOperations":4,"maxPromptTokens":null,"maxQuestionsPerRequest":null,"maxRequestBytes":null,"requestDeadlineSeconds":75.0,"retryAfterMaxSeconds":5.0}',

    'podping_enabled': 'false',
    'processing_hard_timeout_seconds': '7200',
    'processing_soft_timeout_seconds': '3600',
    'resurrect_prompt': ('sha256', 'acb50061101c13546c2daad89b2aa4802c65caee921b15ca6c7dfa362c98d45b'),  # Updated for semantic is_ad schema line
    'retention_period_minutes': '1440',
    'review_max_boundary_shift': '60',
    'review_model': 'same_as_pass',
    'review_provider': 'same_as_pass',
    'secondary_provider_enabled': 'false',
    'secondary_provider_base_url': 'http://localhost:8000/v1',
    'review_prompt': ('sha256', '71f8a86b21db7272c5ec9e981faf09c64dd73f5355a8dc232173d602bb924d0f'),  # Updated for the measured-fingerprint sentence
    'rss_refresh_interval_minutes': '15',
    'adaptive_refresh_enabled': 'true',
    'adaptive_refresh_max_minutes': '60',
    'auto_process_max_age_hours': '48',
    'feed_add_backfill_count': '0',
    'dormant_feed_days': '0',
    'unfetched_retention_days': '0',
    'fetched_retention_grace_days': '3',
    'queue_manual_boost': '20',
    'queue_fresh_boost': '5',
    'queue_bulk_boost': '0',
    'segment_category_actions': '{}',
    'segment_override_actions': '{"known_pattern": "remove", "inserted_ad": "remove"}',
    'system_prompt': ('sha256', '20ed55333d9e12d653308a379cb8c69a354fe04fd4e62c90abf749fec7d9031e'),  # Updated for cross_promo semantics change
    'transcribe_chunk_overlap_seconds': '30',
    'transcribe_concurrent_chunks': '4',
    'parakeet_cpu_workers': '1',
    'parakeet_quantization': 'auto',
    'community_snapshots_keep': '3',
    'community_sync_frequency': 'daily',
    'whisper_api_timeout_seconds': '600',
    'transcribe_max_chunk_seconds': '600',
    'local_model_idle_unload_seconds': '1800',
    'whisper_pool_enabled': 'false',
    'whisper_pool_max_requests': '4',
    'whisper_pool_max_episodes': '1',
    'transition_threshold_db': '3.5',
    'verification_miss_autocut_min_confidence': '0',
    'verification_miss_hold_min_confidence': '0.60',
    'verification_prompt': ('sha256', '5769703ba6a265037affeb6dc4a34e656dae57e82771ea4cd98b36c8aea1d5a2'),
    'volume_threshold_db': '3.0',
    'vtt_transcripts_enabled': 'true',
    'whisper_language': 'en',
    'whisper_model': 'small',
    # Provider failover (#806).
    'failover_llm_enabled': 'false',
    'failover_llm_base_url': 'http://localhost:8000/v1',
    'failover_llm_detection_model': '',
    'failover_llm_review_model': '',
    'failover_llm_verification_model': '',
    'failover_llm_chapters_model': '',
    'failover_whisper_enabled': 'false',
    'failover_whisper_backend': 'openai-api',
    'failover_whisper_model': '',
    'failover_whisper_api_base_url': '',
    'failover_whisper_api_model': 'whisper-1',
    'failover_whisper_api_timeout_seconds': '600',
    'failover_whisper_language': '',
    'failover_probe_interval_minutes': '5',
    'failover_recovery_probes': '3',
    'local_upload_max_mb': '1024',
    'client_server_name': 'MinusPod',
    'client_max_profiles': '50',
    'client_max_devices_per_profile': '25',
    'client_pairing_code_minutes': '10',
    'client_pairing_max_attempts': '5',
    'client_addresses': '[]',
    'media_base_url': '',
    'media_send_feed_keys': 'false',
    'media_keys_origin': '',
    'client_sessions_per_profile': '500000',
    'client_session_archive_bytes_per_profile': '1073741824',
    'client_items_per_profile': '200000',
    'client_item_bytes_per_profile': '67108864',
    'client_statistics_rows_per_profile': '1000000',
    'client_event_retention_days': '30',
    'client_latest_per_request': '10',
    'client_requests_per_day': '50',
    'client_new_feeds_per_day': '50',
    'client_retention_protect_days': '30',
    'client_device_can_add_show': 'true',
    'client_retention_protect_in_use': 'true',
    'client_feedback_mode': 'review',
    'client_poke_allowed_hosts': '[]',
    'whisper_max_attempts': '2',
    'gpodder_enabled': 'false',
    'gpodder_server_url': '',
    'gpodder_username': '',
    'gpodder_device_id': 'minuspod',
    'gpodder_target_devices': '[]',
    'gpodder_sync_subscribed': 'true',
    'gpodder_sync_youtube': 'true',
    'gpodder_sync_local': 'false',
    'gpodder_sync_recents': 'false',
    'gpodder_replace_originals': 'false',
    'gpodder_address': 'local',
    'gpodder_settle_seconds': '30',
    'gpodder_full_check_hours': '24',
    'abs_enabled': 'false',
    'abs_server_url': '',
    'abs_library_id': '',
    'abs_folder_id': '',
    'abs_sync_subscribed': 'true',
    'abs_sync_youtube': 'true',
    'abs_sync_local': 'false',
    'abs_max_episodes_to_keep': '0',
    'abs_update_max_episodes': 'false',
    'abs_enforce_episode_limit': 'false',
    'abs_remove_on_delete': 'false',
    'abs_address': 'local',
    'culvert_enabled': 'false',
    'youtube_enabled': 'false',
    'youtube_process_delay_minutes': '60',
    'youtube_sb_probe_attempts': '6',
    'youtube_sb_probe_interval_minutes': '30',
    'youtube_sb_watch_interval_hours': '6',
    'youtube_sb_watch_max_days': '7',
    'youtube_llm_fallback': 'true',
    'youtube_ceiling_llm_fallback': 'true',
    'youtube_captions_as_transcript': 'true',
    'youtube_hide_private': 'true',
    'youtube_transcribe_fallback': 'false',
    'youtube_ytdlp_auto_update': 'true',
    'youtube_ytdlp_extra_args': '',
    'youtube_proxy_url': '',
    'youtube_sb_submit_enabled': 'false',
    'youtube_sb_vote_enabled': 'false',
    'youtube_sb_recheck_enabled': 'true',
    'youtube_early_pattern_pass': 'true',
}

# The pre-registry bulk reset endpoint reset exactly these keys (62 hand-enumerated + 23 stage tunables via
# STAGE_TUNABLE_PAYLOAD_KEYS); the ad-chapter settings were retired from the registry in 2.98.0 (62 -> 60).
EXPECTED_AD_RESET_KEYS = {
    'system_prompt', 'verification_prompt', 'claude_model',
    'verification_model', 'whisper_model', 'vtt_transcripts_enabled',
    'chapters_enabled', 'chapters_mode', 'chapters_in_notes', 'queue_order',
    'reprocess_corrections_policy',
    'review_links_in_notes', 'processing_summary_in_notes', 'use_publisher_assets', 'chapters_model',
    'skip_second_pass', 'differential_fetch_mode',
    'transcript_differential_enabled',
    'ad_chapters_include_held', 'ad_chapter_title_format',
    'ad_chapter_held_title_format', 'ad_chapter_resume_title',
    'ad_chapter_min_confidence',
    'min_cut_confidence', 'auto_process_enabled', 'audio_bitrate',
    'audio_encoder_compression_level',
    'audio_normalize_enabled', 'audio_normalize_intensity',
    'audio_replacement_sound_enabled', 'audio_mp3_stream_copy_enabled',
    'whisper_api_timeout_seconds', 'local_model_idle_unload_seconds',
    'transcribe_max_chunk_seconds', 'transcribe_concurrent_chunks',
    'transcribe_chunk_overlap_seconds', 'parakeet_cpu_workers', 'parakeet_quantization',
    'tail_retranscribe_min_seconds', 'tail_retranscribe_max_seconds',
    'gpu_transcribe_max_concurrent', 'whisper_device', 'whisper_cpu_threads',
    'whisper_pool_enabled', 'whisper_pool_max_requests', 'whisper_pool_max_episodes',
    'ad_detection_parallel_windows',
    'ad_reviewer_parallel_ads', 'max_artwork_bytes', 'max_rss_bytes',
    'max_audio_download_mb',
    'llm_provider', 'openai_base_url', 'systemone_base_url', 'pricing_source_mode',
    'systemone_tunables_primary_typesafe', 'systemone_tunables_primary_compatible',
    'systemone_tunables_secondary_typesafe', 'systemone_tunables_secondary_compatible',
    'secondary_provider', 'secondary_provider_base_url',
    'openrouter_api_key', 'openrouter_request_headers',
    'whisper_backend', 'whisper_api_base_url', 'whisper_api_key', 'whisper_request_headers',
    'whisper_api_model', 'whisper_compute_type', 'whisper_language',
    'skip_flac_compression', 'transcribe_raw_api_chunks', 'vad_gap_detection_enabled',
    'vad_gap_cut_speechless_adjacent', 'vad_gap_start_min_seconds',
    'vad_gap_mid_min_seconds', 'vad_gap_tail_min_seconds',
    'audio_cue_detection_enabled', 'audio_cue_freq_min_hz',
    'audio_cue_freq_max_hz', 'audio_cue_prominence_db',
    'audio_cue_min_confidence', 'audio_cue_template_score',
    'audio_cue_formant_atten_db', 'audio_cue_create_from_pairs',
    'audio_cue_cut_matches',
    'audio_cue_snap_confidence', 'audio_cue_snap_lead_seconds',
    'audio_cue_snap_lag_seconds', 'audio_cue_block_reach_seconds',
    'audio_cue_capture_min_seconds',
    'audio_cue_capture_max_seconds', 'audio_cue_capture_max_intro_seconds',
    'audio_cue_capture_max_outro_seconds', 'audio_cue_pair_confidence',
    'audio_cue_pair_min_break_seconds', 'audio_cue_pair_max_break_seconds',
    'audio_cue_pair_max_break_fraction',
    'audio_cue_pair_orient_window_seconds',
    'detection_temperature', 'detection_max_tokens',
    'detection_reasoning_budget', 'detection_reasoning_level',
    'verification_temperature', 'verification_max_tokens',
    'verification_reasoning_budget', 'verification_reasoning_level',
    'reviewer_temperature', 'reviewer_max_tokens',
    'reviewer_reasoning_budget', 'reviewer_reasoning_level',
    'chapter_boundary_temperature', 'chapter_boundary_max_tokens',
    'chapter_boundary_reasoning_budget', 'chapter_boundary_reasoning_level',
    'chapter_target_seconds', 'chapter_window_seconds',
    'chapter_max_boundaries', 'chapter_min_duration_seconds',
    'chapter_title_temperature', 'chapter_title_max_tokens',
    'chapter_title_reasoning_budget', 'chapter_title_reasoning_level',
    'ollama_num_ctx', 'window_size_seconds', 'window_overlap_seconds',
    'held_widen_seconds',
    'cut_edge_pause_drop_db', 'cut_edge_crossfade_ms',
    'verification_miss_hold_min_confidence',
    'verification_miss_autocut_min_confidence',
    'learning_min_confidence', 'learning_min_confidence_long',
    'learning_min_pattern_duration', 'learning_max_pattern_duration',
    'differential_measured_corr_max', 'differential_hold_min_seconds',
    'splice_veto_enabled', 'reasoning_fallback_level',
    'audio_analysis_enabled', 'splice_evidence_enabled',
    'ad_detection_exclude_start_seconds',
    # Provider failover (#806).
    'whisper_max_attempts',
    # Audio fingerprinting.
    'fingerprint_enabled', 'fingerprint_match_strictness',
    'fingerprint_min_coverage', 'fingerprint_gap_tolerance_s',
    'fingerprint_min_ad_length_s',
}

# Keys reset_setting() must refuse (return False), captured from the pre-registry code. Includes feed_auth_key
# (reset must never wipe a live key) and the *_prompt_override keys (cleared by reset_prompts_only instead).
NON_RESETTABLE_KEYS = (
    'detect_show_segments', 'process_new_episodes_first',
    'enable_ad_review', 'feed_auth_key', 'keep_original_audio',
    'max_feed_episodes', 'offline_queue_enabled', 'offline_queue_ttl_hours',
    'only_expose_processed_default', 'feed_itunes_block', 'omit_temperature',
    'require_manual_approval_default', 'whats_new_on_upgrade',
    'precise_cut_edges',
    'podping_enabled', 'positional_prior_enabled',
    'processing_hard_timeout_seconds', 'processing_soft_timeout_seconds',
    'retention_days', 'review_max_boundary_shift', 'review_model',
    'review_provider', 'secondary_provider_enabled',
    'rss_refresh_interval_minutes', 'adaptive_refresh_enabled', 'adaptive_refresh_max_minutes',
    'dormant_feed_days', 'segment_category_actions', 'segment_override_actions',
    'unfetched_retention_days', 'fetched_retention_grace_days',
    'queue_manual_boost', 'queue_fresh_boost', 'queue_bulk_boost',
    'community_sync_categories',
    'system_prompt_override', 'verification_prompt_override',
    'review_prompt_override', 'resurrect_prompt_override',
    'chapter_prompt_override',
    'pattern_cleanup_schedule_anchor',
    'transition_threshold_db', 'volume_threshold_db',
    'nonexistent_key_xyz',
)


@pytest.fixture
def clean_env(monkeypatch):
    for var in _SEED_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def _settings_rows(db):
    conn = db.get_connection()
    return {
        row['key']: (row['value'], row['is_default'])
        for row in conn.execute(
            "SELECT key, value, is_default FROM settings")
    }


def _assert_value(key, actual, expected):
    if isinstance(expected, tuple):
        digest = hashlib.sha256(actual.encode()).hexdigest()
        assert digest == expected[1], f"{key}: prompt hash changed"
    else:
        assert actual == expected, f"{key}: {actual!r} != {expected!r}"


class TestSeedSnapshot:
    def test_seed_matches_pre_registry_snapshot(self, temp_db, clean_env):
        conn = temp_db.get_connection()
        conn.execute("DELETE FROM settings")
        conn.commit()
        temp_db._seed_default_settings(conn)
        rows = _settings_rows(temp_db)

        assert set(rows) == set(SEED_SNAPSHOT), (
            f"seeded key set drifted: only-seeded="
            f"{set(rows) - set(SEED_SNAPSHOT)} "
            f"only-snapshot={set(SEED_SNAPSHOT) - set(rows)}")
        for key, expected in SEED_SNAPSHOT.items():
            value, is_default = rows[key]
            assert is_default == 1, f"{key} seeded with is_default={is_default}"
            _assert_value(key, value, expected)

    def test_seed_with_openai_model_env_populates_model_keys(
            self, temp_db, clean_env, monkeypatch):
        monkeypatch.setenv('OPENAI_MODEL', 'gpt-5-mini')
        conn = temp_db.get_connection()
        conn.execute("DELETE FROM settings")
        conn.commit()
        temp_db._seed_default_settings(conn)
        rows = _settings_rows(temp_db)

        for key in ('claude_model', 'verification_model', 'chapters_model'):
            assert rows[key] == ('gpt-5-mini', 1), f"{key}: {rows[key]!r}"

    def test_seed_without_openai_model_env_leaves_model_keys_unset(
            self, temp_db, clean_env):
        conn = temp_db.get_connection()
        conn.execute("DELETE FROM settings")
        conn.commit()
        temp_db._seed_default_settings(conn)
        rows = _settings_rows(temp_db)

        for key in ('claude_model', 'verification_model', 'chapters_model'):
            assert key not in rows, f"{key} unexpectedly seeded: {rows.get(key)!r}"

    def test_fresh_db_init_registry_rows(self, clean_env, tmp_path):
        # On a fresh full init, migrations run before _migrate_from_json, so
        # env-backed and reviewer keys are inserted by migrations and the
        # legacy seed path is skipped. Pin the registry-owned subset.
        Database._instance = None
        try:
            db = Database(data_dir=str(tmp_path))
            rows = _settings_rows(db)
        finally:
            Database._instance = None
        expected = {
            'ad_detection_parallel_windows': '4',
            'ad_reviewer_parallel_ads': '4',
            'artwork_watermark_enabled': 'false',
            'download_geo_lookup_enabled': 'false',
            'allow_public_processing': 'true',
            'audio_bitrate': '128k',
            'auto_process_enabled': 'true',
            'enable_ad_review': 'true',
            'feed_auth_enabled': 'true',
            'llm_provider': 'anthropic',
            'max_artwork_bytes': '26214400',
            'max_audio_download_mb': '500',
            'whisper_device': 'cpu',
            'gpu_transcribe_max_concurrent': '1',
            'max_rss_bytes': '209715200',
            'review_max_boundary_shift': '60',
            'review_model': 'same_as_pass',
            'skip_flac_compression': 'false',
            'review_prompt': SEED_SNAPSHOT['review_prompt'],
            'resurrect_prompt': SEED_SNAPSHOT['resurrect_prompt'],
        }
        for key, exp in expected.items():
            assert key in rows, f"fresh init missing {key}"
            value, is_default = rows[key]
            assert is_default == 1, f"{key} is_default={is_default}"
            _assert_value(key, value, exp)


class TestResetSetting:
    def test_non_resettable_keys_return_false(self, temp_db, clean_env):
        for key in NON_RESETTABLE_KEYS:
            assert temp_db.reset_setting(key) is False, (
                f"{key} unexpectedly resettable")

    def test_reset_does_not_wipe_feed_auth_key(self, temp_db, clean_env):
        temp_db.set_setting('feed_auth_key', 'live-key', is_default=False)
        assert temp_db.reset_setting('feed_auth_key') is False
        assert temp_db.get_setting('feed_auth_key') == 'live-key'

    def test_reset_values_match_pre_registry_defaults(self, temp_db, clean_env):
        expected = {
            'min_cut_confidence': '0.80',
            'retention_period_minutes': '1440',
            'whisper_backend': 'local',
            'whisper_api_model': 'whisper-1',
            'vad_gap_mid_min_seconds': '8.0',
            'min_content_between_ads_seconds': '12.0',
            'ad_detection_exclude_start_seconds': '0',
            'max_uncorroborated_cut_share': '50.0',
            'audio_cue_freq_min_hz': '1500',
            'audio_cue_pair_orient_window_seconds': '20.0',
            'silence_snap_noise_db': '-50.0',
            'pricing_source_mode': 'auto',
            'transcribe_max_chunk_seconds': '600',
            'local_model_idle_unload_seconds': '1800',
        }
        for key, value in expected.items():
            temp_db.set_setting(key, 'customized', is_default=False)
            assert temp_db.reset_setting(key) is True
            rows = _settings_rows(temp_db)
            assert rows[key] == (value, 1), (
                f"{key}: {rows[key]!r} != {(value, 1)!r}")

    def test_reset_model_key_clears_row_without_env(self, temp_db, clean_env):
        for key in ('claude_model', 'verification_model', 'chapters_model'):
            temp_db.set_setting(key, 'openai/gpt-stale', is_default=False)
            assert temp_db.reset_setting(key) is True
            assert temp_db.get_setting(key) is None

    def test_reset_model_key_uses_env_when_set(self, temp_db, clean_env, monkeypatch):
        monkeypatch.setenv('OPENAI_MODEL', 'gpt-5-mini')
        temp_db.set_setting('claude_model', 'openai/gpt-stale', is_default=False)
        assert temp_db.reset_setting('claude_model') is True
        assert temp_db.get_setting('claude_model') == 'gpt-5-mini'

    def test_reset_prompt_restores_default_text(self, temp_db, clean_env):
        temp_db.set_setting('system_prompt', 'my prompt', is_default=False)
        assert temp_db.reset_setting('system_prompt') is True
        value = temp_db.get_setting('system_prompt')
        _assert_value('system_prompt', value, SEED_SNAPSHOT['system_prompt'])

    def test_reset_stage_tunable_clears_row(self, temp_db, clean_env):
        temp_db.set_setting('detection_temperature', '0.7', is_default=False)
        assert temp_db.reset_setting('detection_temperature') is True
        rows = _settings_rows(temp_db)
        assert rows['detection_temperature'] == ('', 1)

    def test_reset_secret_deletes_row(self, temp_db, clean_env):
        temp_db.set_setting('openrouter_api_key', 'sk-or-abc', is_default=False)
        assert temp_db.reset_setting('openrouter_api_key') is True
        assert temp_db.get_setting('openrouter_api_key') is None

    def test_reset_env_backed_uses_env_default(self, temp_db, monkeypatch):
        monkeypatch.setenv('AUDIO_BITRATE', '192k')
        temp_db.set_setting('audio_bitrate', '256k', is_default=False)
        assert temp_db.reset_setting('audio_bitrate') is True
        rows = _settings_rows(temp_db)
        assert rows['audio_bitrate'] == ('192k', 1)


class TestAdResetKeyList:
    def test_derived_key_list_matches_pre_registry_endpoint(self):
        assert set(AD_RESET_SETTING_KEYS) == EXPECTED_AD_RESET_KEYS
        assert len(AD_RESET_SETTING_KEYS) == len(EXPECTED_AD_RESET_KEYS)


class TestGetDefaults:
    def test_payload_defaults_match_pre_registry_values(self, clean_env):
        expected = {
            'minCutConfidence': 0.80,
            'maxFeedEpisodes': 300,
            'enableAdReview': True,
            'reviewModel': 'same_as_pass',
            'reviewMaxBoundaryShift': 60,
            'vttTranscriptsEnabled': True,
            'onlyExposeProcessedDefault': False,
            'whisperModel': 'small',
            'whisperBackend': 'local',
            'whisperLanguage': 'en',
            'whisperComputeType': 'auto',
            'vadGapDetectionEnabled': True,
            'vadGapCutSpeechlessAdjacent': False,
            'vadGapMidMinSeconds': 8.0,
            'minContentBetweenAdsSeconds': 12.0,
            'adDetectionExcludeStartSeconds': 0.0,
            'audioCueFreqMinHz': 1500,
            'audioCueProminenceDb': 9.0,
            'silenceSnapNoiseDb': -50.0,
            'audioBitrate': '128k',
            'audioReplacementSoundEnabled': True,
            'audioMp3StreamCopyEnabled': False,
            'audioNormalizeEnabled': False,
            'audioNormalizeIntensity': 'normal',
            'skipFlacCompression': False,
            'transcribeRawApiChunks': False,
            'adDetectionParallelWindows': 4,
            'adReviewerParallelAds': 4,
            'maxArtworkBytes': 26214400,
            'maxRssBytes': 209715200,
            'maxAudioDownloadMb': 500,
            'transcribeMaxChunkSeconds': 600,
            'localModelIdleUnloadSeconds': 1800,
            'transcribeConcurrentChunks': 4,
            'transcribeChunkOverlapSeconds': 30,
            'parakeetCpuWorkers': 1,
            'parakeetQuantization': 'auto',
            'gpuTranscribeMaxConcurrent': 1,
            'whisperCpuThreads': 0,
            'whisperDevice': 'cpu',
            'tailRetranscribeMinSeconds': 10.0,
            'tailRetranscribeMaxSeconds': 600.0,
            'llmProvider': 'anthropic',
            'openaiBaseUrl': 'http://localhost:8000/v1',
            'systemoneBaseUrl': '',
            'pricingSourceMode': 'auto',
            'autoProcessEnabled': True,
            'feedAuthEnabled': True,
            'artworkWatermarkEnabled': False,
            'positionalPriorEnabled': False,
            'spliceVetoEnabled': True,
            'segmentCategoryActions': {cat: DEFAULT_SEGMENT_ACTION for cat in SEGMENT_CATEGORIES},
            'communitySyncCategories': list(SEGMENT_CATEGORIES),
            'notificationTimezone': 'UTC',
        }
        payload = {
            spec.payload_key: registry_get_default(key)
            for key, spec in SETTINGS_REGISTRY.items() if spec.payload_key
        }
        for name, value in expected.items():
            assert payload[name] == value, (
                f"{name}: {payload[name]!r} != {value!r}")
            assert type(payload[name]) is type(value), (
                f"{name}: type {type(payload[name]).__name__}")

    def test_payload_key_set_matches_pre_registry_defaults_block(self):
        # The pre-registry defaults block had 68 entries (67 per-setting defaults plus the constant
        # openrouterBaseUrl); audioCuePairOrientWindowSeconds was absent, so preserve that. The count below
        # grows with each setting given a payload key (rate-limit hold settings have none) and fell by 2
        # when the ad-chapter settings retired (2.98.0) and by 1 when the streaming download-behaviour
        # switch left the payload (the tunable stays as an internal escape hatch).
        payload_keys = {
            spec.payload_key for spec in SETTINGS_REGISTRY.values()
            if spec.payload_key
        }
        assert len(payload_keys) == 235
        assert 'systemoneBaseUrl' in payload_keys
        assert 'failoverWhisperMaxAttempts' in payload_keys
        assert 'audioCuePairOrientWindowSeconds' not in payload_keys
        assert 'audioCuePairMaxBreakFraction' in payload_keys

    def test_registry_default_strings(self, clean_env):
        assert registry_default('min_cut_confidence') == '0.80'
        assert registry_default('whisper_language') == 'en'
        assert registry_default('audio_cue_freq_max_hz') == '8000'


class TestValidatorHook:
    """SettingSpec.validator (Task: notification_timezone joins the registry)."""

    def test_notification_timezone_defaults_to_utc(self, clean_env):
        assert registry_default('notification_timezone') == 'UTC'

    def test_valid_tz_env_is_used(self, clean_env, monkeypatch):
        monkeypatch.setenv('TZ', 'America/New_York')
        assert registry_default('notification_timezone') == 'America/New_York'

    def test_invalid_tz_env_falls_back_to_utc_with_warning(self, clean_env, monkeypatch, caplog):
        monkeypatch.setenv('TZ', 'Not/AZone')
        with caplog.at_level('WARNING'):
            assert registry_default('notification_timezone') == 'UTC'
        assert any('Not/AZone' in r.message for r in caplog.records)

    def test_invalid_tz_env_warns_only_once_per_distinct_value(self, clean_env, monkeypatch, caplog):
        monkeypatch.setenv('TZ', 'CET-1CEST')
        with caplog.at_level('WARNING'):
            for _ in range(3):
                assert registry_default('notification_timezone') == 'UTC'
        warnings = [r for r in caplog.records if 'CET-1CEST' in r.message]
        assert len(warnings) == 1

    def test_invalid_stored_value_warns_only_once_per_distinct_value(self, clean_env, caplog):
        mock_db = MagicMock()
        mock_db.get_setting.return_value = 'CST6CDT7'
        with caplog.at_level('WARNING'):
            for _ in range(3):
                assert registry_current_value(mock_db, 'notification_timezone') == 'UTC'
        warnings = [r for r in caplog.records if 'CST6CDT7' in r.message]
        assert len(warnings) == 1

    def test_entries_without_a_validator_are_unaffected(self, clean_env, monkeypatch):
        # Spot-check two existing env-backed entries: a bogus env value is
        # still passed through verbatim, exactly as before the validator hook.
        monkeypatch.setenv('WHISPER_MODEL', 'not-a-real-model')
        assert registry_default('whisper_model') == 'not-a-real-model'
        monkeypatch.setenv('OPENAI_BASE_URL', 'not-a-real-url')
        assert registry_default('openai_base_url') == 'not-a-real-url'


class TestShippedPromptsTrackTheDefault:
    """Seeding only inserts, so an install keeps the prompt shipped when its database was created.

    A stale system prompt with no category guidance meant per-category actions never applied.
    """

    def test_the_prompts_are_marked_refreshable(self):
        from database.settings import SETTINGS_REGISTRY
        for key in ('system_prompt', 'verification_prompt',
                    'review_prompt', 'resurrect_prompt', 'chapter_prompt',
                    'pattern_cleanup_prompt'):
            assert SETTINGS_REGISTRY[key].refresh_default, key

    def test_nothing_else_is_refreshable(self):
        """Only shipped prompts and the idle-unload default track the shipped value."""
        from database.settings import SETTINGS_REGISTRY
        refreshable = {k for k, s in SETTINGS_REGISTRY.items() if s.refresh_default}
        assert refreshable == {'system_prompt', 'verification_prompt',
                               'review_prompt', 'resurrect_prompt',
                               'chapter_prompt', 'pattern_cleanup_prompt',
                               'local_model_idle_unload_seconds'}

    def test_refreshable_defaults_report_current_text(self):
        from database.settings import iter_refreshable_defaults
        from utils.constants import DEFAULT_SYSTEM_PROMPT
        values = dict(iter_refreshable_defaults())
        assert values['system_prompt'] == DEFAULT_SYSTEM_PROMPT
        assert 'CATEGORY:' in values['system_prompt']


def test_youtube_reset_keys_cover_every_default_but_the_switch():
    from database.settings import YOUTUBE_RESET_SETTING_KEYS
    from youtube import settings as yt_settings
    assert set(YOUTUBE_RESET_SETTING_KEYS) == set(yt_settings.DEFAULTS) - {'youtube_enabled'}
