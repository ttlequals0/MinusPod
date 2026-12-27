"""System routes: /health, /system/* endpoints."""
import datetime
import json
import logging
import os
import platform
import re
import sqlite3
import tempfile
import time
import uuid
from functools import lru_cache
from pathlib import Path

from flask import Response, abort, jsonify, request, send_file

from base_url import base_url_state, get_base_url

from api import (
    api, limiter, log_request, json_response, error_response,
    get_database, get_storage, _get_version, _start_time, apply_url_prefix,
)
from api.auth_state import current_auth
from api.failover import probes_view, targets_view
from llm_status import llm_status_block
from api.settings.culvert import culvert_status_block
import community_status
import system_jobs
import transcriber
from changelog import load_sections, version_key
import config
from config import (
    PARAKEET_MODEL_NAME, SYSTEMONE_COMPATIBLE_BASE_URL, DEFAULT_OPENAI_BASE_URL, KNOWN_PROVIDERS,
    WHISPER_BACKEND_API, WHISPER_BACKEND_MLX, WHISPER_BACKEND_PARAKEET, is_keep_like, is_pending_review,
    resolve_whisper_device,
)
from database.error_text import redact_error
from database.settings import registry_bool, registry_current_value, registry_default
from podping_listener import (
    get_node_health_summary, DEGRADED_SETTING, DEGRADED_SINCE_SETTING,
    get_node_check_status, MONITOR_HEARTBEAT_SETTING, NODE_CHECK_SETTING,
)
from llm_client import llm_disabled, provider_has_credential, require_llm
from llm_route import try_resolve_route
from tools.reviewer_calibration import trigger_reviewer_calibration
from pricing_fetcher import force_refresh_pricing
from secrets_crypto import (
    count_plaintext_secrets,
    is_available as crypto_available,
    master_passphrase,
    encrypt_backup_file,
)
from db_backup_service import backup_now, BackupDestinationError, BackupInProgressError
import pairing_tokens
from diagnostic_log import export as export_diagnostics, _parse_time
from utils.gpu import get_gpu_device_name
from utils.http import safe_url_for_log
from utils.process_info import running_in_container
from utils.markers import parse_ad_markers
from utils.rating import rating_label
from utils.time import ISO_FORMAT, parse_iso_utc, utc_now, utc_now_iso

logger = logging.getLogger('podcast.api')


def _server_start_time() -> float:
    """Shared start time so both workers report one uptime, respawns included."""
    try:
        from status_service import StatusService
        shared = StatusService().get_server_start_time()
    except Exception:
        shared = None
    return shared if shared is not None else _start_time


# Repo root: parents[2] resolves /app from /app/src/api/system.py on the
# shipped image, and the equivalent checkout root in dev.
_ROOT_DIR = Path(__file__).resolve().parents[2]


def _effective_whisper_config(db):
    """Transcription config actually in use: DB settings win over env, as in GET /settings."""
    def setting(key):
        return db.get_setting(key) or registry_default(key)

    backend = setting('whisper_backend')
    if backend == WHISPER_BACKEND_API:
        base_url = setting('whisper_api_base_url')
        return {
            'whisperBackend': backend,
            'whisperModel': setting('whisper_api_model'),
            # No local device is involved; reporting cuda here would imply GPU work that never runs.
            'whisperDevice': 'remote',
            # scheme://host only: the configured URL can carry credentials or a token.
            'whisperApiHost': safe_url_for_log(base_url) if base_url else None,
        }
    return {
        'whisperBackend': backend,
        'whisperModel': PARAKEET_MODEL_NAME if backend == WHISPER_BACKEND_PARAKEET
                        else setting('whisper_model'),
        # Effective device, not the raw env value: an unrecognized setting
        # transcribes on CPU, and the UI should say so (#605).
        'whisperDevice': 'apple-gpu' if backend == WHISPER_BACKEND_MLX else resolve_whisper_device(),
        'whisperApiHost': None,
    }


def _system_block(db) -> dict:
    """Version, transcription backend and host facts shared by the config and diagnostic exports."""
    whisper = _effective_whisper_config(db)
    return {
        'version': _get_version(),
        'exportedAt': utc_now_iso(),
        'whisperBackend': whisper['whisperBackend'],
        'whisperModel': whisper['whisperModel'],
        'whisperDevice': whisper['whisperDevice'],
        'gpuName': get_gpu_device_name(),
        'platform': platform.machine(),
    }


# ========== System Endpoints ==========

@api.route('/health/live', methods=['GET'])
def health_live():
    """Liveness probe: 200 if the process is running; no side effects, no authentication.
    Safe for per-second polling and for shared hosts where the readiness check is too heavy."""
    return jsonify({'status': 'ok'}), 200


@api.route('/health', methods=['GET'])
def health_check():
    """Readiness probe: verifies DB and storage are reachable.

    Returns 200 if healthy, 503 if unhealthy; no authentication. A busy ProcessingQueue is not
    an ill-health signal, so it is not instantiated (its file lock showed up in profiles).
    """
    db = get_database()
    storage = get_storage()

    checks = {}

    try:
        conn = db.get_connection()
        conn.execute('SELECT 1')
        checks['database'] = True
    except Exception:
        checks['database'] = False

    try:
        storage_path = storage.data_dir
        checks['storage'] = os.access(storage_path, os.W_OK)
    except Exception:
        checks['storage'] = False

    status = 'healthy' if all(checks.values()) else 'unhealthy'

    # Visible but never gates readiness: an instance with no model
    # configured still serves already-processed feeds.
    try:
        checks['llm_model_configured'] = llm_disabled() or bool(db.get_setting('claude_model'))
    except Exception:
        checks['llm_model_configured'] = False

    return jsonify({
        'status': status,
        'checks': checks,
        'version': _get_version()
    }), 200 if status == 'healthy' else 503


@api.route('/changelog', methods=['GET'])
@log_request
def get_changelog():
    """Newest-first changelog sections, optionally only those newer than `since`."""
    since = request.args.get('since', '').strip()
    since_key = None
    if since:
        since_key = version_key(since)
        if since_key is None:
            return json_response({'error': 'bad_since'}, 400)
    limit = request.args.get('limit', default=10, type=int)
    if limit < 1:
        return json_response({'error': 'bad_limit'}, 400)
    sections = load_sections()
    if since_key is not None:
        sections = [s for s in sections if version_key(s['version']) > since_key]
    public = [{k: s[k] for k in ('version', 'date', 'body')} for s in sections[:min(limit, 50)]]
    return json_response({'current': _get_version(), 'sections': public})


@api.route('/system/status', methods=['GET'])
@log_request
def get_system_status():
    """Get system status and statistics."""
    db = get_database()
    storage = get_storage()

    stats = db.get_stats()
    storage_stats = storage.get_storage_stats()

    retention_days = int(db.get_setting('retention_days') or '30')
    plaintext_secrets = count_plaintext_secrets(db)
    base_url = base_url_state(db)
    if request.args.get('probe') == '1':
        community_status.refresh_reachable(db)

    return json_response({
        'status': 'running',
        'version': _get_version(),
        'uptime': int(time.time() - _server_start_time()),
        'feeds': {
            'total': stats['podcast_count']
        },
        'episodes': {
            'total': stats['episode_count'],
            'byStatus': stats['episodes_by_status']
        },
        'storage': {
            'usedMb': storage_stats['total_size_mb'],
            'fileCount': storage_stats['file_count']
        },
        'settings': {
            'retentionDays': retention_days,
            **_effective_whisper_config(db),
            'baseUrl': base_url['value'],
            'baseUrlSource': base_url['source'],
        },
        'stats': {
            'totalTimeSaved': db.get_total_time_saved(),
            'totalInputTokens': int(db.get_stat('total_input_tokens')),
            'totalOutputTokens': int(db.get_stat('total_output_tokens')),
            'totalLlmCost': round(db.get_stat('total_llm_cost'), 2),
        },
        'security': {
            'cryptoReady': crypto_available(),
            'plaintextSecretsCount': plaintext_secrets,
        },
        'database': db.sqlite_diagnostics(),
        # Informational only, never gates readiness (see /health above): a
        # shared refresh outage degrades feed freshness, not the process.
        'feedRefresh': {
            'lastSuccessfulRefreshAt': db.get_feeds_last_successful_refresh_at(),
            'outageDegraded': db.get_setting('feeds_refresh_outage_active') == '1',
            'outageAffectedCount': int(db.get_setting('feeds_refresh_outage_affected_count') or 0),
            'nextRetryAt': db.get_setting('feeds_next_refresh_retry_at') or None,
        },
        # Informational only, never gates readiness (see /health above): the RPC listener is
        # one input path among several (RSS polling is the fallback), so a Podping outage
        # degrades ping timeliness, not the process.
        'podping': {
            'listenerEnabled': db.get_setting_bool('podping_enabled', False),
            'allNodesDown': db.get_setting(DEGRADED_SETTING) == '1',
            'degradedSince': db.get_setting(DEGRADED_SINCE_SETTING) or None,
            'nodes': get_node_health_summary(db),
            'check': get_node_check_status(db),
        },
        # Informational only, never gates readiness (see /health above): GPU-OOM exhaustion on
        # the local Whisper backend degrades transcription, not the process (episodes requeue
        # as transient). Reports the configured backend, since the local reading says nothing
        # when transcription runs on a remote API.
        'transcriber': transcriber.remote.get_transcriber_health(),
        'failover': {'targets': targets_view(), 'probes': probes_view()},
        'llm': llm_status_block(db),
        'patternServer': community_status.status_block(db),
        'culvert': culvert_status_block(db),
    })


@api.route('/system/podping/check', methods=['POST'])
@log_request
def check_podping_nodes():
    """Request one leader-owned health check of every Podping node."""
    db = get_database()
    heartbeat_raw = db.get_setting(MONITOR_HEARTBEAT_SETTING)
    try:
        heartbeat_data = json.loads(heartbeat_raw) if heartbeat_raw else {}
    except (TypeError, ValueError):
        heartbeat_data = {}
    heartbeat = parse_iso_utc(
        heartbeat_data.get('observedAt') if isinstance(heartbeat_data, dict)
        else None)
    if (heartbeat is None
            or (utc_now() - heartbeat).total_seconds() > 45):
        return error_response('Podping monitor is not available', 503)

    created = False

    def create_or_reuse(raw):
        nonlocal created
        try:
            current = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            current = {}
        if isinstance(current, dict) and current.get('status') in {'pending', 'running'}:
            return json.dumps(current)
        created = True
        return json.dumps({
            'checkId': uuid.uuid4().hex,
            'status': 'pending',
            'requestedAt': utc_now_iso(),
            'startedAt': None,
            'completedAt': None,
        })

    db.merge_setting(NODE_CHECK_SETTING, create_or_reuse)
    return json_response({'accepted': created, **get_node_check_status(db)}, 202)


@api.route('/system/database/checkpoint', methods=['POST'])
@limiter.limit("6 per hour")
@log_request
def checkpoint_database():
    """Run a passive or truncating WAL checkpoint."""
    body = request.get_json(silent=True)
    mode = body.get('mode', 'passive') if isinstance(body, dict) else 'passive'
    if mode not in ('passive', 'truncate'):
        return error_response('mode must be passive or truncate', 400)
    try:
        result = get_database().checkpoint_wal(mode=mode)
    except sqlite3.Error as exc:
        logger.warning("SQLite %s checkpoint failed: %s", mode, exc)
        return error_response('Checkpoint failed; the database may be busy', 503)
    logger.info(
        "SQLite %s checkpoint: busy=%s log_pages=%s checkpointed_pages=%s duration_ms=%s",
        result['mode'], result['busy'], result['logPages'],
        result['checkpointedPages'], result['durationMs'])
    return json_response(result, 409 if result['busy'] else 200)


@api.route('/system/updates', methods=['GET'])
@limiter.limit('60 per hour')
@log_request
def get_system_updates():
    """Latest stable/edge release info from GitHub, cached 6h in-process."""
    import update_checker
    db = get_database()
    force = request.args.get('refresh') == 'true'
    try:
        return json_response(update_checker.get_update_status(db, force=force))
    except Exception as e:
        logger.warning(f"Update check failed: {e}")
        return error_response('Update check failed; GitHub may be unreachable', 502)


@api.route('/system/token-usage', methods=['GET'])
@log_request
def get_token_usage():
    """Get LLM token usage summary with per-model breakdown."""
    db = get_database()
    return json_response(db.get_token_usage_summary())


@api.route('/system/model-pricing', methods=['GET'])
@log_request
def get_model_pricing():
    """Get known model pricing rates, optionally filtered by source."""
    db = get_database()
    source = request.args.get('source')
    return json_response({'models': db.get_model_pricing(source=source)})


@api.route('/system/model-pricing/refresh', methods=['POST'])
@limiter.limit("6 per hour")
@log_request
def refresh_model_pricing():
    """Force refresh pricing data from provider's pricing source."""
    require_llm('Pricing refresh is unavailable while the LLM provider is none')
    try:
        force_refresh_pricing()
        db = get_database()
        pricing = db.get_model_pricing()
        return json_response({
            'status': 'ok',
            'modelsUpdated': len(pricing),
        })
    except Exception as e:
        logger.error(f"Manual pricing refresh failed: {e}")
        return error_response('Pricing refresh failed, check server logs', 502)


@api.route('/system/cleanup', methods=['POST'])
@limiter.limit("1 per hour")
@log_request
def trigger_cleanup():
    """Reset all processed episodes to discovered (ignores retention period).

    Rate-limited to one call per hour and audit-logged at WARN so the destructive reset shows
    up in operator dashboards. The limit brakes runaway scripts, not people.
    """
    db = get_database()
    storage = get_storage()

    logger.warning(
        "Destructive cleanup triggered: all episodes will be reset to discovered ip=%s",
        request.remote_addr,
    )
    reset_count, freed_mb = db.cleanup_old_episodes(force_all=True, storage=storage)

    logger.warning(
        "Destructive cleanup complete: %d episodes reset, %.1f MB freed ip=%s",
        reset_count, freed_mb, request.remote_addr,
    )
    return json_response({
        'message': 'All episodes reset to discovered',
        'episodesRemoved': reset_count,
        'spaceFreedMb': round(freed_mb, 2)
    })


@api.route('/system/jobs', methods=['GET'])
@log_request
def get_system_jobs():
    """Background maintenance jobs with their last run and any pending run request."""
    return json_response({'jobs': system_jobs.jobs_status(get_database())})


@api.route('/system/jobs/<name>/run', methods=['POST'])
@limiter.limit("6 per minute")
@log_request
def run_system_job(name):
    """Run a triggerable job now: calibration here, the others on the background leader."""
    if name not in system_jobs.JOBS:
        return error_response('Unknown job', 404)
    if not system_jobs.JOBS[name][1]:
        return error_response('This job cannot be triggered', 409)
    db = get_database()
    if name == system_jobs.CALIBRATION_JOB:
        if trigger_reviewer_calibration(db, None, force=True) is None:
            return error_response(
                'Calibration did not start: the LLM provider is none, no review route resolves, '
                'or a run is already in progress', 409)
    else:
        system_jobs.request_run(db, name)
    return json_response({'name': name, 'requested': True}, 202)


@api.route('/system/vacuum', methods=['POST'])
@limiter.limit("1 per hour")
@log_request
def trigger_vacuum():
    """Trigger SQLite VACUUM to reclaim disk space."""
    db = get_database()
    logger.info("Starting VACUUM...")
    duration_ms = db.vacuum()

    return json_response({
        'status': 'ok',
        'message': 'VACUUM complete',
        'durationMs': duration_ms,
    })


_QUEUE_STATES = ('pending', 'processing', 'failed', 'completed')
_QUEUE_LIST_DEFAULT_LIMIT = 100
_QUEUE_LIST_MAX_LIMIT = 1000


def _queue_int_arg(name, default, low, high=None):
    """An integer query parameter within bounds, or an error message naming it."""
    raw = request.args.get(name)
    if raw is None:
        return default, None
    try:
        value = int(raw)
    except ValueError:
        return None, f'{name} must be an integer'
    if value < low or (high is not None and value > high):
        bound = f'at least {low}' if high is None else f'between {low} and {high}'
        return None, f'{name} must be {bound}'
    return value, None


@api.route('/system/queue', methods=['GET'])
@log_request
def get_queue_status():
    """Auto-process queue status; `state` with `offset`/`limit` lists one state's rows."""
    from main_app.pipeline.admission import resolve_admission_lane  # cycle: main_app imports this package

    db = get_database()
    state = request.args.get('state')
    if state is not None and state not in _QUEUE_STATES:
        return error_response(f"state must be one of {', '.join(_QUEUE_STATES)}", 400)

    if state:
        offset, err = _queue_int_arg('offset', 0, 0)
        if err:
            return error_response(err, 400)
        limit, err = _queue_int_arg('limit', _QUEUE_LIST_DEFAULT_LIMIT, 1, _QUEUE_LIST_MAX_LIMIT)
        if err:
            return error_response(err, 400)
        queue_stats = db.get_queue_counts()
        rows, items_total = db.list_queue_rows(state, offset=offset, limit=limit)
    else:
        queue_stats = db.get_queue_status()
        rows, items_total = queue_stats.get('items', []), None

    items = []
    for item in rows:
        entry = {
            'id': item['id'],
            'episodeId': item['episode_id'],
            'podcastSlug': item['podcast_slug'],
            'status': item['status'],
            'priority': item['priority'],
            'createdAt': item['created_at'],
            'lane': resolve_admission_lane(item['podcast_slug'], item['episode_id'], queue_row=item),
        }
        if state:
            err_msg = item['error_message']
            entry.update(attempts=item['attempts'],
                         errorMessage=redact_error(err_msg) if err_msg is not None else None,
                         updatedAt=item['updated_at'])
        items.append(entry)

    payload = {
        'pending': queue_stats.get('pending', 0),
        'processing': queue_stats.get('processing', 0),
        'completed': queue_stats.get('completed', 0),
        'failed': queue_stats.get('failed', 0),
        'deferred': db.count_deferred_episodes(),
        'total': queue_stats.get('total', 0),
        'items': items,
    }
    if state:
        payload['itemsTotal'] = items_total
    return json_response(payload)


@api.route('/system/queue', methods=['DELETE'])
@limiter.limit("6 per hour")
@log_request
def clear_queue():
    """Clear all pending items from the auto-process queue."""
    db = get_database()
    deleted = db.clear_pending_queue_items()
    logger.warning(
        "Auto-process queue cleared: %d pending items removed ip=%s",
        deleted, request.remote_addr,
    )
    return json_response({
        'message': f'Cleared {deleted} pending items from queue',
        'deleted': deleted
    })


@api.route('/system/backup', methods=['GET'])
@limiter.limit("6 per hour")
@log_request
def backup_database():
    """Create and download a backup of the SQLite database."""
    from flask import after_this_request

    encrypt_requested = request.args.get('encrypted', 'true').lower() != 'false'
    # A plaintext copy holds the Flask secret key, which would let a token forge a session.
    if not encrypt_requested and current_auth().token_id is not None:
        return error_response('API tokens can only download encrypted backups', 403)
    passphrase = master_passphrase()[0]
    if encrypt_requested and not passphrase:
        logger.warning(
            "Encrypted database backup refused: encryption is unavailable ip=%s",
            request.remote_addr,
        )
        return error_response('backup_encryption_unavailable', 409)

    db = get_database()
    tmp_path = None
    try:
        # Create a temp file for the backup
        tmp_file = tempfile.NamedTemporaryFile(suffix='.db', delete=False)
        tmp_path = tmp_file.name
        tmp_file.close()

        # Use SQLite backup API with the app's existing connection for consistency
        src_conn = db.get_connection()
        dst_conn = sqlite3.connect(tmp_path)
        src_conn.backup(dst_conn)
        dst_conn.close()

        backup_size = os.path.getsize(tmp_path)
        timestamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')

        encrypted_on_disk = False
        if encrypt_requested:
            try:
                encrypted_path = f'{tmp_path}.enc'
                try:
                    encrypt_backup_file(
                        tmp_path, encrypted_path,
                        passphrase,
                    )
                    os.replace(encrypted_path, tmp_path)
                finally:
                    Path(encrypted_path).unlink(missing_ok=True)
                filename = f"minuspod-backup-{timestamp}.db.enc"
                encrypted_on_disk = True
                logger.info(
                    "Database backup encrypted: %s -> %s bytes (AES-GCM)",
                    backup_size, os.path.getsize(tmp_path),
                )
            except Exception:
                logger.exception("Backup encryption failed; aborting download")
                return error_response('Backup encryption failed', 500)
        else:
            filename = f"minuspod-backup-{timestamp}.db"
            logger.warning(
                "Plaintext database backup explicitly requested: ip=%s",
                request.remote_addr,
            )

        # WARN-level audit log so backup downloads are visible in
        # operator dashboards filtering WARN-and-above. Records the
        # caller IP and whether the download was AES-GCM-wrapped.
        logger.warning(
            "Database backup downloaded: size=%d bytes ip=%s encrypted=%s",
            backup_size,
            request.remote_addr,
            encrypted_on_disk,
        )

        # Clean up temp file after response is sent (stream from disk, not memory)
        cleanup_path = tmp_path
        tmp_path = None  # prevent finally block from deleting before send

        @after_this_request
        def _cleanup(response):
            try:
                os.unlink(cleanup_path)
            except OSError:
                pass
            return response

        return send_file(
            cleanup_path,
            mimetype='application/octet-stream',
            as_attachment=True,
            download_name=filename,
        )
    except Exception:
        logger.exception("Database backup failed")
        return error_response('Backup failed', 500)
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


@api.route('/system/config-export', methods=['GET'])
@limiter.limit("6 per hour")
@log_request
def export_config():
    """Download instance settings and feed configuration as redacted JSON."""
    from urllib.parse import urlsplit

    from api.feeds import get_feeds_export_list
    from api.settings.core import _build_settings_payload
    from utils.config_export import build_domain_identity, redact_config
    from webhook_service import load_webhooks

    base_host = (urlsplit(get_base_url()).hostname or '').lower()
    instance_hosts = frozenset({h for h in (base_host, 'localhost') if h})
    domain_identity = build_domain_identity(base_host)

    db = get_database()
    document = {
        'settings': _build_settings_payload(),
        'feeds': get_feeds_export_list(db),
        'webhooks': load_webhooks(db),
        'system': _system_block(db),
    }
    redacted = redact_config(document, instance_hosts=instance_hosts, domain_identity=domain_identity)

    timestamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    filename = f"minuspod-config-{timestamp}.json"
    body = json.dumps(redacted, indent=2, sort_keys=True)

    logger.warning(
        "Configuration export downloaded: feeds=%d ip=%s",
        len(redacted.get('feeds', [])), request.remote_addr,
    )

    response = Response(body, mimetype='application/json')
    response.headers['Content-Disposition'] = f'attachment; filename={filename}'
    return response


EXPORT_RATING_LIMIT = 500


def _marker_counts(markers) -> dict:
    counts = {'cut': 0, 'kept': 0, 'held': 0}
    for marker in markers or []:
        if is_pending_review(marker):
            counts['held'] += 1
        elif is_keep_like(marker.get('action_applied')):
            counts['kept'] += 1
        elif marker.get('was_cut'):
            counts['cut'] += 1
    return counts


def _episode_ratings(db, start, end) -> list[dict]:
    rows = db.get_rated_episodes(start.strftime(ISO_FORMAT), end.strftime(ISO_FORMAT), EXPORT_RATING_LIMIT)
    return [{
        'slug': row['slug'], 'episodeId': row['episode_id'], 'title': row['title'],
        'rating': rating_label(row['quality_rating']), 'notes': row['quality_notes'], 'ratedAt': row['quality_rated_at'],
        'markers': _marker_counts(parse_ad_markers(row['ad_markers_json'])),
    } for row in rows]


EXPORT_RUN_LIMIT = 500


def _runtime() -> str:
    if pairing_tokens.launcher_secret() is not None:
        return 'mac-app'
    return 'container' if running_in_container() else 'other'


def _diagnostic_setup(db) -> dict:
    """Booleans and known provider names only: no URL, key or model name leaves this function."""
    llm_on = not llm_disabled()
    detection, verification, chapters = (try_resolve_route(phase) if llm_on else None
                                         for phase in ('detection', 'verification', 'chapters'))
    provider = detection.provider_key if detection else None
    return {
        'llmProvider': provider if provider in KNOWN_PROVIDERS else None,
        'llmCredentialConfigured': detection is not None and provider_has_credential(
            detection.provider_key, detection.credential_slot),
        'detectionModelConfigured': detection is not None,
        'verificationModelConfigured': verification is not None,
        'chaptersModelConfigured': chapters is not None,
        'customBaseUrl': (registry_current_value(db, 'openai_base_url') != DEFAULT_OPENAI_BASE_URL
                          or registry_current_value(db, 'systemone_base_url') != SYSTEMONE_COMPATIBLE_BASE_URL),
        'secondaryProviderEnabled': registry_bool(db, 'secondary_provider_enabled'),
        'failoverLlmEnabled': registry_bool(db, 'failover_llm_enabled'),
        'failoverTranscriptionEnabled': registry_bool(db, 'failover_whisper_enabled'),
        'youtubeEnabled': registry_bool(db, 'youtube_enabled'),
        'autoProcessEnabled': registry_bool(db, 'auto_process_enabled'),
    }


def _processing_runs(db, start, end) -> list[dict]:
    rows = db.get_processing_runs(start.strftime(ISO_FORMAT), end.strftime(ISO_FORMAT), EXPORT_RUN_LIMIT)
    return [{
        'finishedAt': row['processed_at'], 'status': row['status'],
        'processingSeconds': row['processing_duration_seconds'], 'audioSeconds': row['original_duration'],
        'adsDetected': row['ads_detected'], 'reprocessNumber': row['reprocess_number'],
        'feedKind': row['feed_kind'],
    } for row in rows]


@api.route('/system/diagnostic-export', methods=['GET'])
@limiter.limit('6 per hour')
@log_request
def export_diagnostic_log():
    """Download bounded, payload-free operational diagnostics."""
    now = datetime.datetime.now(datetime.timezone.utc)
    try:
        end = _parse_time(request.args.get('end'), now)
        start = _parse_time(request.args.get('start'), end - datetime.timedelta(hours=24))
    except (OverflowError, TypeError, ValueError):
        return error_response('start and end must be ISO timestamps with timezone', 400)
    if end <= start or end - start > datetime.timedelta(hours=24):
        return error_response('diagnostic range must be between 0 and 24 hours', 400)
    db = get_database()
    document = export_diagnostics(get_storage().data_dir, start, end)
    document.update({
        'system': {**_system_block(db), 'os': platform.system().lower(), 'runtime': _runtime()},
        'setup': _diagnostic_setup(db),
        'runs': _processing_runs(db, start, end),
        'episodeRatings': _episode_ratings(db, start, end),
        'start': start.isoformat().replace('+00:00', 'Z'),
        'end': end.isoformat().replace('+00:00', 'Z'),
        'coverage': {
            **document.get('coverage', {}),
            'description': 'structured operational metadata plus episode ratings and notes',
        },
    })
    timestamp = now.strftime('%Y%m%d-%H%M%S')
    response = Response(json.dumps(document, separators=(',', ':')), mimetype='application/json')
    response.headers['Content-Disposition'] = f'attachment; filename=minuspod-diagnostics-{timestamp}.json'
    return response


@api.route('/system/db-backup/run', methods=['POST'])
@limiter.limit('6/hour')
@log_request
def run_db_backup():
    """Force a scheduled-style DB backup now, ignoring the enabled flag.
    Unlike GET /system/backup (a one-off download), this writes to the configured destination with rotation."""
    db = get_database()
    try:
        summary = backup_now(db)
    except BackupInProgressError:
        return error_response('a backup is already in progress', 409)
    except BackupDestinationError as e:
        return error_response(f'Backup destination is not usable: {e}', 409)
    except Exception as e:
        # backup_now already stamped db_backup_last_error (surfaced via GET);
        # keep the client body a flat Error-schema string with no raw str(e).
        return error_response('Backup failed', 500, details=str(e))
    return json_response(summary)


# ========== API Documentation ==========
# Registered on the blueprint so the same ``check_auth`` gate as every other /api/v1/*
# route applies (an app-level route skipped it).

# All scripts are served as static assets (no inline <script> blocks) so the
# ``script-src 'self'`` CSP applies without `unsafe-inline`. `/ui/swagger-init.js` ships
# from the frontend bundle (`frontend/public/swagger-init.js`).
_SWAGGER_HTML = '''<!DOCTYPE html>
<html>
<head>
    <title>MinusPod API</title>
    <link rel="stylesheet" type="text/css" href="/ui/swagger/swagger-ui.css">
</head>
<body>
    <div id="swagger-ui"></div>
    <script src="/ui/swagger/swagger-ui-bundle.js"></script>
    <script src="/ui/swagger-init.js"></script>
</body>
</html>'''


@api.route('/docs', methods=['GET'])
@api.route('/docs/', methods=['GET'])
def swagger_ui():
    """Serve Swagger UI for API documentation (assets bundled locally)."""
    return apply_url_prefix(_SWAGGER_HTML)


@lru_cache(maxsize=1)
def _render_openapi_yaml(openapi_path_str: str, version: str, prefix: str = '') -> str:
    """Cache the version-substituted OpenAPI document for the worker's lifetime.
    Both key components are stable within a process, so the cache invalidates on restart."""
    content = Path(openapi_path_str).read_text()
    if prefix:
        content = re.sub(r'^([ \t]*- url: )(/api/v1|/)[ \t]*$', rf'\g<1>{prefix}\g<2>', content, flags=re.MULTILINE)
    return re.sub(
        r'^(\s*version:\s*).*$',
        rf'\g<1>{version}',
        content,
        count=1,
        flags=re.MULTILINE,
    )


@api.route('/openapi.yaml', methods=['GET'])
def serve_openapi():
    """Serve OpenAPI specification with dynamic version."""
    openapi_path = _ROOT_DIR / 'openapi.yaml'
    if not openapi_path.exists():
        abort(404)
    try:
        from utils.app_version import APP_VERSION
        content = _render_openapi_yaml(str(openapi_path), APP_VERSION, config.URL_PREFIX)
        return Response(content, mimetype='application/x-yaml')
    except Exception:
        return send_file(openapi_path, mimetype='application/x-yaml')
