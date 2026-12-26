"""Ad detection settings routes: /settings/ad-detection and its phase helpers."""

import json
import logging
import math
import sqlite3
from collections.abc import Mapping
from flask import request
import streaming_jit
from account_switch import attach_account_change, parse_choice, snapshot_account_identities
from api import (
    api, log_request, json_response, error_response, coded_error_response,
    get_database,
)
from config import (
    CUT_EDGE_CROSSFADE_MS_MAX, CUT_EDGE_CROSSFADE_MS_MIN,
    CUT_EDGE_PAUSE_DROP_DB_MAX, CUT_EDGE_PAUSE_DROP_DB_MIN,
    STREAM_BITRATES,
    STREAM_CHUNK_SECONDS_RANGE,
    STREAM_HOLDS_PER_WORKER_RANGE,
    STREAM_SLOTS_RANGE,
    HELD_WIDEN_MAX_SECONDS, RSS_REFRESH_MINUTES_MAX, RSS_REFRESH_MINUTES_MIN, global_hold_for_review, resolve_adaptive_refresh, resolve_refresh_floor_seconds,
    PRICING_OVERRIDE_OPTIONAL, PRICING_OVERRIDE_REQUIRED,
    ALLOWED_AUDIO_BITRATES, ALLOWED_AUDIO_ENCODER_COMPRESSION_LEVELS, AD_DETECTION_PARALLEL_WINDOWS_MIN,
    AD_DETECTION_PARALLEL_WINDOWS_MAX,
    AD_REVIEWER_PARALLEL_ADS_MIN,
    AD_REVIEWER_PARALLEL_ADS_MAX,
    WHISPER_API_TIMEOUT_MIN, WHISPER_API_TIMEOUT_MAX,
    LOCAL_MODEL_IDLE_UNLOAD_SECONDS_MIN, LOCAL_MODEL_IDLE_UNLOAD_SECONDS_MAX,
    WHISPER_POOL_MAX_REQUESTS_RANGE, WHISPER_POOL_MAX_EPISODES_RANGE,
    resolve_tail_retranscribe_tunables,
    SYSTEMONE_PROVIDERS, coerce_bool_setting,
    apply_ad_chapter_compat, MAX_AD_DURATION, MAX_AD_DURATION_CONFIRMED,
    MAX_ARTWORK_BYTES_MIN, MAX_ARTWORK_BYTES_MAX, MAX_RSS_BYTES_MIN,
    MAX_AUDIO_DOWNLOAD_MB_MIN,
    LOCAL_UPLOAD_MAX_MB_MIN, LOCAL_UPLOAD_MAX_MB_MAX,
    PODCAST_SEARCH_PROVIDERS,
    SEGMENT_CATEGORIES, SEGMENT_ACTIONS,
    segment_override_actions_error, inserted_ad_row_for_legacy_switch,
    legacy_switch_from_inserted_ad_row,
    LOW_AD_YIELD_ACTIONS,
    EPISODE_LOG_LEVELS,
    EPISODE_LOG_RETENTION_DAYS_MIN, EPISODE_LOG_RETENTION_DAYS_MAX,
    DOWNLOAD_HISTORY_RETENTION_DAYS_MIN, DOWNLOAD_HISTORY_RETENTION_DAYS_MAX,
    AUTO_PROCESS_MAX_AGE_ERROR, FEED_ADD_BACKFILL_COUNT_ERROR,
    valid_auto_process_max_age, valid_feed_add_backfill_count,
    DORMANT_FEED_DAYS_MIN, DORMANT_FEED_DAYS_MAX,
    MAX_LLM_WINDOW_AD_MIN, MAX_LLM_WINDOW_AD_MAX, MAX_UNCORROBORATED_CUT_SHARE_MAX,
    USER_AGENT_MAX_LENGTH, validate_user_agent,
    resolve_segment_category_actions_map, resolve_segment_override_actions_map,
    valid_ad_chapter_title_format,
)
import community_consent
from artwork_watermark import BADGE_POSITIONS
from audio_processor import NORMALIZE_PRESETS
from database.settings import (
    AD_RESET_SETTING_KEYS, ENUM_SETTING_FIELDS, SETTINGS_REGISTRY,
    registry_default, registry_get_default,
)

LOCAL_PROCESSING_BOOL_FIELDS = (
    ('audioAnalysisEnabled', 'audio_analysis_enabled'),
    ('spliceEvidenceEnabled', 'splice_evidence_enabled'),
    ('usePublisherAssets', 'use_publisher_assets'),
)
from user_agent import invalidate_cache as invalidate_user_agent_cache
from rate_limit_hold import clear_holds_for_provider_change
from llm_client import (
    get_effective_provider, llm_disabled,
)
from llm_capabilities import SYSTEMONE_REVIEWER_ERROR
from llm_route import (
    VALID_SLOTS, SAME_AS_PASS,
    SLOT_PRIMARY, SLOT_SECONDARY, resolved_stage_slot,
)
from tools.reviewer_calibration import calibration_revision, trigger_reviewer_calibration
from utils.culvert_defaults import culvert_enabled
from utils.gpu import cuda_available
from utils.secret_writes import SecretWriteRejected, set_or_clear_secret
from api.auth_state import recheck_auth
from api.settings import common, systemone_phases, provider_phases

logger = logging.getLogger('podcast.api')


def _rebuild_served_feeds():
    """Re-render served feeds so a body-changing setting shows up now."""
    from main_app.feeds import rebuild_all_served_feeds
    try:
        rebuild_all_served_feeds()
    except Exception as e:
        logger.warning(f"Served feed rebuild after a settings change failed: {e}")


@api.route('/settings/ad-detection', methods=['PUT'])
@log_request
def update_ad_detection_settings():
    """Update ad detection settings.

    Each phase helper applies a related slice of fields (prompts, models, numeric clamps,
    provider gating, whisper config) and returns None or an error response. All phases run
    in one transaction, so a rejection persists nothing; cache invalidation, hold clearing
    and reviewer calibration follow the commit.
    """
    data = request.get_json()

    if not data:
        return error_response('Request body required', 400)
    if not isinstance(data, dict):
        return error_response('request body must be a JSON object', 400)

    db = get_database()

    # Provider A/B rename aliases (#806): normalise before any validation
    # or applier phase sees the payload.
    for alias, canonical in common.PROVIDER_B_ALIASES.items():
        if alias in data and canonical not in data:
            data[canonical] = data.pop(alias)
    stage_provider_keys = (
        'detectionProvider', 'verificationProvider', 'chaptersProvider', 'reviewProvider')
    for key in stage_provider_keys:
        if key in data and data[key] is not None and not isinstance(data[key], str):
            return error_response(f'{key} must be a string or null', 400)
        if isinstance(data.get(key), str) and data[key] in common.SLOT_ALIASES:
            data[key] = common.SLOT_ALIASES[data[key]]

    action, cancel_ids, action_error = parse_choice(data)
    if action_error:
        return error_response(action_error, 400)

    if 'adAddressingMode' in data:
        value = str(data['adAddressingMode'] or '').strip().lower()
        if value not in ('timestamps', 'segment_ids', 'random'):
            return error_response(
                'adAddressingMode must be "timestamps", "segment_ids", or "random"', 400)

    validation_issue = validate_settings_payload(db, data)
    if validation_issue is not None:
        return error_response(*validation_issue)

    provider_endpoint_error = provider_phases.validate_provider_endpoint_security(data)
    if provider_endpoint_error is not None:
        return error_response(*provider_endpoint_error)

    before_identities = snapshot_account_identities()
    with common.post_commit_scope() as pending:
        try:
            with db.settings_transaction():
                changed_stages, previous_calibration = apply_settings_payload_in_transaction(db, data)
        except common._PhaseRejected as rejected:
            return rejected.response
        except sqlite3.Error:
            logger.exception("Settings save failed; no field was persisted")
            return error_response('Settings could not be saved', 500)

    common.run_post_commit(pending)

    finish_settings_payload_after_commit(db, changed_stages, previous_calibration)

    response = {'message': 'Settings updated'}
    attach_account_change(response, before_identities, action, cancel_ids)
    if 'snipShortAsks' in data:
        response['snipShortAsks'] = db.get_setting_bool('snip_short_asks')
    if 'holdForReview' in data:
        response['holdForReview'] = global_hold_for_review(db)
    return json_response(response)


def apply_settings_payload_in_transaction(db, data, *, allow_inactive_tunables=False):
    """Validate and apply an ad-detection settings payload inside a caller transaction."""
    validation_error = validate_settings_payload(
        db, data, allow_inactive_tunables=allow_inactive_tunables)
    if validation_error is not None:
        raise common._PhaseRejected(error_response(*validation_error))

    previous_model_identities = _model_identity_snapshot(db)

    phases = (
        _apply_prompt_fields,
        _apply_review_fields,
        _apply_model_fields,
        provider_phases._apply_provider_routing_fields,
        _apply_model_pricing_fields,
        _apply_processing_flags,
        _apply_feed_refresh_fields,
        _apply_queue_boost_fields,
        _apply_min_cut_confidence,
        _apply_audio_fields,
        _apply_size_caps,
        _apply_constrained_settings,
        # Secondary first so this save's stage routing resolves against the
        # slot state it is setting.
        provider_phases._apply_secondary_provider_fields,
        provider_phases._apply_failover_llm_fields,
        provider_phases._apply_failover_whisper_fields,
        provider_phases._apply_failover_policy_fields,
        provider_phases._apply_provider_timeout_fields,
        systemone_phases._apply_systemone_connection_fields,
        provider_phases._apply_provider_fields,
        provider_phases._apply_whisper_fields,
        _apply_vad_gap_fields,
        _apply_audio_cue_fields,
        _apply_positional_prior_fields,
        _apply_podcast_index_fields,
        _apply_transcribe_chunk_fields,
        lambda target_db, payload: _apply_stage_tunables(
            target_db, payload, allow_inactive_tunables=allow_inactive_tunables),
        systemone_phases._apply_systemone_tunables,
        _apply_opening_exclusion_fields,
        _apply_ad_merge_fields,
        _apply_max_ad_duration_fields,
        _apply_max_llm_window_ad_field,
        _apply_max_uncorroborated_cut_share_field,
        _apply_detection_tuning_fields,
        _apply_segment_category_actions,
        _apply_segment_override_actions,
        _apply_ad_chapter_fields,
        _apply_community_sync_categories,
        _apply_jit_blocked_user_agents,
        _apply_user_agent_fields,
        provider_phases._apply_provider_rate_limit_fields,
    )
    # A stage-model change makes that account's cooldown meaningless: the new
    # model can carry entirely different limits (issue #747). Detect before
    # the phases persist the new values, lift the hold after they succeed.
    changed_stages = _changed_stage_models(db, data)
    # Review route as stored now; the post-commit hook reruns the self-test
    # only when this save moves it.
    previous_calibration = calibration_revision()
    for phase in phases:
        err = phase(db, data)
        if err is not None:
            raise common._PhaseRejected(err)
    changed_stages.extend(_clear_models_for_identity_changes(
        db, previous_model_identities, data))
    changed_stages = sorted(set(changed_stages))
    return changed_stages, previous_calibration


def finish_settings_payload_after_commit(db, changed_stages, previous_calibration):
    """Run hold and reviewer effects after a shared settings transaction commits."""
    targets: dict[str, set] = {}
    for stage in changed_stages:
        provider_key, credential_slot = _stage_hold_target(db, stage)
        if provider_key:
            targets.setdefault(credential_slot, set()).add(provider_key)
    for credential_slot, provider_keys in targets.items():
        clear_holds_for_provider_change(
            db, 'stage model changed', provider_keys,
            credential_slot=credential_slot)
    trigger_reviewer_calibration(db, previous_calibration)


_STAGE_MODEL_KEYS = {
    'detection': ('claude_model', 'claudeModel'),
    'verification': ('verification_model', 'verificationModel'),
    'chapters': ('chapters_model', 'chaptersModel'),
    'review': ('review_model', 'reviewModel'),
}


_PRE_NONE_KEY = 'llm_pre_none_identity'
_MODEL_STAGES = (*_STAGE_MODEL_KEYS, 'pattern_cleanup')


def _model_identity_snapshot(db):
    identities = {
        stage: provider_phases._provider_account_identity(db, resolved_stage_slot(db, stage))
        for stage in _STAGE_MODEL_KEYS
    }
    identities['pattern_cleanup'] = provider_phases._provider_account_identity(
        db, resolved_stage_slot(db, 'pattern_cleanup'))
    identities['failover_llm'] = provider_phases._failover_llm_identity(db)
    identities['primary_none'] = llm_disabled(
        db.get_setting('llm_provider') or get_effective_provider())
    return identities


def _stored_pre_none_identities(db):
    try:
        raw = json.loads(db.get_setting(_PRE_NONE_KEY) or '{}')
    except ValueError:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {stage: tuple(ident) for stage, ident in raw.items()
            if stage in _MODEL_STAGES and isinstance(ident, list)}


def _clear_stage_models(db, stages, data, changed_stages):
    for stage in stages:
        if stage in _STAGE_MODEL_KEYS:
            setting_key, payload_key = _STAGE_MODEL_KEYS[stage]
            if payload_key in data:
                continue
            if stage == 'review' and db.get_setting(setting_key) == SAME_AS_PASS:
                continue
            if db.get_setting(setting_key):
                db.set_setting(setting_key, '', is_default=False)
                changed_stages.append(stage)
        elif ('patternCleanupModel' not in data
              and db.get_setting('pattern_cleanup_model') is not None):
            db.set_setting('pattern_cleanup_model', '', is_default=False)


def _clear_models_for_identity_changes(db, previous, data):
    current = _model_identity_snapshot(db)
    changed_stages = []
    if current['primary_none'] and not previous['primary_none']:
        # Keep the models; remember the accounts they belong to.
        db.set_setting(_PRE_NONE_KEY, json.dumps(
            {stage: list(previous[stage]) for stage in _MODEL_STAGES}), is_default=False)
        stages = ()
    elif previous['primary_none'] and not current['primary_none']:
        stored = _stored_pre_none_identities(db)
        db.set_setting(_PRE_NONE_KEY, '', is_default=False)
        # No stored identity: only a primary-slot model is known to be stale.
        stages = [stage for stage in _MODEL_STAGES
                  if (stored[stage] != current[stage] if stage in stored
                      else resolved_stage_slot(db, stage) == 'primary')]
    elif previous['primary_none']:
        stages = ()
    else:
        stages = [stage for stage in _MODEL_STAGES if previous[stage] != current[stage]]
    _clear_stage_models(db, stages, data, changed_stages)
    if previous['failover_llm'] != current['failover_llm']:
        for stage in ('detection', 'review', 'verification', 'chapters'):
            setting_key = f'failover_llm_{stage}_model'
            payload_key = 'failoverLlm' + stage.capitalize() + 'Model'
            if payload_key not in data:
                db.set_setting(setting_key, '', is_default=False)
    return changed_stages


def _validate_processing_defaults_payload(data):
    """Validate global feed defaults before the settings transaction writes."""
    if 'chaptersMode' in data:
        value = str(data['chaptersMode'] or '').strip().lower()
        if value not in ('auto', 'generate', 'off'):
            return 'chaptersMode must be auto, generate, or off', 400
    for payload_key, (_key, allowed) in ENUM_SETTING_FIELDS.items():
        if payload_key in data:
            value = str(data[payload_key] or '').strip().lower()
            if value not in allowed:
                return f'{payload_key} must be one of: {", ".join(allowed)}', 400
    if 'skipSecondPass' in data and not isinstance(data['skipSecondPass'], bool):
        return 'skipSecondPass must be a boolean', 400
    if ('transcriptDifferentialEnabled' in data
            and not isinstance(data['transcriptDifferentialEnabled'], bool)):
        return 'transcriptDifferentialEnabled must be a boolean', 400
    if 'spliceVetoEnabled' in data and not isinstance(data['spliceVetoEnabled'], bool):
        return 'spliceVetoEnabled must be a boolean', 400
    for payload_key, _setting_key in LOCAL_PROCESSING_BOOL_FIELDS:
        if payload_key in data and not isinstance(data[payload_key], bool):
            return f'{payload_key} must be a boolean', 400
    if 'preciseCutEdges' in data and not isinstance(data['preciseCutEdges'], bool):
        return 'preciseCutEdges must be a boolean', 400
    for key in ('onlyExposeProcessedDefault', 'chaptersInNotes', 'reviewLinksInNotes',
                'processingSummaryInNotes', 'feedItunesBlock'):
        if key in data and not isinstance(data[key], bool):
            return f'{key} must be a boolean', 400
    if 'differentialFetchMode' in data:
        value = str(data['differentialFetchMode'] or '').strip().lower()
        if value not in ('auto', 'on', 'off'):
            return 'differentialFetchMode must be auto, on, or off', 400
    if 'adAddressingMode' in data:
        value = str(data['adAddressingMode'] or '').strip().lower()
        if value not in ('timestamps', 'segment_ids', 'random'):
            return 'adAddressingMode must be "timestamps", "segment_ids", or "random"', 400
    if 'maxFeedEpisodes' in data:
        try:
            maximum = int(data['maxFeedEpisodes'])
        except (TypeError, ValueError):
            return 'maxFeedEpisodes must be an integer', 400
        if maximum < 10 or maximum > 500:
            return 'maxFeedEpisodes must be between 10 and 500', 400
    if ('artworkBadgePosition' in data
            and data['artworkBadgePosition'] not in BADGE_POSITIONS):
        return f'artworkBadgePosition must be one of: {", ".join(BADGE_POSITIONS)}', 400
    if 'lowAdYieldAction' in data and data['lowAdYieldAction'] not in LOW_AD_YIELD_ACTIONS:
        return f'lowAdYieldAction must be one of: {", ".join(LOW_AD_YIELD_ACTIONS)}', 400
    if 'episodeLogRetentionDays' in data:
        days = data['episodeLogRetentionDays']
        if (not isinstance(days, int) or isinstance(days, bool)
                or days < EPISODE_LOG_RETENTION_DAYS_MIN
                or days > EPISODE_LOG_RETENTION_DAYS_MAX):
            return (
                'episodeLogRetentionDays must be an integer between '
                f'{EPISODE_LOG_RETENTION_DAYS_MIN} and {EPISODE_LOG_RETENTION_DAYS_MAX}', 400)
    if ('episodeLogLevel' in data
            and data['episodeLogLevel'] not in EPISODE_LOG_LEVELS):
        return f'episodeLogLevel must be one of: {", ".join(EPISODE_LOG_LEVELS)}', 400
    if 'feedAuthEnabled' in data and not isinstance(data['feedAuthEnabled'], bool):
        return 'feedAuthEnabled must be a boolean', 400
    for key in ('downloadHistoryEnabled', 'downloadGeoLookupEnabled',
                'allowPublicProcessing'):
        if key in data and not isinstance(data[key], bool):
            return f'{key} must be a boolean', 400
    if 'autoProcessMaxAgeHours' in data and not valid_auto_process_max_age(data['autoProcessMaxAgeHours']):
        return f'autoProcessMaxAgeHours {AUTO_PROCESS_MAX_AGE_ERROR}', 400
    if 'feedAddBackfillCount' in data and not valid_feed_add_backfill_count(data['feedAddBackfillCount']):
        return f'feedAddBackfillCount {FEED_ADD_BACKFILL_COUNT_ERROR}', 400
    if 'downloadHistoryRetentionDays' in data:
        days = data['downloadHistoryRetentionDays']
        if (not isinstance(days, int) or isinstance(days, bool)
                or days < DOWNLOAD_HISTORY_RETENTION_DAYS_MIN
                or days > DOWNLOAD_HISTORY_RETENTION_DAYS_MAX):
            return (
                'downloadHistoryRetentionDays must be an integer between '
                f'{DOWNLOAD_HISTORY_RETENTION_DAYS_MIN} and '
                f'{DOWNLOAD_HISTORY_RETENTION_DAYS_MAX}', 400)
    return None


# Stage models the rate-limit hold is scoped by; payload keys come from the
# registry so a renamed key cannot silently stop lifting holds.
_STAGE_MODEL_SETTINGS = (
    ('detection', 'claude_model'),
    ('review', 'review_model'),
    ('verification', 'verification_model'),
    ('chapters', 'chapters_model'),
)


def _changed_stage_models(db, data) -> list[str]:
    """Stages whose model this payload actually changes."""
    changed = []
    for stage, db_key in _STAGE_MODEL_SETTINGS:
        payload_key = SETTINGS_REGISTRY[db_key].payload_key
        if (payload_key in data
                and str(data[payload_key] or '') != (db.get_setting(db_key) or '')):
            changed.append(stage)
    return changed


def _stage_hold_target(db, stage: str) -> tuple[str | None, str]:
    """(provider_key, credential_slot) a stage's calls would hit right now."""
    slot = resolved_stage_slot(db, stage)
    if slot == SLOT_SECONDARY:
        return db.get_setting('secondary_provider'), SLOT_SECONDARY
    return db.get_setting('llm_provider') or get_effective_provider(), SLOT_PRIMARY


def _apply_prompt_fields(db, data):
    """Persist the prompt strings.

    An empty/whitespace prompt is never valid (the runtime falls back to the default), so
    clearing a field resets it rather than storing a blank row that renders as an
    unrecoverable empty textarea.
    """
    for payload_key, db_key, log_label in (
        ('systemPrompt', 'system_prompt', 'system prompt'),
        ('verificationPrompt', 'verification_prompt', 'verification prompt'),
        ('reviewPrompt', 'review_prompt', 'review prompt'),
        ('resurrectPrompt', 'resurrect_prompt', 'resurrect prompt'),
        ('chapterPrompt', 'chapter_prompt', 'chapter prompt'),
        ('patternCleanupPrompt', 'pattern_cleanup_prompt', 'pattern cleanup prompt'),
    ):
        if payload_key in data:
            if not str(data[payload_key] or '').strip():
                db.reset_setting(db_key)
                logger.info(f"Reset {log_label} to default (blank submitted)")
            else:
                db.set_setting(db_key, data[payload_key], is_default=False)
                logger.info(f"Updated {log_label}")
    # Per-pass overrides: empty is valid (means "no override for this pass"),
    # so store the value as-is rather than resetting to a default.
    for payload_key, db_key in (
        ('systemPromptOverride', 'system_prompt_override'),
        ('verificationPromptOverride', 'verification_prompt_override'),
        ('reviewPromptOverride', 'review_prompt_override'),
        ('resurrectPromptOverride', 'resurrect_prompt_override'),
        ('chapterPromptOverride', 'chapter_prompt_override'),
    ):
        if payload_key in data:
            db.set_setting(db_key, str(data[payload_key] or ''), is_default=False)
            logger.info(f"Updated {db_key}")
    return


def _apply_review_fields(db, data):
    """Persist the LLM-reviewer toggle, model, and boundary-shift clamp."""
    values, issue = _review_field_values(data)
    if issue is not None:
        return error_response(*issue)

    if 'enableAdReview' in data:
        value = 'true' if bool(data['enableAdReview']) else 'false'
        db.set_setting('enable_ad_review', value, is_default=False)
        logger.info(f"Updated enable_ad_review to: {value}")

    if 'reviewModel' in data:
        db.set_setting('review_model', data['reviewModel'], is_default=False)
        logger.info(f"Updated review_model to: {data['reviewModel']}")

    for db_key, value in values:
        db.set_setting(db_key, str(value), is_default=False)
        logger.info(f"Updated {db_key} to: {value}")

    return None


def _review_field_values(data):
    values = []
    if 'reviewProvider' in data:
        provider = data['reviewProvider']
        if provider in SYSTEMONE_PROVIDERS:
            return None, (SYSTEMONE_REVIEWER_ERROR, 400)
        valid = VALID_SLOTS + (SAME_AS_PASS,)
        if provider not in valid:
            return None, (f'reviewProvider must be one of: {", ".join(valid)}', 400)
        values.append(('review_provider', provider))
    if 'reviewMaxBoundaryShift' in data:
        try:
            shift = max(1, min(600, int(data['reviewMaxBoundaryShift'])))
        except (TypeError, ValueError):
            return None, ('reviewMaxBoundaryShift must be an integer', 400)
        values.append(('review_max_boundary_shift', shift))
    return values, None


def _validate_review_payload(data):
    _values, issue = _review_field_values(data)
    return issue


def _apply_model_fields(db, data):
    """Persist primary model selections; whisper change marks model for reload."""
    if 'claudeModel' in data:
        db.set_setting('claude_model', data['claudeModel'], is_default=False)
        logger.info(f"Updated Claude model to: {data['claudeModel']}")

    if 'verificationModel' in data:
        db.set_setting('verification_model', data['verificationModel'], is_default=False)
        logger.info(f"Updated verification model to: {data['verificationModel']}")

    if 'whisperModel' in data:
        db.set_setting('whisper_model', data['whisperModel'], is_default=False)
        logger.info(f"Updated Whisper model to: {data['whisperModel']}")
        common.after_commit(provider_phases._mark_whisper_for_reload)

    if 'chaptersModel' in data:
        db.set_setting('chapters_model', data['chaptersModel'], is_default=False)
        logger.info(f"Updated chapters model to: {data['chaptersModel']}")
    return


def _apply_model_pricing_fields(db, data):
    """Validate and merge per-model USD pricing overrides."""
    if 'modelPricingOverrides' not in data:
        return None
    patch, issue = _model_pricing_patch(data['modelPricingOverrides'])
    if issue is not None:
        return error_response(*issue)
    if patch:
        db.merge_model_pricing_overrides(patch)
        logger.info("Updated model pricing overrides for %d model(s)", len(patch))
    return None


def _model_pricing_patch(submitted):
    if not isinstance(submitted, Mapping):
        return None, ('modelPricingOverrides must be an object', 400)

    patch = {}
    for raw_model_id, rates in submitted.items():
        if not isinstance(raw_model_id, str) or not raw_model_id.strip():
            return None, ('model pricing override IDs must be non-empty strings', 400)
        model_id = raw_model_id.strip()
        if model_id in patch:
            return None, (f'modelPricingOverrides contains duplicate model ID {model_id}', 400)
        if rates is None:
            patch[model_id] = None
            continue
        if not isinstance(rates, Mapping):
            return None, (f'modelPricingOverrides.{model_id} must be an object or null', 400)
        if not PRICING_OVERRIDE_REQUIRED <= set(rates) <= (
                PRICING_OVERRIDE_REQUIRED | PRICING_OVERRIDE_OPTIONAL):
            return None, (
                f'modelPricingOverrides.{model_id} must contain inputCostPerMtok '
                'and outputCostPerMtok, and may contain cacheReadCostPerMtok', 400)

        parsed = {}
        for field in rates:
            value = rates[field]
            if value is None and field in PRICING_OVERRIDE_OPTIONAL:
                continue
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return None, (
                    f'modelPricingOverrides.{model_id}.{field} must be a '
                    'non-negative number', 400)
            value = float(value)
            if not math.isfinite(value) or value < 0:
                return None, (
                    f'modelPricingOverrides.{model_id}.{field} must be a '
                    'non-negative number', 400)
            parsed[field] = value
        patch[model_id] = parsed

    return patch, None


def _validate_model_pricing_payload(data):
    if 'modelPricingOverrides' not in data:
        return None
    _patch, issue = _model_pricing_patch(data['modelPricingOverrides'])
    return issue


def _apply_size_caps(db, data):
    """Persist the download/artwork/RSS size caps (env-backed, #491).
    Validates every field before writing any, so a 400 never leaves part persisted."""
    writes, issue = _size_cap_writes(data)
    if issue is not None:
        return error_response(*issue)
    for db_key, value in writes:
        db.set_setting(db_key, str(value), is_default=False)
        logger.info(f"Updated {db_key} to: {value}")


_SIZE_CAP_FIELDS = (
    ('maxArtworkBytes', 'max_artwork_bytes', MAX_ARTWORK_BYTES_MIN, MAX_ARTWORK_BYTES_MAX),
    ('maxRssBytes', 'max_rss_bytes', MAX_RSS_BYTES_MIN, None),
    ('maxAudioDownloadMb', 'max_audio_download_mb', MAX_AUDIO_DOWNLOAD_MB_MIN, None),
    ('localUploadMaxMb', 'local_upload_max_mb',
     LOCAL_UPLOAD_MAX_MB_MIN, LOCAL_UPLOAD_MAX_MB_MAX),
)

def _size_cap_writes(data):
    return common.int_range_writes(data, _SIZE_CAP_FIELDS)


_CONSTRAINED = tuple(
    (spec.payload_key, key, spec.constraint)
    for key, spec in SETTINGS_REGISTRY.items() if spec.constraint is not None and spec.payload_key)


def _constrained_writes(data):
    """Validated (setting key, stored string or None to reset) writes for constrained settings, or an issue."""
    writes = []
    for payload_key, db_key, constraint in _CONSTRAINED:
        if payload_key not in data:
            continue
        raw = data[payload_key]
        if raw is None and constraint.null_resets:
            writes.append((db_key, None))
            continue
        value, issue = constraint.payload_issue(payload_key, raw)
        if issue is not None:
            return None, (issue, 400)
        writes.append((db_key, str(value).lower() if isinstance(value, bool) else str(value)))
    return writes, None


def _apply_constrained_settings(db, data):
    """Persist the constrained settings; validates all before writing any."""
    writes, issue = _constrained_writes(data)
    if issue is not None:
        return error_response(*issue)
    for db_key, value in writes:
        if value is None:
            db.reset_setting(db_key)
        else:
            db.set_setting(db_key, value, is_default=False)
        logger.info(f"Updated {db_key} to: {value if value is not None else 'default'}")
    if writes:
        # The response's cookie expiry must use the new length, not the one read at request start.
        recheck_auth(db)


def _validate_constrained_payload(data):
    return _constrained_writes(data)[1]


def _validate_size_caps_payload(data):
    return _size_cap_writes(data)[1]


def _apply_user_agent_fields(db, data):
    """Persist the outbound User-Agent strings.
    Validates both before writing either, so a 400 never leaves half persisted; an empty string resets to default."""
    writes, log_download_query, issue = _user_agent_values(data)
    if issue is not None:
        return error_response(*issue)
    if log_download_query is not None:
        db.set_setting('log_download_query',
                       'true' if log_download_query else 'false', is_default=False)
        logger.info(f"Updated log_download_query: {log_download_query}")
    for db_key, value in writes:
        if value:
            db.set_setting(db_key, value, is_default=False)
            logger.info(f"Updated {db_key}")
        else:
            db.clear_setting(db_key)
            logger.info(f"Reset {db_key} to the default")
    if writes:
        common.after_commit(invalidate_user_agent_cache)


def _user_agent_values(data):
    fields = (
        ('downloadUserAgent', 'download_user_agent'),
        ('feedUserAgent', 'feed_user_agent'),
    )
    writes = []
    for payload_key, db_key in fields:
        if payload_key not in data:
            continue
        value = data[payload_key]
        if not isinstance(value, str):
            return None, None, (f'{payload_key} must be a string', 400)
        value = value.strip()
        if value and not validate_user_agent(value):
            return None, None, (
                f'{payload_key} must be printable ASCII on a single line, '
                f'at most {USER_AGENT_MAX_LENGTH} characters', 400)
        writes.append((db_key, value))
    log_download_query = None
    if 'logDownloadQuery' in data:
        if not isinstance(data['logDownloadQuery'], bool):
            return None, None, ('logDownloadQuery must be a boolean', 400)
        log_download_query = data['logDownloadQuery']
    return writes, log_download_query, None


def _validate_user_agent_payload(data):
    _writes, _log_query, issue = _user_agent_values(data)
    return issue


def _apply_processing_flags(db, data):
    """Persist boolean processing toggles and the maxFeedEpisodes clamp."""
    if 'autoProcessEnabled' in data:
        value = 'true' if data['autoProcessEnabled'] else 'false'
        db.set_setting('auto_process_enabled', value, is_default=False)
        logger.info(f"Updated auto-process to: {value}")

    if 'autoProcessMaxAgeHours' in data:
        db.set_setting('auto_process_max_age_hours',
                       str(data['autoProcessMaxAgeHours']), is_default=False)
        logger.info(f"Updated auto-process max age to {data['autoProcessMaxAgeHours']} hours")

    if 'feedAddBackfillCount' in data:
        db.set_setting('feed_add_backfill_count',
                       str(data['feedAddBackfillCount']), is_default=False)
        logger.info(f"Updated add-feed backfill count to {data['feedAddBackfillCount']}")

    if 'maxFeedEpisodes' in data:
        try:
            max_ep = int(data['maxFeedEpisodes'])
        except (TypeError, ValueError):
            return error_response('maxFeedEpisodes must be an integer', 400)
        if max_ep < 10 or max_ep > 500:
            return error_response('maxFeedEpisodes must be between 10 and 500', 400)
        db.set_setting('max_feed_episodes', str(max_ep), is_default=False)
        logger.info(f"Updated max feed episodes to: {max_ep}")

    if 'onlyExposeProcessedDefault' in data:
        value = 'true' if data['onlyExposeProcessedDefault'] else 'false'
        changed = db.get_setting_bool('only_expose_processed_default', False) != data['onlyExposeProcessedDefault']
        db.set_setting('only_expose_processed_default', value, is_default=False)
        if changed:
            # Inheriting feeds 304-skip the rebuild that would hide or show
            # unprocessed episodes; force the next refresh to fetch in full.
            common.after_commit(db.clear_all_podcast_etags)
        logger.info(f"Updated only-expose-processed default to: {value}")

    if 'requireManualApprovalDefault' in data:
        value = 'true' if data['requireManualApprovalDefault'] else 'false'
        db.set_setting('require_manual_approval_default', value, is_default=False)
        logger.info(f"Updated require-manual-approval default to: {value}")

    if 'whatsNewOnUpgrade' in data:
        value = 'true' if data['whatsNewOnUpgrade'] else 'false'
        db.set_setting('whats_new_on_upgrade', value, is_default=False)
        logger.info(f"Updated whats-new-on-upgrade to: {value}")

    if 'detectShowSegments' in data:
        value = 'true' if data['detectShowSegments'] else 'false'
        db.set_setting('detect_show_segments', value, is_default=False)
        logger.info(f"Updated detect-show-segments default to: {value}")

    if 'snipShortAsks' in data:
        if data['snipShortAsks'] is None:
            # null resets to the shipped default and marks it as such. The key is
            # not generally resettable, so write the default row directly.
            value = registry_default('snip_short_asks')
            db.set_setting('snip_short_asks', value, is_default=True)
        else:
            value = 'true' if data['snipShortAsks'] is True else 'false'
            db.set_setting('snip_short_asks', value, is_default=False)
        logger.info(f"Updated snip-short-asks default to: {value}")

    if 'holdForReview' in data:
        if data['holdForReview'] is None:
            value = registry_default('hold_for_review')
            db.set_setting('hold_for_review', value, is_default=True)
        else:
            value = 'true' if data['holdForReview'] is True else 'false'
            db.set_setting('hold_for_review', value, is_default=False)
        logger.info(f"Updated hold-for-review default to: {value}")

    if 'textRecurrenceHints' in data:
        value = 'true' if data['textRecurrenceHints'] else 'false'
        db.set_setting('text_recurrence_hints', value, is_default=False)
        logger.info(f"Updated text-recurrence-hints to: {value}")

    if 'adAddressingMode' in data:
        # Already validated (400 on reject) by the route before any phase
        # runs; this only persists, so it lands in the same phase order as
        # its sibling flags instead of ahead of the rest of the payload.
        value = str(data['adAddressingMode'] or '').strip().lower()
        db.set_setting('ad_addressing_mode', value, is_default=False)
        logger.info(f"Updated ad_addressing_mode to: {value}")

    for payload_key, db_key in (
        ('seedSponsorsDetection', 'seed_sponsors_detection'),
        ('seedSponsorsVerification', 'seed_sponsors_verification'),
        ('seedSponsorsReviewer', 'seed_sponsors_reviewer'),
        ('seedSponsorsResurrect', 'seed_sponsors_resurrect'),
    ):
        if payload_key in data:
            value = 'true' if data[payload_key] else 'false'
            db.set_setting(db_key, value, is_default=False)
            logger.info(f"Updated {db_key} to: {value}")

    if 'processNewEpisodesFirst' in data:
        value = 'true' if data['processNewEpisodesFirst'] else 'false'
        db.set_setting('process_new_episodes_first', value, is_default=False)
        logger.info(f"Updated process-new-episodes-first to: {value}")

    if 'allowPublicProcessing' in data:
        value = 'true' if data['allowPublicProcessing'] else 'false'
        db.set_setting('allow_public_processing', value, is_default=False)
        logger.info(f"Updated allow public processing to: {value}")

    if 'artworkWatermarkEnabled' in data:
        value = 'true' if data['artworkWatermarkEnabled'] else 'false'
        db.set_setting('artwork_watermark_enabled', value, is_default=False)
        # The badge state is part of the cover URL token, and a steady feed
        # 304-skips the re-render that would move it, so apps would keep
        # fetching the old image. Same reason as the feed-auth clear below.
        common.after_commit(db.clear_all_podcast_etags)
        logger.info(f"Updated artwork watermark to: {value}")

    if 'artworkBadgePosition' in data:
        if data['artworkBadgePosition'] not in BADGE_POSITIONS:
            return error_response(
                f'artworkBadgePosition must be one of: {", ".join(BADGE_POSITIONS)}', 400)
        db.set_setting('artwork_badge_position', data['artworkBadgePosition'],
                       is_default=False)
        common.after_commit(db.clear_all_podcast_etags)
        logger.info(f"Updated artwork badge position to: {data['artworkBadgePosition']}")

    if 'lowAdYieldAction' in data:
        if data['lowAdYieldAction'] not in LOW_AD_YIELD_ACTIONS:
            return error_response(
                f'lowAdYieldAction must be one of: {", ".join(LOW_AD_YIELD_ACTIONS)}', 400)
        db.set_setting('low_ad_yield_action', data['lowAdYieldAction'],
                       is_default=False)
        logger.info(f"Updated low-ad-yield action to: {data['lowAdYieldAction']}")

    if 'episodeLogRetentionDays' in data:
        days = data['episodeLogRetentionDays']
        if (not isinstance(days, int) or isinstance(days, bool)
                or days < EPISODE_LOG_RETENTION_DAYS_MIN
                or days > EPISODE_LOG_RETENTION_DAYS_MAX):
            return error_response(
                'episodeLogRetentionDays must be an integer between '
                f'{EPISODE_LOG_RETENTION_DAYS_MIN} and '
                f'{EPISODE_LOG_RETENTION_DAYS_MAX}', 400)
        db.set_setting('episode_log_retention_days', str(days), is_default=False)
        logger.info(f"Updated episode log retention to {days} days")

    if 'episodeLogLevel' in data:
        if data['episodeLogLevel'] not in EPISODE_LOG_LEVELS:
            return error_response(
                f'episodeLogLevel must be one of: {", ".join(EPISODE_LOG_LEVELS)}', 400)
        db.set_setting('episode_log_level', data['episodeLogLevel'],
                       is_default=False)
        logger.info(f"Updated episode log level to: {data['episodeLogLevel']}")

    if 'feedAuthEnabled' in data:
        enabled = data['feedAuthEnabled']
        # Strict type check: bool("false") is True, so a stringly-typed
        # disable request would ENABLE enforcement and lock out every
        # subscribed app. Too much blast radius for lenient coercion.
        if not isinstance(enabled, bool):
            return error_response('feedAuthEnabled must be a boolean', 400)
        if (not enabled and culvert_enabled(db)
                and db.get_setting_bool('feed_auth_enabled', False)):
            return coded_error_response(
                'Authenticated feeds cannot be turned off while Culvert is on. Turn Culvert off first.',
                409, 'feed_auth_required_by_culvert')
        common.apply_feed_auth_enabled(db, enabled)

    for payload_key, setting_key in (
            ('downloadHistoryEnabled', 'download_history_enabled'),
            ('downloadGeoLookupEnabled', 'download_geo_lookup_enabled')):
        if payload_key in data:
            was_geo_on = db.get_setting_bool(
                'download_geo_lookup_enabled', coerce_bool_setting(registry_default('download_geo_lookup_enabled')))
            db.set_setting(setting_key, 'true' if data[payload_key] else 'false',
                           is_default=False)
            logger.info(f"Updated {setting_key} to: {data[payload_key]}")
            if setting_key == 'download_geo_lookup_enabled' and data[payload_key] and not was_geo_on:
                # Deferred import: main_app imports api before main_app.background.
                from main_app.background import _start_geo_lookup
                common.after_commit(_start_geo_lookup)

    if 'downloadHistoryRetentionDays' in data:
        days = data['downloadHistoryRetentionDays']
        db.set_setting('download_history_retention_days', str(days), is_default=False)
        logger.info(f"Updated download history retention to {days} days")

    if 'vttTranscriptsEnabled' in data:
        value = 'true' if data['vttTranscriptsEnabled'] else 'false'
        db.set_setting('vtt_transcripts_enabled', value, is_default=False)
        logger.info(f"Updated VTT transcripts to: {value}")

    if 'chaptersEnabled' in data:
        value = 'true' if data['chaptersEnabled'] else 'false'
        db.set_setting('chapters_enabled', value, is_default=False)
        logger.info(f"Updated chapters generation to: {value}")

    if 'chaptersMode' in data:
        value = str(data['chaptersMode'] or '').strip().lower()
        if value not in ('auto', 'generate', 'off'):
            return error_response('chaptersMode must be auto, generate, or off', 400)
        db.set_setting('chapters_mode', value,
                       is_default=value == registry_default('chapters_mode'))

    for payload_key, (setting_key, allowed) in ENUM_SETTING_FIELDS.items():
        if payload_key in data:
            value = str(data[payload_key] or '').strip().lower()
            if value not in allowed:
                return error_response(
                    f'{payload_key} must be one of: {", ".join(allowed)}', 400)
            db.set_setting(setting_key, value,
                           is_default=value == registry_default(setting_key))

    if 'skipSecondPass' in data:
        if not isinstance(data['skipSecondPass'], bool):
            return error_response('skipSecondPass must be a boolean', 400)
        db.set_setting('skip_second_pass',
                       'true' if data['skipSecondPass'] else 'false',
                       is_default=False)

    if 'transcriptDifferentialEnabled' in data:
        if not isinstance(data['transcriptDifferentialEnabled'], bool):
            return error_response('transcriptDifferentialEnabled must be a boolean', 400)
        db.set_setting('transcript_differential_enabled',
                       'true' if data['transcriptDifferentialEnabled'] else 'false',
                       is_default=False)

    if 'differentialFetchMode' in data:
        value = str(data['differentialFetchMode'] or '').strip().lower()
        if value not in ('auto', 'on', 'off'):
            return error_response('differentialFetchMode must be auto, on, or off', 400)
        db.set_setting('differential_fetch_mode', value, is_default=False)

    notes_changed = False
    for key, setting in (('chaptersInNotes', 'chapters_in_notes'),
                         ('reviewLinksInNotes', 'review_links_in_notes'),
                         ('processingSummaryInNotes', 'processing_summary_in_notes'),
                         ('feedItunesBlock', 'feed_itunes_block')):
        if key in data:
            value = 'true' if data[key] else 'false'
            notes_changed |= db.get_setting_bool(setting, registry_default(setting) == 'true') != bool(data[key])
            db.set_setting(setting, value, is_default=False)
            logger.info(f"Updated {setting} to: {value}")
    if notes_changed:
        # Re-render now (local feeds included); a scheduled refresh would 304-skip it.
        common.after_commit(_rebuild_served_feeds)

    if 'omitTemperature' in data:
        value = 'true' if data['omitTemperature'] else 'false'
        db.set_setting('omit_temperature', value, is_default=False)
        logger.info(f"Updated omit_temperature to: {value}")

    if 'preciseCutEdges' in data:
        value = 'true' if data['preciseCutEdges'] else 'false'
        db.set_setting('precise_cut_edges', value, is_default=False)
        logger.info(f"Updated precise_cut_edges to: {value}")

    if 'llmJsonSchemaEnabled' in data:
        value = 'true' if data['llmJsonSchemaEnabled'] else 'false'
        db.set_setting('llm_json_schema_enabled', value, is_default=False)
        # The opt-in changed, so both slots need fresh probe answers.
        provider_phases._clear_format_probes(db)
        logger.info(f"Updated llm_json_schema_enabled to: {value}")
    return None


def _apply_queue_boost_fields(db, data):
    """Persist queue boost sizes. Manual should stay above bulk or backlog
    work outranks user requests again; that relationship is the operator's
    call, so it is documented, not enforced."""
    writes, issue = _queue_boost_writes(data)
    if issue is not None:
        return error_response(*issue)
    for db_key, value in writes:
        db.set_setting(db_key, str(value), is_default=False)
        logger.info(f"Updated {db_key} to: {value}")
    return None


def _queue_boost_writes(data):
    writes = []
    for json_key, db_key in (
        ('queueManualBoost', 'queue_manual_boost'),
        ('queueFreshBoost', 'queue_fresh_boost'),
        ('queueBulkBoost', 'queue_bulk_boost'),
    ):
        if json_key in data:
            try:
                value = int(data[json_key])
            except (TypeError, ValueError):
                return None, (f'{json_key} must be an integer', 400)
            if value < 0 or value > 100:
                return None, (f'{json_key} must be between 0 and 100', 400)
            writes.append((db_key, value))
    return writes, None


def _validate_queue_boost_payload(data):
    _writes, issue = _queue_boost_writes(data)
    return issue


def _apply_feed_refresh_fields(db, data):
    """Persist the RSS refresh interval and the dormant-feed threshold."""
    value, issue = _rss_refresh_minutes(data)
    if issue is not None:
        return error_response(*issue)
    if value is not None:
        db.set_setting('rss_refresh_interval_minutes', str(value), is_default=False)
        logger.info(f"Updated RSS refresh interval to: {value} minutes")

    if 'dormantFeedDays' in data:
        days = data['dormantFeedDays']
        db.set_setting('dormant_feed_days', str(days), is_default=False)
        logger.info(f"Updated dormant feed threshold to: {days} days")

    if 'adaptiveRefreshEnabled' in data:
        value = 'true' if data['adaptiveRefreshEnabled'] else 'false'
        db.set_setting('adaptive_refresh_enabled', value, is_default=False)
        logger.info(f"Updated adaptive refresh to: {value}")

    if 'adaptiveRefreshMaxMinutes' in data:
        db.set_setting('adaptive_refresh_max_minutes', str(int(data['adaptiveRefreshMaxMinutes'])),
                       is_default=False)
        logger.info(f"Updated adaptive refresh maximum to: {int(data['adaptiveRefreshMaxMinutes'])} minutes")

    if _SCHEDULE_PAYLOAD_KEYS.intersection(data):
        adaptive, max_seconds, floor_seconds = resolve_adaptive_refresh(db)
        clamped = db.clamp_next_refresh_at(
            max_seconds if adaptive else floor_seconds, floor_seconds, 'max' if adaptive else 'fixed')
        if clamped:
            logger.info(f"Pulled {clamped} feed refresh time(s) in to the new interval")

    if 'podpingEnabled' in data:
        value = 'true' if data['podpingEnabled'] else 'false'
        db.set_setting('podping_enabled', value, is_default=False)
        logger.info(f"Updated podping listener to: {value}")
    return None


_SCHEDULE_PAYLOAD_KEYS = frozenset(
    ('rssRefreshIntervalMinutes', 'adaptiveRefreshEnabled', 'adaptiveRefreshMaxMinutes'))
_RSS_REFRESH_FIELD = (
    ('rssRefreshIntervalMinutes', 'rss_refresh_interval_minutes',
     RSS_REFRESH_MINUTES_MIN, RSS_REFRESH_MINUTES_MAX),)
_DORMANT_FIELD = (
    ('dormantFeedDays', 'dormant_feed_days', DORMANT_FEED_DAYS_MIN, DORMANT_FEED_DAYS_MAX),)


def _rss_refresh_minutes(data):
    writes, issue = common.int_range_writes(data, _RSS_REFRESH_FIELD)
    return (writes[0][1] if writes else None), issue


def _validate_adaptive_refresh_payload(db, data):
    minutes, _issue = _rss_refresh_minutes(data)
    floor_minutes = minutes or resolve_refresh_floor_seconds(db) // 60
    if 'adaptiveRefreshEnabled' in data and not isinstance(data['adaptiveRefreshEnabled'], bool):
        return 'adaptiveRefreshEnabled must be a boolean', 400
    return common.int_range_writes(
        data, (('adaptiveRefreshMaxMinutes', 'adaptive_refresh_max_minutes',
                floor_minutes, RSS_REFRESH_MINUTES_MAX),), strict=True)[1]


def _validate_rss_refresh_payload(data):
    _minutes, issue = _rss_refresh_minutes(data)
    if issue is not None:
        return issue
    return common.int_range_writes(data, _DORMANT_FIELD, strict=True)[1]


def _apply_segment_category_actions(db, data):
    """Merge a partial segmentCategoryActions map over the stored global map.

    Keys must be known segment categories and values known actions; the merged full map is
    persisted so later reads never fall back through a partial global row.
    """
    value, issue = _segment_category_actions_value(db, data)
    if issue is not None:
        return error_response(*issue)
    if value is not None:
        db.set_setting('segment_category_actions', value, is_default=False)
        logger.info(f"Updated segment category actions: {value}")
    return None


def _segment_category_actions_value(db, data):
    if 'segmentCategoryActions' not in data:
        return None, None
    value = data['segmentCategoryActions']
    if not isinstance(value, dict):
        return None, ('segmentCategoryActions must be an object', 400)
    for category, action in value.items():
        if category not in SEGMENT_CATEGORIES:
            return None, (f"segmentCategoryActions: unknown category '{category}'", 400)
        if action not in SEGMENT_ACTIONS:
            return None, (
                f"segmentCategoryActions: unknown action '{action}' for '{category}'", 400)
    merged = resolve_segment_category_actions_map(
        db.get_setting('segment_category_actions'))
    merged.update(value)
    return json.dumps(merged), None


def _apply_segment_override_actions(db, data):
    """Merge a partial segmentOverrideActions map over the stored global override rows.

    The retired daiDifferentialOverridesKeep field is accepted and sets the Inserted ads row:
    true to remove, false to 'category', and no change when the row already implies that value.
    An inserted_ad key in segmentOverrideActions wins over it.
    """
    value, issue = _segment_override_actions_value(db, data)
    if issue is not None:
        return error_response(*issue)
    if value is not None:
        db.set_setting('segment_override_actions', value, is_default=False)
        logger.info(f"Updated segment override actions: {value}")
    return None


def _segment_override_actions_value(db, data):
    if 'segmentOverrideActions' not in data and 'daiDifferentialOverridesKeep' not in data:
        return None, None
    merged = resolve_segment_override_actions_map(db.get_setting('segment_override_actions'))
    changes = {}
    if 'daiDifferentialOverridesKeep' in data:
        keeps = coerce_bool_setting(data['daiDifferentialOverridesKeep'])
        # An echoed value must not flatten beep, mark or keep to remove.
        if keeps != legacy_switch_from_inserted_ad_row(merged['inserted_ad']):
            changes['inserted_ad'] = inserted_ad_row_for_legacy_switch(keeps)
    if 'segmentOverrideActions' in data:
        value = data['segmentOverrideActions']
        if not isinstance(value, dict):
            return None, ('segmentOverrideActions must be an object', 400)
        issue = segment_override_actions_error(value)
        if issue:
            return None, (f'segmentOverrideActions: {issue}', 400)
        changes.update(value)
    merged.update(changes)
    return json.dumps(merged), None


def _validate_segment_actions_payload(db, data):
    _value, issue = _segment_category_actions_value(db, data)
    if issue is None:
        _value, issue = _segment_override_actions_value(db, data)
    return issue


def _translate_ad_chapter_compat(db, data):
    """Translate adChaptersEnabled/adChapterCategories into segment_category_actions
    (spec 1.4). (new_map_or_None, error); None means neither field was present."""
    if 'adChaptersEnabled' not in data and 'adChapterCategories' not in data:
        return None, None

    merged = resolve_segment_category_actions_map(db.get_setting('segment_category_actions'))
    changes, error = apply_ad_chapter_compat(merged, data)
    if error:
        return None, error
    merged.update(changes)
    return merged, None


def _ad_chapter_values(db, data):
    writes = []
    if 'adChaptersIncludeHeld' in data:
        writes.append(('ad_chapters_include_held',
                       'true' if coerce_bool_setting(data['adChaptersIncludeHeld']) else 'false'))

    for key, setting in (('adChapterTitleFormat', 'ad_chapter_title_format'),
                         ('adChapterHeldTitleFormat', 'ad_chapter_held_title_format'),
                         ('adChapterResumeTitle', 'ad_chapter_resume_title')):
        if key not in data:
            continue
        title = data[key]
        if not isinstance(title, str):
            return None, None, (f'{key} must be a string', 400)
        if not title.strip():
            writes.append((setting, ''))
            continue
        if setting != 'ad_chapter_resume_title' and not valid_ad_chapter_title_format(title):
            return None, None, (
                f'{key} must be text using only the {{label}} and {{category}} placeholders', 400)
        writes.append((setting, title.strip()))

    if 'adChapterMinConfidence' in data:
        value = data['adChapterMinConfidence']
        if not SETTINGS_REGISTRY['ad_chapter_min_confidence'].validator(str(value)):
            return None, None, ('adChapterMinConfidence must be between 0 and 1', 400)
        writes.append(('ad_chapter_min_confidence', str(float(value))))

    actions, message = _translate_ad_chapter_compat(db, data)
    if message:
        return None, None, (message, 400)
    if actions is not None:
        writes.append(('segment_category_actions', json.dumps(actions)))
    return writes, actions, None


def _validate_ad_chapter_payload(db, data):
    _writes, _actions, issue = _ad_chapter_values(db, data)
    return issue


def _apply_ad_chapter_fields(db, data):
    """Persist validated ad chapter settings and compatibility fields."""
    writes, actions, issue = _ad_chapter_values(db, data)
    if issue is not None:
        return error_response(*issue)
    for setting, value in writes:
        if value == '':
            db.clear_setting(setting)
            logger.info(f"Reset {setting} to the default")
        else:
            db.set_setting(setting, value, is_default=False)
    if actions is not None:
        logger.info(f"Updated segment category actions via ad chapter compatibility fields: {actions}")
    return None


def _apply_community_sync_categories(db, data):
    """Persist the global community-sync per-category accept list."""
    if 'communitySyncCategories' in data:
        categories, err = common.validate_community_sync_categories(data['communitySyncCategories'])
        if err is not None:
            return error_response(err, 400)
        community_consent.save_categories(db, categories)
        logger.info(f"Updated community sync categories: {categories}")
    return None


def _validate_community_sync_payload(data):
    if 'communitySyncCategories' not in data:
        return None
    _categories, message = common.validate_community_sync_categories(data['communitySyncCategories'])
    return (message, 400) if message is not None else None


JIT_AGENT_MAX_LEN = 200
JIT_AGENT_MAX_COUNT = 50


def validate_jit_blocked_user_agents(value):
    """Return (patterns, error). Entries are trimmed; blanks are dropped."""
    if not isinstance(value, list):
        return None, 'jitBlockedUserAgents must be a list'
    cleaned = []
    for entry in value:
        if not isinstance(entry, str):
            return None, 'jitBlockedUserAgents entries must be strings'
        trimmed = entry.strip()
        if not trimmed:
            continue
        if len(trimmed) > JIT_AGENT_MAX_LEN:
            return None, f'jitBlockedUserAgents entries must be 1-{JIT_AGENT_MAX_LEN} characters'
        cleaned.append(trimmed)
    if len(cleaned) > JIT_AGENT_MAX_COUNT:
        return None, f'jitBlockedUserAgents must have at most {JIT_AGENT_MAX_COUNT} patterns'
    return cleaned, None


def _apply_jit_blocked_user_agents(db, data):
    """Persist the agents barred from triggering just-in-time processing."""
    if 'jitBlockedUserAgents' in data:
        patterns, err = validate_jit_blocked_user_agents(data['jitBlockedUserAgents'])
        if err is not None:
            return error_response(err, 400)
        db.set_setting('jit_blocked_user_agents', json.dumps(patterns), is_default=False)
        logger.info(f"Updated JIT-blocked user agents: {patterns}")
    return None


def _validate_jit_blocked_user_agents_payload(data):
    if 'jitBlockedUserAgents' not in data:
        return None
    _patterns, message = validate_jit_blocked_user_agents(data['jitBlockedUserAgents'])
    return (message, 400) if message is not None else None


def _apply_min_cut_confidence(db, data):
    """Clamp min_cut_confidence to [0.50, 0.95]."""
    value, issue = _min_cut_confidence_value(data)
    if issue is not None:
        return error_response(*issue)
    if value is not None:
        db.set_setting('min_cut_confidence', str(value), is_default=False)
        logger.info(f"Updated min cut confidence to: {value}")
    return None


def _min_cut_confidence_value(data):
    if 'minCutConfidence' not in data:
        return None, None
    try:
        raw = float(data['minCutConfidence'])
    except (TypeError, ValueError):
        return None, ('minCutConfidence must be a number', 400)
    if not math.isfinite(raw):
        return None, ('minCutConfidence must be a finite number', 400)
    return max(0.50, min(0.95, raw)), None


def _apply_audio_fields(db, data):
    """Persist validated audio output settings."""
    writes, issue = _audio_field_writes(data)
    if issue is not None:
        return error_response(*issue)
    for db_key, value in writes:
        if value is None:
            db.reset_setting(db_key)
        else:
            db.set_setting(db_key, str(value), is_default=False)
        logger.info(f"Updated {db_key} to: {value}")
    if any(db_key in ('stream_slots', 'stream_jit_enabled') for db_key, _ in writes):
        streaming_jit.release_unrunnable_streams(db)
    return None


def _audio_field_writes(data):
    writes = []
    for payload_key, db_key in (
            ('audioReplacementSoundEnabled', 'audio_replacement_sound_enabled'),
            ('audioMp3StreamCopyEnabled', 'audio_mp3_stream_copy_enabled'),
            ('episodeStreamPlayerEnabled', 'episode_stream_player_enabled'),
            ('streamJitEnabled', 'stream_jit_enabled'),
            ('streamFollowupEnabled', 'stream_followup_enabled')):
        if payload_key in data:
            value = data[payload_key]
            if value is not None and not isinstance(value, bool):
                return None, (f'{payload_key} must be boolean or null', 400)
            writes.append((db_key, None if value is None else str(value).lower()))
    if 'audioBitrate' in data:
        val = str(data['audioBitrate']).strip()
        if val not in ALLOWED_AUDIO_BITRATES:
            return None, (
                f'audioBitrate must be one of: {", ".join(ALLOWED_AUDIO_BITRATES)}', 400)
        writes.append(('audio_bitrate', val))
    if 'streamBitrate' in data:
        val = str(data['streamBitrate']).strip()
        if val not in STREAM_BITRATES:
            return None, (
                f'streamBitrate must be one of: {", ".join(STREAM_BITRATES)}', 400)
        writes.append(('stream_bitrate', val))
    if 'streamFirstChunkSeconds' in data:
        try:
            val = int(data['streamFirstChunkSeconds'])
        except (TypeError, ValueError):
            return None, ('streamFirstChunkSeconds must be an integer', 400)
        if not 0 <= val <= 600:
            return None, ('streamFirstChunkSeconds must be between 0 and 600', 400)
        writes.append(('stream_first_chunk_seconds', val))
    if 'streamChunkSeconds' in data:
        try:
            val = int(data['streamChunkSeconds'])
        except (TypeError, ValueError):
            return None, ('streamChunkSeconds must be an integer', 400)
        low, high = STREAM_CHUNK_SECONDS_RANGE
        if not low <= val <= high:
            return None, (f'streamChunkSeconds must be between {low} and {high}', 400)
        writes.append(('stream_chunk_seconds', val))
    if 'streamSlots' in data:
        try:
            val = int(data['streamSlots'])
        except (TypeError, ValueError):
            return None, ('streamSlots must be an integer', 400)
        low, high = STREAM_SLOTS_RANGE
        if not low <= val <= high:
            return None, (f'streamSlots must be between {low} and {high}', 400)
        writes.append(('stream_slots', val))
    if 'streamHoldsPerWorker' in data:
        try:
            val = int(data['streamHoldsPerWorker'])
        except (TypeError, ValueError):
            return None, ('streamHoldsPerWorker must be an integer', 400)
        low, high = STREAM_HOLDS_PER_WORKER_RANGE
        if not low <= val <= high:
            return None, (f'streamHoldsPerWorker must be between {low} and {high}', 400)
        writes.append(('stream_holds_per_worker', val))

    if 'audioEncoderCompressionLevel' in data:
        val = str(data['audioEncoderCompressionLevel']).strip()
        if val not in ALLOWED_AUDIO_ENCODER_COMPRESSION_LEVELS:
            return None, (
                f'audioEncoderCompressionLevel must be one of: '
                f'{", ".join(ALLOWED_AUDIO_ENCODER_COMPRESSION_LEVELS)}', 400)
        writes.append(('audio_encoder_compression_level', val))

    if 'audioNormalizeEnabled' in data:
        value = 'true' if data['audioNormalizeEnabled'] else 'false'
        writes.append(('audio_normalize_enabled', value))

    if 'audioNormalizeIntensity' in data:
        # Derive the allowed set from the presets themselves so the validator
        # can never drift from what AudioProcessor actually supports.
        valid_intensities = set(NORMALIZE_PRESETS.keys())
        if data['audioNormalizeIntensity'] not in valid_intensities:
            return None, (
                f'audioNormalizeIntensity must be one of: {", ".join(sorted(valid_intensities))}', 400)
        writes.append(('audio_normalize_intensity', data['audioNormalizeIntensity']))

    for payload_key, db_key, lo, hi in (
        ('adDetectionParallelWindows', 'ad_detection_parallel_windows',
         AD_DETECTION_PARALLEL_WINDOWS_MIN, AD_DETECTION_PARALLEL_WINDOWS_MAX),
        ('adReviewerParallelAds', 'ad_reviewer_parallel_ads',
         AD_REVIEWER_PARALLEL_ADS_MIN, AD_REVIEWER_PARALLEL_ADS_MAX),
    ):
        if payload_key not in data:
            continue
        try:
            n = int(data[payload_key])
        except (ValueError, TypeError):
            return None, (f'{payload_key} must be an integer', 400)
        if not (lo <= n <= hi):
            return None, (f'{payload_key} must be between {lo} and {hi}', 400)
        writes.append((db_key, n))
    return writes, None


def _validate_audio_payload(data):
    _writes, issue = _audio_field_writes(data)
    return issue


def _transcribe_chunk_values(db, data):
    parsed = {}
    for field_name, db_key, minimum, maximum in (
        ('transcribeMaxChunkSeconds', 'transcribe_max_chunk_seconds', 1, 7200),
        ('transcribeConcurrentChunks', 'transcribe_concurrent_chunks', 1, 32),
        ('transcribeChunkOverlapSeconds', 'transcribe_chunk_overlap_seconds', 1, 600),
        ('whisperApiTimeoutSeconds', 'whisper_api_timeout_seconds',
         WHISPER_API_TIMEOUT_MIN, WHISPER_API_TIMEOUT_MAX),
        ('localModelIdleUnloadSeconds', 'local_model_idle_unload_seconds',
         LOCAL_MODEL_IDLE_UNLOAD_SECONDS_MIN, LOCAL_MODEL_IDLE_UNLOAD_SECONDS_MAX),
        ('whisperPoolMaxRequests', 'whisper_pool_max_requests',
         *WHISPER_POOL_MAX_REQUESTS_RANGE),
        ('whisperPoolMaxEpisodes', 'whisper_pool_max_episodes',
         *WHISPER_POOL_MAX_EPISODES_RANGE),
    ):
        if field_name not in data:
            continue
        try:
            value = int(data[field_name])
        except (TypeError, ValueError):
            return None, None, ('must be an integer', field_name, 400)
        if not minimum <= value <= maximum:
            return None, None, (
                f'must be between {minimum} and {maximum}', field_name, 400)
        parsed[db_key] = value

    pool_enabled = None
    if 'whisperPoolEnabled' in data:
        if not isinstance(data['whisperPoolEnabled'], bool):
            return None, None, ('must be a boolean', 'whisperPoolEnabled', 400)
        pool_enabled = data['whisperPoolEnabled']

    if parsed:
        def effective(db_key, fallback):
            if db_key in parsed:
                return parsed[db_key]
            stored = db.get_setting(db_key)
            try:
                return int(stored) if stored else fallback
            except (ValueError, TypeError):
                return fallback

        if effective('transcribe_chunk_overlap_seconds', 30) >= effective(
                'transcribe_max_chunk_seconds', 600):
            return None, None, (
                'must be less than transcribeMaxChunkSeconds',
                'transcribeChunkOverlapSeconds', 400)
    pool_touched = ('whisperPoolEnabled' in data
                    or 'whisper_pool_max_requests' in parsed
                    or 'whisper_pool_max_episodes' in parsed)
    return parsed, (pool_enabled, pool_touched), None


def _validate_transcribe_chunk_payload(db, data):
    _values, _pool, issue = _transcribe_chunk_values(db, data)
    if issue is None:
        return None
    message, field, status = issue
    if field == 'transcribeChunkOverlapSeconds':
        return f'{field} {message}', status
    return f'{field} {message}', status


def _apply_transcribe_chunk_fields(db, data):
    """Persist validated chunk and transcription-pool settings."""
    parsed, pool, issue = _transcribe_chunk_values(db, data)
    if issue is not None:
        message, field, status = issue
        if field == 'transcribeChunkOverlapSeconds':
            message = f'{field} {message}'
        else:
            message = f'{field} {message}'
        return error_response(message, status)
    pool_enabled, pool_touched = pool
    if pool_enabled is not None:
        db.set_setting('whisper_pool_enabled', 'true' if pool_enabled else 'false', is_default=False)
        logger.info(f"Updated whisper_pool_enabled to: {pool_enabled}")
    for db_key, value in parsed.items():
        db.set_setting(db_key, str(value), is_default=False)
        logger.info(f"Updated {db_key} to: {value}")
    if pool_touched:
        common.after_commit(provider_phases._refresh_whisper_pool)
    return None


def _validate_snip_short_asks_payload(data):
    # Same contract as the per-feed PATCH (api.feeds._normalize_cue_bool_override).
    if 'snipShortAsks' in data and data['snipShortAsks'] is not None \
            and not isinstance(data['snipShortAsks'], bool):
        return 'snipShortAsks must be true, false, or null', 400
    return None


def _validate_hold_for_review_payload(data):
    if 'holdForReview' in data and data['holdForReview'] is not None \
            and not isinstance(data['holdForReview'], bool):
        return 'holdForReview must be true, false, or null', 400
    return None


def validate_settings_payload(
        db, data, *, allow_inactive_tunables=False, prospective_feed_modes=None):
    """Return a payload validation issue without writes, network access, or Flask context."""
    for validate in (
        _validate_processing_defaults_payload,
        lambda payload: provider_phases._validate_failover_settings_payload(payload, db),
        provider_phases._validate_provider_payload,
        _validate_review_payload,
        provider_phases._validate_provider_routing_payload,
        _validate_model_pricing_payload,
        _validate_size_caps_payload,
        _validate_constrained_payload,
        provider_phases._validate_provider_rate_limit_payload,
        _validate_queue_boost_payload,
        _validate_rss_refresh_payload,
        lambda payload: _validate_adaptive_refresh_payload(db, payload),
        _validate_audio_payload,
        _validate_user_agent_payload,
        _validate_podcast_search_provider_payload,
        _validate_snip_short_asks_payload,
        _validate_hold_for_review_payload,
    ):
        issue = validate(data)
        if issue is not None:
            return issue
    issue = _validate_audio_cue_payload(db, data)
    if issue is not None:
        return issue
    issue = _validate_transcribe_chunk_payload(db, data)
    if issue is not None:
        return issue
    issue = _validate_max_ad_duration_payload(db, data)
    if issue is not None:
        return issue
    _value, issue = _max_llm_window_ad_value(data)
    if issue is not None:
        return issue
    _value, issue = _max_uncorroborated_cut_share_value(data)
    if issue is not None:
        return issue
    issue = _validate_detection_tuning_payload(db, data)
    if issue is not None:
        return issue
    _value, issue = _opening_exclusion_value(data)
    if issue is not None:
        return issue
    _value, issue = _ad_merge_value(data)
    if issue is not None:
        return issue
    _value, issue = _min_cut_confidence_value(data)
    if issue is not None:
        return issue
    issue = _validate_vad_gap_payload(data)
    if issue is not None:
        return issue
    for issue in (_validate_tail_window_payload(db, data), _validate_whisper_device_payload(data)):
        if issue is not None:
            return issue
    for validate in (
        lambda payload: _validate_segment_actions_payload(db, payload),
        _validate_community_sync_payload,
        _validate_jit_blocked_user_agents_payload,
    ):
        issue = validate(data)
        if issue is not None:
            return issue
    issue = _validate_ad_chapter_payload(db, data)
    if issue is not None:
        return issue
    issue = systemone_phases._validate_systemone_phase_enables(db, data, prospective_feed_modes)
    if issue is not None:
        return issue
    issue = systemone_phases._validate_systemone_tunables_payload(db, data)
    if issue is not None:
        return issue
    issue = _validate_stage_tunables_payload(
        db, data, allow_inactive_tunables=allow_inactive_tunables)
    if issue is not None:
        return issue
    return None


def _apply_vad_gap_fields(db, data):
    """Persist VAD gap-detection toggle plus the three positive-float thresholds."""
    writes, issue = _vad_gap_writes(data)
    if issue is not None:
        return error_response(*issue)
    if 'vadGapDetectionEnabled' in data:
        enabled = coerce_bool_setting(data['vadGapDetectionEnabled'])
        db.set_setting('vad_gap_detection_enabled', 'true' if enabled else 'false', is_default=False)
        logger.info(f"Updated vad_gap_detection_enabled to: {enabled}")
    if 'vadGapCutSpeechlessAdjacent' in data:
        cut = data['vadGapCutSpeechlessAdjacent']
        db.set_setting('vad_gap_cut_speechless_adjacent', 'true' if cut else 'false', is_default=False)
        logger.info(f"Updated vad_gap_cut_speechless_adjacent to: {cut}")
    for db_key, value in writes:
        db.set_setting(db_key, str(value), is_default=False)
        logger.info(f"Updated {db_key} to: {value}")
    return None


def _vad_gap_writes(data):
    writes = []
    for field_name, db_key in (
        ('vadGapStartMinSeconds', 'vad_gap_start_min_seconds'),
        ('vadGapMidMinSeconds', 'vad_gap_mid_min_seconds'),
        ('vadGapTailMinSeconds', 'vad_gap_tail_min_seconds'),
    ):
        if field_name not in data:
            continue
        try:
            value = float(data[field_name])
        except (TypeError, ValueError):
            return None, (f'{field_name} must be a positive number', 400)
        if not math.isfinite(value) or value <= 0:
            return None, (f'{field_name} must be a positive number', 400)
        writes.append((db_key, value))
    return writes, None


def _validate_tail_window_payload(db, data):
    """Min must not exceed max once the saved and submitted values are combined; ranges are checked by the constraints."""
    if 'tailRetranscribeMinSeconds' not in data and 'tailRetranscribeMaxSeconds' not in data:
        return None
    stored = resolve_tail_retranscribe_tunables(db)
    low = float(data.get('tailRetranscribeMinSeconds', stored['min_seconds']))
    high = float(data.get('tailRetranscribeMaxSeconds', stored['max_seconds']))
    if low > high:
        return 'tailRetranscribeMinSeconds must not exceed tailRetranscribeMaxSeconds', 400
    return None


def _validate_whisper_device_payload(data):
    if data.get('whisperDevice') == 'cuda' and not cuda_available():
        return 'whisperDevice cuda needs a CUDA GPU, and none is available to this container', 400
    return None


def _validate_vad_gap_payload(data):
    if 'vadGapCutSpeechlessAdjacent' in data and not isinstance(data['vadGapCutSpeechlessAdjacent'], bool):
        return 'vadGapCutSpeechlessAdjacent must be a boolean', 400
    _writes, issue = _vad_gap_writes(data)
    return issue


def _apply_opening_exclusion_fields(db, data):
    value, issue = _opening_exclusion_value(data)
    if issue is not None:
        return error_response(*issue)
    if value is None:
        return None
    db.set_setting('ad_detection_exclude_start_seconds', str(value), is_default=False)
    logger.info(f"Updated ad_detection_exclude_start_seconds to: {value}")
    return None


def _opening_exclusion_value(data):
    if 'adDetectionExcludeStartSeconds' not in data:
        return None, None
    try:
        value = float(data['adDetectionExcludeStartSeconds'])
    except (TypeError, ValueError):
        return None, ('adDetectionExcludeStartSeconds must be a number', 400)
    if not math.isfinite(value) or value < 0 or value > 600:
        return None, ('adDetectionExcludeStartSeconds must be between 0 and 600', 400)
    return value, None


def _apply_ad_merge_fields(db, data):
    """Persist the ad filler-gap merge threshold (#458)."""
    value, issue = _ad_merge_value(data)
    if issue is not None:
        return error_response(*issue)
    if value is None:
        return None
    db.set_setting('min_content_between_ads_seconds', str(value), is_default=False)
    logger.info(f"Updated min_content_between_ads_seconds to: {value}")
    return None


def _ad_merge_value(data):
    if 'minContentBetweenAdsSeconds' not in data:
        return None, None
    try:
        value = float(data['minContentBetweenAdsSeconds'])
    except (TypeError, ValueError):
        return None, ('minContentBetweenAdsSeconds must be a number', 400)
    if not math.isfinite(value) or value < 0 or value > 60:
        return None, ('minContentBetweenAdsSeconds must be between 0 and 60', 400)
    return value, None


def _max_ad_duration_values(db, data):
    writes = []
    values = {}
    if not any(key in data for key in (
            'maxAdDurationSeconds', 'maxAdDurationConfirmedSeconds')):
        return writes, None
    for payload_key, db_key, default in (
        ('maxAdDurationSeconds', 'max_ad_duration_seconds', MAX_AD_DURATION),
        ('maxAdDurationConfirmedSeconds', 'max_ad_duration_confirmed_seconds',
         MAX_AD_DURATION_CONFIRMED),
    ):
        if payload_key not in data:
            values[payload_key] = db.get_setting_float(db_key, default)
            continue
        try:
            value = float(data[payload_key])
        except (TypeError, ValueError):
            return None, (f'{payload_key} must be a number', 400)
        if not math.isfinite(value) or value < 30.0 or value > 3600.0:
            return None, (f'{payload_key} must be between 30 and 3600', 400)
        values[payload_key] = value
        writes.append((db_key, value))
    if values['maxAdDurationSeconds'] > values['maxAdDurationConfirmedSeconds']:
        return None, (
            'maxAdDurationSeconds cannot exceed maxAdDurationConfirmedSeconds', 400)
    return writes, None


def _max_llm_window_ad_value(data):
    if 'maxLlmWindowAdSeconds' not in data:
        return None, None
    try:
        value = float(data['maxLlmWindowAdSeconds'])
    except (TypeError, ValueError):
        return None, ('maxLlmWindowAdSeconds must be a number', 400)
    if not math.isfinite(value) or not MAX_LLM_WINDOW_AD_MIN <= value <= MAX_LLM_WINDOW_AD_MAX:
        return None, (f'maxLlmWindowAdSeconds must be between '
                      f'{MAX_LLM_WINDOW_AD_MIN} and {MAX_LLM_WINDOW_AD_MAX}', 400)
    return value, None


def _apply_max_llm_window_ad_field(db, data):
    value, issue = _max_llm_window_ad_value(data)
    if issue is not None:
        return error_response(*issue)
    if value is None:
        return None
    db.set_setting('max_llm_window_ad_seconds', str(value), is_default=False)
    logger.info(f"Updated max_llm_window_ad_seconds to: {value}")
    return None


def _max_uncorroborated_cut_share_value(data):
    if 'maxUncorroboratedCutShare' not in data:
        return None, None
    raw = data['maxUncorroboratedCutShare']
    if isinstance(raw, bool):
        return None, ('maxUncorroboratedCutShare must be a number', 400)
    return _float_in_range('maxUncorroboratedCutShare', raw, 0, MAX_UNCORROBORATED_CUT_SHARE_MAX)


def _apply_max_uncorroborated_cut_share_field(db, data):
    value, issue = _max_uncorroborated_cut_share_value(data)
    if issue is not None:
        return error_response(*issue)
    if value is None:
        return None
    db.set_setting('max_uncorroborated_cut_share', str(value), is_default=False)
    logger.info(f"Updated max_uncorroborated_cut_share to: {value}")
    return None


def _validate_max_ad_duration_payload(db, data):
    _writes, issue = _max_ad_duration_values(db, data)
    return issue


def _apply_max_ad_duration_fields(db, data):
    writes, issue = _max_ad_duration_values(db, data)
    if issue is not None:
        return error_response(*issue)
    for setting, value in writes:
        db.set_setting(setting, str(value), is_default=False)
        logger.info(f"Updated {setting} to: {value}")
    return None


def _float_in_range(field, raw, low, high):
    """(value, None) when raw is a finite float within [low, high], else (None, issue)."""
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None, (f'{field} must be a number', 400)
    if not math.isfinite(value) or value < low or value > high:
        return None, (f'{field} must be between {low} and {high}', 400)
    return value, None


def _apply_writes(db, result):
    """Persist (key, value) writes from a *_writes result, or return its error response."""
    writes, issue = result
    if issue is not None:
        return error_response(*issue)
    for db_key, value in writes:
        db.set_setting(db_key, value, is_default=False)
        logger.info(f"Updated {db_key} to: {value}")
    return None


def _audio_cue_writes(db, data):
    from config import AUDIO_CUE_FREQ_MIN_HZ, AUDIO_CUE_FREQ_MAX_HZ

    writes = []
    for payload_key, db_key in (
        ('audioCueDetectionEnabled', 'audio_cue_detection_enabled'),
        ('audioCueCreateFromPairs', 'audio_cue_create_from_pairs'),
        ('audioCueCutMatches', 'audio_cue_cut_matches'),
    ):
        if payload_key in data:
            enabled = coerce_bool_setting(data[payload_key])
            writes.append((db_key, 'true' if enabled else 'false'))

    parsed = {}
    for field_name, db_key, low, high in (
        ('audioCueFreqMinHz', 'audio_cue_freq_min_hz', 20.0, 20000.0),
        ('audioCueFreqMaxHz', 'audio_cue_freq_max_hz', 20.0, 20000.0),
        ('audioCueProminenceDb', 'audio_cue_prominence_db', 1.0, 40.0),
        ('audioCueMinConfidence', 'audio_cue_min_confidence', 0.0, 1.0),
        ('audioCueTemplateScore', 'audio_cue_template_score', 0.0, 0.99),
        ('audioCueFormantAttenDb', 'audio_cue_formant_atten_db', 0.0, 24.0),
        ('audioCueSnapConfidence', 'audio_cue_snap_confidence', 0.0, 1.0),
        ('audioCueSnapLeadSeconds', 'audio_cue_snap_lead_seconds', 0.5, 30.0),
        ('audioCueSnapLagSeconds', 'audio_cue_snap_lag_seconds', 0.5, 30.0),
        ('audioCueBlockReachSeconds', 'audio_cue_block_reach_seconds', 0.0, 600.0),
        ('audioCueCaptureMinSeconds', 'audio_cue_capture_min_seconds', 0.05, 10.0),
        ('audioCueCaptureMaxSeconds', 'audio_cue_capture_max_seconds', 0.05, 30.0),
        ('audioCueCaptureMaxIntroSeconds', 'audio_cue_capture_max_intro_seconds', 0.05, 120.0),
        ('audioCueCaptureMaxOutroSeconds', 'audio_cue_capture_max_outro_seconds', 0.05, 120.0),
        ('audioCuePairConfidence', 'audio_cue_pair_confidence', 0.0, 1.0),
        ('audioCuePairMinBreakSeconds', 'audio_cue_pair_min_break_seconds', 1.0, 600.0),
        ('audioCuePairMaxBreakSeconds', 'audio_cue_pair_max_break_seconds', 1.0, 3600.0),
        ('audioCuePairMaxBreakFraction', 'audio_cue_pair_max_break_fraction', 0.0, 1.0),
        ('audioCuePairOrientWindowSeconds', 'audio_cue_pair_orient_window_seconds', 0.0, 120.0),
        ('silenceSnapNoiseDb', 'silence_snap_noise_db', -90.0, -20.0),
        ('silenceSnapMinDurationSeconds', 'silence_snap_min_duration_seconds', 0.1, 5.0),
        ('silenceSnapMaxDistanceSeconds', 'silence_snap_max_distance_seconds', 0.25, 10.0),
    ):
        if field_name not in data:
            continue
        value, issue = _float_in_range(field_name, data[field_name], low, high)
        if issue is not None:
            return None, issue
        if field_name in ('audioCueFreqMinHz', 'audioCueFreqMaxHz'):
            if not value.is_integer():
                return None, (f'{field_name} must be an integer', 400)
            value = int(value)
        parsed[field_name] = value
        writes.append((db_key, str(value)))

    if 'audioCueFreqMinHz' in parsed or 'audioCueFreqMaxHz' in parsed:
        try:
            freq_min = parsed.get('audioCueFreqMinHz', float(
                db.get_setting('audio_cue_freq_min_hz') or AUDIO_CUE_FREQ_MIN_HZ))
            freq_max = parsed.get('audioCueFreqMaxHz', float(
                db.get_setting('audio_cue_freq_max_hz') or AUDIO_CUE_FREQ_MAX_HZ))
        except (TypeError, ValueError):
            return None, ('Stored audio cue frequency is invalid', 400)
        if freq_min >= freq_max:
            return None, ('audioCueFreqMinHz must be below audioCueFreqMaxHz', 400)
    return writes, None


def _validate_audio_cue_payload(db, data):
    return _audio_cue_writes(db, data)[1]


def _apply_audio_cue_fields(db, data):
    return _apply_writes(db, _audio_cue_writes(db, data))


def _detection_tuning_writes(db, data):
    writes = []
    if 'verificationMissAutocutMinConfidence' in data:
        try:
            value = float(data['verificationMissAutocutMinConfidence'])
        except (TypeError, ValueError):
            return None, ('verificationMissAutocutMinConfidence must be a number', 400)
        if not math.isfinite(value) or (value != 0 and not (0.5 <= value <= 1.0)):
            return None, (
                'verificationMissAutocutMinConfidence must be 0 or between 0.5 and 1.0', 400)
        writes.append(('verification_miss_autocut_min_confidence', str(value)))

    for field_name, db_key, low, high in (
        ('verificationMissHoldMinConfidence', 'verification_miss_hold_min_confidence', 0.0, 1.0),
        ('learningMinConfidence', 'learning_min_confidence', 0.5, 1.0),
        ('learningMinConfidenceLong', 'learning_min_confidence_long', 0.5, 1.0),
        ('differentialMeasuredCorrMax', 'differential_measured_corr_max', 0.0, 1.0),
        ('differentialHoldMinSeconds', 'differential_hold_min_seconds', 0.0, 120.0),
        ('heldWidenSeconds', 'held_widen_seconds', 0.0, HELD_WIDEN_MAX_SECONDS),
        ('cutEdgePauseDropDb', 'cut_edge_pause_drop_db', CUT_EDGE_PAUSE_DROP_DB_MIN, CUT_EDGE_PAUSE_DROP_DB_MAX),
        ('cutEdgeCrossfadeMs', 'cut_edge_crossfade_ms', CUT_EDGE_CROSSFADE_MS_MIN, CUT_EDGE_CROSSFADE_MS_MAX),
    ):
        if field_name not in data:
            continue
        value, issue = _float_in_range(field_name, data[field_name], low, high)
        if issue is not None:
            return None, issue
        writes.append((db_key, str(value)))

    bounds = {}
    for field_name, db_key, low, high in (
        ('learningMinPatternDuration', 'learning_min_pattern_duration', 1, 600),
        ('learningMaxPatternDuration', 'learning_max_pattern_duration', 1, 1800),
    ):
        if field_name not in data:
            continue
        try:
            seconds = int(data[field_name])
        except (TypeError, ValueError):
            return None, (f'{field_name} must be an integer', 400)
        if seconds < low or seconds > high:
            return None, (f'{field_name} must be between {low} and {high}', 400)
        bounds[db_key] = seconds
        writes.append((db_key, str(seconds)))

    if bounds:
        low = bounds.get('learning_min_pattern_duration')
        if low is None:
            low = db.get_setting_int(
                'learning_min_pattern_duration', int(registry_get_default('learning_min_pattern_duration')))
        high = bounds.get('learning_max_pattern_duration')
        if high is None:
            high = db.get_setting_int(
                'learning_max_pattern_duration', int(registry_get_default('learning_max_pattern_duration')))
        if low >= high:
            return None, (
                'learningMinPatternDuration must be below learningMaxPatternDuration', 400)
    return writes, None


def _validate_detection_tuning_payload(db, data):
    return _detection_tuning_writes(db, data)[1]


def _apply_detection_tuning_fields(db, data):
    return _apply_writes(db, _detection_tuning_writes(db, data))


def _apply_positional_prior_fields(db, data):
    """Persist the learned positional prior experiment toggle (#360)."""
    if 'positionalPriorEnabled' in data:
        enabled = coerce_bool_setting(data['positionalPriorEnabled'])
        db.set_setting('positional_prior_enabled', 'true' if enabled else 'false', is_default=False)
        logger.info(f"Updated positional_prior_enabled to: {enabled}")

    if 'spliceVetoEnabled' in data:
        enabled = coerce_bool_setting(data['spliceVetoEnabled'])
        db.set_setting('splice_veto_enabled', 'true' if enabled else 'false', is_default=False)
        logger.info(f"Updated splice_veto_enabled to: {enabled}")

    for payload_key, setting_key in LOCAL_PROCESSING_BOOL_FIELDS:
        if payload_key in data:
            db.set_setting(setting_key, 'true' if data[payload_key] else 'false', is_default=False)
            logger.info(f"Updated {setting_key} to: {data[payload_key]}")
    return


def _apply_podcast_index_fields(db, data):
    """Persist podcast search provider choice and PodcastIndex credentials."""
    if 'podcastSearchProvider' in data:
        provider = data['podcastSearchProvider']
        if provider not in PODCAST_SEARCH_PROVIDERS:
            return json_response(
                {'error': f'podcastSearchProvider must be one of: '
                          f'{", ".join(PODCAST_SEARCH_PROVIDERS)}'}, 400)
        db.set_setting('podcast_search_provider', provider, is_default=False)
        logger.info(f"Updated podcast search provider to: {provider}")

    if 'podcastIndexApiKey' in data:
        try:
            set_or_clear_secret(db, 'podcast_index_api_key', data['podcastIndexApiKey'])
        except SecretWriteRejected:
            return error_response('provider_crypto_unavailable', 409)
        logger.info("Updated Podcast Index API key")

    if 'podcastIndexApiSecret' in data:
        try:
            set_or_clear_secret(db, 'podcast_index_api_secret', data['podcastIndexApiSecret'])
        except SecretWriteRejected:
            return error_response('provider_crypto_unavailable', 409)
        logger.info("Updated Podcast Index API secret")
    return None


def _validate_podcast_search_provider_payload(data):
    if ('podcastSearchProvider' in data
            and data['podcastSearchProvider'] not in PODCAST_SEARCH_PROVIDERS):
        return (
            f'podcastSearchProvider must be one of: {", ".join(PODCAST_SEARCH_PROVIDERS)}', 400)
    return None


def _stage_tunable_values(db, data, *, allow_inactive_tunables=False):
    from config import (
        STAGE_TUNABLE_PAYLOAD_KEYS, STAGE_TUNABLE_RANGES,
        STAGE_TUNABLE_REASONING_LEVELS, get_stage_tunable,
    )

    settings = db.get_all_settings()

    def effective(payload_key, db_key):
        if payload_key in data:
            raw = data[payload_key]
            if raw is None or (isinstance(raw, str) and raw.strip() == ''):
                reset_settings = {key: value for key, value in settings.items()
                                  if key != db_key}
                return get_stage_tunable(db_key, settings=reset_settings)
            try:
                return int(raw)
            except (TypeError, ValueError):
                return None
        return get_stage_tunable(db_key, settings=settings)

    if 'windowSizeSeconds' in data or 'windowOverlapSeconds' in data:
        size = effective('windowSizeSeconds', 'window_size_seconds')
        overlap = effective('windowOverlapSeconds', 'window_overlap_seconds')
        if size is not None and overlap is not None and overlap >= size:
            return None, ('windowOverlapSeconds must be less than windowSizeSeconds', 400)

    chapter_keys = ('chapterTargetSeconds', 'chapterWindowSeconds',
                    'chapterMinDurationSeconds')
    if any(key in data for key in chapter_keys):
        target = effective('chapterTargetSeconds', 'chapter_target_seconds')
        window = effective('chapterWindowSeconds', 'chapter_window_seconds')
        minimum = effective('chapterMinDurationSeconds', 'chapter_min_duration_seconds')
        if target is not None and window is not None and target > window:
            return None, ('chapterTargetSeconds must not exceed chapterWindowSeconds', 400)
        if minimum is not None and target is not None and minimum > target:
            return None, ('chapterMinDurationSeconds must not exceed chapterTargetSeconds', 400)

    def coerce_int(raw):
        return int(raw)

    def coerce_float(raw):
        return float(raw)

    def coerce_level(raw):
        normalized = str(raw).strip().lower()
        if normalized not in STAGE_TUNABLE_REASONING_LEVELS:
            raise ValueError(
                f"must be one of: {', '.join(sorted(STAGE_TUNABLE_REASONING_LEVELS))}")
        return normalized

    kind_rules = {
        'float': (coerce_float, 'a number', None, True),
        'int': (coerce_int, 'an integer', None, True),
        'budget': (coerce_int, 'an integer', None, True),
        'level': (coerce_level, None, None, False),
        'ollama_ctx': (coerce_int, 'an integer', 'ollama', True),
    }
    provider = None
    normalized_values = {}
    for payload_key, db_key, kind in STAGE_TUNABLE_PAYLOAD_KEYS:
        if payload_key not in data:
            continue
        raw = data[payload_key]
        if raw is None or (isinstance(raw, str) and raw.strip() == ''):
            normalized_values[db_key] = None
            continue
        coerce, type_message, gate, check_range = kind_rules[kind]
        if gate is not None and not allow_inactive_tunables:
            if provider is None:
                provider = provider_phases._effective_provider_after_update(data, db)
            gated_error = None
            if gate == 'anthropic' and provider != 'anthropic':
                gated_error = f'{payload_key} is only valid when llmProvider is anthropic'
            elif gate == 'not_anthropic' and provider == 'anthropic':
                gated_error = f'{payload_key} is not valid when llmProvider is anthropic'
            elif gate == 'ollama' and provider != 'ollama':
                gated_error = f'{payload_key} is only valid when llmProvider is ollama'
            if gated_error:
                return None, (gated_error, 400)
        try:
            value = coerce(raw)
        except (TypeError, ValueError) as exc:
            message = f'{payload_key} must be {type_message}' if type_message else f'{payload_key} {exc}'
            return None, (message, 400)
        if check_range:
            low, high = STAGE_TUNABLE_RANGES[db_key]
            if not low <= value <= high:
                return None, (f'{payload_key} must be between {low} and {high}', 400)
        normalized_values[db_key] = value
    return normalized_values, None


def _validate_stage_tunables_payload(db, data, *, allow_inactive_tunables=False):
    _values, issue = _stage_tunable_values(
        db, data, allow_inactive_tunables=allow_inactive_tunables)
    return issue


def _apply_stage_tunables(db, data, *, allow_inactive_tunables=False):
    """Persist validated per-stage tunables."""
    values, issue = _stage_tunable_values(
        db, data, allow_inactive_tunables=allow_inactive_tunables)
    if issue is not None:
        return error_response(*issue)
    for db_key, value in values.items():
        if value is None:
            db.set_setting(db_key, '', is_default=True)
            logger.info(f"Cleared {db_key}")
        else:
            db.set_setting(db_key, str(value), is_default=False)
            logger.info(f"Updated {db_key} to: {value!r}")
    return None


@api.route('/settings/ad-detection/reset', methods=['POST'])
@log_request
def reset_ad_detection_settings():
    """Reset ad detection settings to defaults.

    The key list derives from SETTINGS_REGISTRY (entries flagged ``in_ad_reset``): prompts,
    models, whisper/VAD, audio-cue family, env-backed keys, the two provider secrets and all
    stage tunables.
    """
    db = get_database()

    for key in AD_RESET_SETTING_KEYS:
        db.reset_setting(key)
    db.clear_setting(_PRE_NONE_KEY)

    provider_phases._forget_endpoint_state(db)

    provider_phases._mark_whisper_for_reload()

    logger.info("Reset all settings to defaults")
    return json_response({'message': 'Settings reset to defaults'})
