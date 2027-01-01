"""Provider API key management: /settings/providers/*

Credentials are stored encrypted at rest; GET never returns key values (booleans + source
only). All outbound base URLs pass SSRF validation.
"""
import logging
import os

import requests
from flask import request

import failover
import transcriber
from account_switch import (
    PENDING_KEYS, affected_runs_payload, attach_account_change, parse_choice,
    pending_account_identities, runs_bound_to, snapshot_account_identities, stranded_runs,
)
from api import api, error_response, json_response, limiter
from api.settings.common import PROVIDER_B_ALIASES, SLOT_ALIASES
from api.settings.ad_detection import (
    _clear_models_for_identity_changes, _model_identity_snapshot, calibration_revision,
    finish_settings_payload_after_commit,
)
from config import (
    DEFAULT_OPENAI_BASE_URL, HTTP_MAX_REDIRECTS_API, HTTP_TIMEOUT_PROBE,
    PROVIDER_ANTHROPIC, PROVIDER_OLLAMA, PROVIDER_OPENAI_COMPATIBLE,
    PROVIDER_OPENROUTER,
    PROVIDER_TYPESAFE, PROVIDER_SYSTEMONE_COMPATIBLE,
)
from database import Database
from llm_client import (
    get_effective_base_url, get_effective_failover_llm_api_key,
    get_effective_secondary_provider_api_key, _normalize_base_url_for_provider,
)
from llm_route import VALID_SLOTS, account_identity_for_slot
from provider_probe import (
    FIXED_PROVIDER_PROBES as _FIXED_PROVIDER_PROBES,
    fixed_probe_request as _fixed_probe_request,
    models_request as _models_request,
    probe_fixed_endpoint as _probe_fixed_endpoint,
    probe_models_endpoint as _probe_models_endpoint,
    probe_systemone_connection as _probe_systemone_connection,
    check_openrouter_key as _check_openrouter_key,
    same_server as _same_server,
)
from rate_limit_hold import clear_holds_for_provider_change
from request_headers import (
    HeaderValidationError, apply_header_updates, header_names, header_setting_for, request_headers_for,
    write_request_headers,
)
from secrets_crypto import is_available as crypto_available
from utils.safe_http import URLTrust, safe_get
from utils.secret_writes import SecretWriteRejected, set_or_clear_secret
from utils.url import (
    BASE_URL_USERINFO_ERROR, SSRFError, url_has_userinfo, validate_base_url,
)

logger = logging.getLogger(__name__)

_PROVIDERS = {
    'anthropic':  {'secret': 'anthropic_api_key',  'base_url': None,                  'base_env': None,                 'model': None,                'env': 'ANTHROPIC_API_KEY'},
    'openai':     {'secret': 'openai_api_key',     'base_url': 'openai_base_url',     'base_env': 'OPENAI_BASE_URL',    'model': None,                'env': 'OPENAI_API_KEY'},
    'openrouter': {'secret': 'openrouter_api_key', 'base_url': None,                  'base_env': None,                 'model': None,                'env': 'OPENROUTER_API_KEY'},
    'whisper':    {'secret': 'whisper_api_key',    'base_url': 'whisper_api_base_url','base_env': 'WHISPER_API_BASE_URL','model': 'whisper_api_model', 'env': 'WHISPER_API_KEY'},
    'ollama':     {'secret': 'ollama_api_key',     'base_url': 'openai_base_url',     'base_env': 'OPENAI_BASE_URL',    'model': None,                'env': 'OLLAMA_API_KEY'},
    'typesafe':   {'secret': 'typesafe_api_key',    'base_url': None,                  'base_env': None,                 'model': None,                'env': 'TYPESAFE_API_KEY'},
    'systemone-compatible': {'secret': 'systemone_api_key', 'base_url': 'systemone_base_url', 'base_env': 'SYSTEMONE_BASE_URL', 'model': None, 'env': 'SYSTEMONE_API_KEY'},
}

# Providers whose key or endpoint feeds the LLM client, so a write here can
# invalidate a rate-limit hold. Whisper is a separate service (#696).
_LLM_PROVIDERS = ('anthropic', 'openai', 'openrouter', 'ollama',
                  'typesafe', 'systemone-compatible')

# This endpoint's provider names ('openai') differ from the internal
# provider_key hold markers are keyed by ('openai-compatible'); map to the
# real key so clearing a hold here targets the marker that was actually set.
_HOLD_PROVIDER_KEY = {
    'anthropic': PROVIDER_ANTHROPIC,
    'openai': PROVIDER_OPENAI_COMPATIBLE,
    'openrouter': PROVIDER_OPENROUTER,
    'ollama': PROVIDER_OLLAMA,
    'typesafe': PROVIDER_TYPESAFE,
    'systemone-compatible': PROVIDER_SYSTEMONE_COMPATIBLE,
}


def _hold_provider_keys(provider: str, cfg: dict, endpoint_changed: bool) -> set:
    """Hold keys a save lifts: the provider's own, plus every type sharing the openai endpoint when it changed."""
    keys = {_HOLD_PROVIDER_KEY.get(provider)}
    if endpoint_changed and cfg['base_url'] == 'openai_base_url':
        keys |= {PROVIDER_OPENAI_COMPATIBLE, PROVIDER_OLLAMA}
    return keys


def _source_for(db, cfg) -> str:
    """Report where the *usable* key lives. A DB row that can't be decrypted
    (crypto unavailable, corrupt envelope) counts as absent so GET status
    matches what request-time code will actually resolve."""
    if db.get_setting(cfg['secret']) and (crypto_available() and db.get_secret(cfg['secret'])):
        return 'db'
    if os.environ.get(cfg['env']):
        return 'env'
    return 'none'


def _provider_status(db, cfg):
    source = _source_for(db, cfg)
    configured = source != 'none' or bool(
        cfg['secret'] == 'systemone_api_key'
        and ((db.get_setting(cfg['base_url']) if cfg['base_url'] else None)
             or (os.environ.get(cfg['base_env']) if cfg['base_env'] else None)))
    entry = {
        'configured': configured,
        'source': source,
    }
    if cfg['base_url']:
        entry['baseUrl'] = db.get_setting(cfg['base_url']) or ''
    if cfg['model']:
        entry['model'] = db.get_setting(cfg['model']) or ''
    entry['headerNames'] = header_names(db, cfg['secret'])
    return entry


@api.route('/settings/providers', methods=['GET'])
def list_providers():
    db = Database()
    payload = {'cryptoReady': crypto_available()}
    for name, cfg in _PROVIDERS.items():
        payload[name] = _provider_status(db, cfg)
    return json_response(payload, 200)


@api.route('/settings/providers/<provider>', methods=['PUT'])
def update_provider(provider):
    if provider not in _PROVIDERS:
        return error_response('unknown provider', 404)
    if not crypto_available():
        return error_response('provider_crypto_unavailable', 409)

    body = request.get_json(silent=True)
    cfg = _PROVIDERS[provider]
    db = Database()
    credentials_changed = False
    endpoint_changed = False

    action, cancel_ids, action_error = parse_choice(body)
    if action_error:
        return error_response(action_error, 400)
    body = body or {}

    if 'apiKey' in body:
        api_key = body['apiKey']
        if api_key is not None and not isinstance(api_key, str):
            return error_response('apiKey must be a string or null', 400)

    if 'headers' in body and not isinstance(body['headers'], dict):
        return error_response('headers must be an object of header names to values or null', 400)

    if cfg['base_url'] and 'baseUrl' in body:
        url = body['baseUrl']
        if url is not None and not isinstance(url, str):
            return error_response('baseUrl must be a string or null', 400)
        if url:
            if provider in _LLM_PROVIDERS and url_has_userinfo(url):
                return error_response(BASE_URL_USERINFO_ERROR, 400)
            try:
                validate_base_url(url)
            except SSRFError:
                return error_response('base URL failed SSRF validation', 400)

    before_identities = snapshot_account_identities()
    previous_calibration = calibration_revision()
    changed_stages = []

    try:
        with db.settings_transaction():
            previous_model_identities = _model_identity_snapshot(db)
            if 'apiKey' in body:
                set_or_clear_secret(db, cfg['secret'], body['apiKey'])
                credentials_changed = True

            if body.get('headers'):
                write_request_headers(db, cfg['secret'], body['headers'])
                credentials_changed = True

            if cfg['base_url'] and 'baseUrl' in body:
                url = body['baseUrl']
                if url:
                    db.set_setting(cfg['base_url'], url)
                    credentials_changed = True
                    endpoint_changed = True
                # Empty baseUrl ignored; clear via DELETE /providers/<name>. Issue #235.

            if cfg['model'] and 'model' in body:
                model = body['model'] or ''
                db.set_setting(cfg['model'], model)

            changed_stages = _clear_models_for_identity_changes(
                db, previous_model_identities, {})
    except SecretWriteRejected:
        return error_response('provider_crypto_unavailable', 409)
    except HeaderValidationError as exc:
        return error_response(str(exc), 400)

    # Identity is read either side of the cache flush: before the write the
    # cache is still current, and after it the next read is fresh.
    payload = _finish_provider_write(db, provider, cfg, before_identities, action, cancel_ids)

    if changed_stages:
        finish_settings_payload_after_commit(db, changed_stages, previous_calibration)

    if credentials_changed and provider in _LLM_PROVIDERS:
        clear_holds_for_provider_change(
            db, f'{provider} credentials changed',
            _hold_provider_keys(provider, cfg, endpoint_changed))

    logger.info("provider=%s updated source=%s", provider, _source_for(db, cfg))
    return json_response(payload, 200)


def _finish_provider_write(db, provider: str, cfg: dict,
                           before_identities: dict, action: str, cancel_ids) -> dict:
    """Flush the provider cache, then report what the write did to account
    identities and to runs frozen against the old ones."""
    # Drop the TTL-cached provider settings so the next read sees this write
    # immediately (see issue #234: stale cache made Save Changes vanish).
    from llm_client import invalidate_provider_cache
    invalidate_provider_cache()
    payload = _provider_status(db, cfg)
    if provider not in _LLM_PROVIDERS:
        return payload
    return attach_account_change(payload, before_identities, action, cancel_ids)


@api.route('/settings/providers/<provider>', methods=['DELETE'])
def clear_provider(provider):
    if provider not in _PROVIDERS:
        return error_response('unknown provider', 404)
    cfg = _PROVIDERS[provider]
    db = Database()
    action, cancel_ids, action_error = parse_choice(request.get_json(silent=True))
    if action_error:
        return error_response(action_error, 400)
    before_identities = snapshot_account_identities()
    previous_calibration = calibration_revision()
    with db.settings_transaction():
        previous_model_identities = _model_identity_snapshot(db)
        db.clear_secret(cfg['secret'])
        db.clear_secret(header_setting_for(cfg['secret']))
        if cfg['base_url']:
            db.set_setting(cfg['base_url'], '')
        changed_stages = _clear_models_for_identity_changes(
            db, previous_model_identities, {})
    payload = _finish_provider_write(db, provider, cfg, before_identities, action, cancel_ids)
    if changed_stages:
        finish_settings_payload_after_commit(db, changed_stages, previous_calibration)
    if provider in _LLM_PROVIDERS:
        # Lift even with no key left: the next run fails for its own reason.
        clear_holds_for_provider_change(
            db, f'{provider} credentials cleared',
            _hold_provider_keys(provider, cfg, True))
    logger.info("provider=%s cleared", provider)
    return json_response(payload, 200)


@api.route('/settings/providers/<slot>/affected-runs', methods=['GET'])
def account_affected_runs(slot):
    """Runs a save would strand, for a pre-save check.
    With pending values (openaiBaseUrl, systemoneBaseUrl, secondaryProvider, secondaryProviderBaseUrl) it
    lists what that save would act on; without them, the runs bound to the slot's current account."""
    slot = SLOT_ALIASES.get(slot, slot)
    if slot not in VALID_SLOTS:
        return error_response('unknown provider slot', 404)
    account_id = account_identity_for_slot(slot)
    pending = {PROVIDER_B_ALIASES.get(key, key): value for key, value in request.args.items()}
    if any(key in pending for key in PENDING_KEYS):
        _, runs = stranded_runs(snapshot_account_identities(),
                                pending_account_identities(pending), (slot,))
    else:
        runs = runs_bound_to(account_id, slot)
    return json_response({
        'slot': slot,
        'accountId': account_id,
        'affectedRuns': affected_runs_payload(runs),
    }, 200)


def _resolve_key(db, cfg):
    if crypto_available():
        val = db.get_secret(cfg['secret'])
        if val:
            return val
    return os.environ.get(cfg['env'])


@api.route('/settings/providers/rotate-passphrase', methods=['POST'])
@limiter.limit('3 per hour')
def rotate_master_passphrase():
    return error_response(
        'Passphrase rotation requires stopped workers; use '
        'scripts/rotate_master_passphrase.py',
        409,
    )


@api.route('/settings/providers/<provider>/test', methods=['POST'])
@limiter.limit('10 per minute')
def test_provider(provider):
    if provider not in _PROVIDERS:
        return error_response('unknown provider', 404)
    cfg = _PROVIDERS[provider]
    db = Database()
    api_key = _resolve_key(db, cfg)
    headers = request_headers_for(cfg['secret'], db)
    if not api_key and not headers and provider != 'systemone-compatible':
        return json_response({'ok': False, 'error': 'no key configured'}, 200)

    if provider in (PROVIDER_TYPESAFE, PROVIDER_SYSTEMONE_COMPATIBLE):
        base = (db.get_customized_setting(cfg['base_url']) or os.environ.get(cfg['base_env'], '')
                if cfg['base_url'] else None)
        if provider == PROVIDER_SYSTEMONE_COMPATIBLE:
            if not base:
                return json_response({'ok': False, 'error': 'base URL not configured'}, 200)
            try:
                validate_base_url(base)
            except SSRFError:
                return json_response(
                    {'ok': False, 'error': 'base URL failed SSRF validation'}, 200)
        result = _probe_systemone_connection(provider, base, api_key or '', headers)
        return json_response(result, 200)

    if provider in _FIXED_PROVIDER_PROBES:
        url, probe_headers = _fixed_probe_request(provider, api_key, headers)
    else:
        base = db.get_customized_setting(cfg['base_url']) or os.environ.get(cfg['base_env'], '')
        if not base:
            return json_response({'ok': False, 'error': 'base URL not configured'}, 200)
        try:
            validate_base_url(base)
        except SSRFError:
            return json_response({'ok': False, 'error': 'base URL failed SSRF validation'}, 200)
        if provider == 'ollama':
            # The real client appends /v1 for Ollama; without it a base URL
            # that works for episodes 404s here.
            base = _normalize_base_url_for_provider(PROVIDER_OLLAMA, base)
        url, probe_headers = _models_request(base, api_key, headers)

    try:
        r = safe_get(
            url,
            trust=URLTrust.OPERATOR_CONFIGURED,
            timeout=HTTP_TIMEOUT_PROBE,
            max_redirects=HTTP_MAX_REDIRECTS_API,
            headers=probe_headers,
            sensitive_headers=headers,
        )
    except SSRFError:
        return json_response({'ok': False, 'error': 'base URL failed SSRF validation'}, 200)
    except requests.RequestException:
        logger.exception("provider test failed for %s", provider)
        return json_response({'ok': False, 'error': 'connection failed'}, 200)

    if r.status_code >= 400:
        return json_response({'ok': False, 'error': f'HTTP {r.status_code}'}, 200)
    if provider == 'openai':
        checked = _check_openrouter_key(base, api_key, {'ok': True}, headers)
        if not checked['ok']:
            return json_response({'ok': False, 'error': checked['detail']}, 200)
    return json_response({'ok': True}, 200)


# Every provider gets a staged connection test: whisper/openai/ollama probe
# the configurable endpoint (accepting unsaved base URLs), fixed-endpoint
# providers probe their public URLs (no baseUrl input).
_CONNECTION_TEST_PROVIDERS = (
    ('whisper', 'openai', 'ollama', 'systemone-compatible')
    + tuple(_FIXED_PROVIDER_PROBES))


def _health_detail(health: dict) -> str:
    """One sentence on a health probe for the connection-test detail, or ''.

    Hedges the count when the probe only established a floor, and reports a disagreement
    rather than one replica's model, so it never contradicts the probe's Settings warning.
    """
    instances = health.get('instances') or []
    if not health.get('available') or not instances:
        return ''
    count = len(instances)
    noun = 'instance' if count == 1 else 'instances'
    hedge = 'At least ' if health.get('sampled_floor') else ''
    mismatch = health.get('mismatch') or []
    if mismatch:
        fields = ', '.join(f.replace('_', ' ') for f in mismatch)
        return f"{hedge}{count} {noun}, disagreeing on {fields}."
    model = instances[0].get('model')
    return f"{hedge}{count} {noun} reporting {model}." if model else f"{hedge}{count} {noun}."


def _whisper_connection_test(saved: dict, body: dict):
    """Shared whisper-shaped connection probe (#544, #806); resolves against
    `saved`, so the primary and failover whisper routes stay byte-for-byte identical."""
    saved_base, saved_key = saved['api_base_url'], saved['api_key']
    base = body['baseUrl'] if 'baseUrl' in body else saved_base
    if base is not None and not isinstance(base, str):
        return error_response('baseUrl must be a string', 400)
    if not base or not base.strip():
        return json_response(
            {'ok': False, 'reachable': False,
             'detail': 'Enter a base URL first.'}, 200)
    base = base.strip()

    # Saved key and headers go out only when the tested URL is the saved server (#544).
    saved_server = _same_server(base, saved_base)
    api_key = saved_key if saved_server else ''
    headers, err = _test_headers(
        saved.get('request_headers') if saved_server else None, body)
    if err:
        return err

    model = body.get('model') or saved['api_model']
    if not isinstance(model, str):
        return error_response('model must be a string', 400)
    skip_flac = body.get('skipFlacCompression', saved['skip_flac_compression'])
    if not isinstance(skip_flac, bool):
        return error_response('skipFlacCompression must be a boolean', 400)
    result = transcriber.remote.probe_transcription_endpoint(
        base, api_key=api_key, model=model, skip_flac_compression=skip_flac, request_headers=headers)
    if result.get('ok'):
        # refresh=True: re-probe rather than report a cached result. If a
        # probe for this backend is already running, that one's result is
        # reused instead.
        health = transcriber.remote.probe_whisper_health(
            base_url=base, api_key=api_key, refresh=True, request_headers=headers)
        result['health'] = health
        summary = _health_detail(health)
        if summary:
            result['detail'] = f"{result['detail']} {summary}"
    return json_response(result, 200)


def _test_headers(saved: dict | None, body: dict):
    """(headers, error response): the saved set, if allowed, with the body's unsaved `headers` applied for one request."""
    if 'headers' not in body:
        return dict(saved or {}), None
    try:
        return apply_header_updates(saved or {}, body['headers']), None
    except HeaderValidationError as exc:
        return None, error_response(str(exc), 400)


def _probe_models_for_base(provider, base, saved_key, gate_base, saved_headers, body):
    """Validate a tested base URL and probe its models endpoint (#544)."""
    if base is not None and not isinstance(base, str):
        return error_response('baseUrl must be a string', 400)
    if not base or not base.strip():
        return json_response(
            {'ok': False, 'reachable': False,
             'detail': 'Enter a base URL first.'}, 200)
    base = base.strip()
    if url_has_userinfo(base):
        return error_response(BASE_URL_USERINFO_ERROR, 400)

    # The saved API key goes out only when the tested URL points at the same server as the
    # explicitly saved base URL; otherwise any session could exfiltrate the stored key by
    # "testing" a URL they control.
    saved_server = _same_server(base, gate_base)
    api_key = saved_key if saved_server else ''
    headers, err = _test_headers(saved_headers if saved_server else None, body)
    if err:
        return err

    # The real client appends /v1 for Ollama; the probe must match or a
    # URL that works for episodes would fail the test and vice versa.
    norm = _normalize_base_url_for_provider(
        PROVIDER_OLLAMA if provider == PROVIDER_OLLAMA
        else PROVIDER_OPENAI_COMPATIBLE, base)
    return json_response(_probe_models_endpoint(norm, api_key, headers), 200)


def _json_object_body():
    """Parse an optional JSON object body; reject non-object JSON values."""
    raw = request.get_json(silent=True)
    if raw is None:
        return {}, None
    if not isinstance(raw, dict):
        return None, error_response('Body must be a JSON object', 400)
    return raw, None


@api.route('/settings/providers/<provider>/test-connection', methods=['POST'])
@limiter.limit('10 per minute')
def test_provider_connection(provider):
    """End-to-end probe of a configured external endpoint (#544).

    Unlike /test (stored key, saved settings), this accepts unsaved baseUrl values so the user
    can test before saving; a baseUrl key in the body is authoritative even when empty, so it
    never silently probes a URL that is not in the form. whisper uploads a generated audio
    sample in the real transcription shape; openai/ollama hit the /models route the LLM client
    uses for discovery; anthropic and openrouter probe fixed public endpoints.
    """
    if provider not in _CONNECTION_TEST_PROVIDERS:
        return error_response('unknown provider', 404)

    body, err = _json_object_body()
    if err:
        return err

    if provider in _FIXED_PROVIDER_PROBES:
        # Fixed public endpoint: nothing configurable to accept from the
        # body, saved key only.
        api_key = _resolve_key(Database(), _PROVIDERS[provider]) or ''
        headers, err = _test_headers(request_headers_for(_PROVIDERS[provider]['secret']), body)
        if err:
            return err
        if provider == PROVIDER_TYPESAFE:
            return json_response(_probe_systemone_connection(provider, None, api_key, headers), 200)
        return json_response(_probe_fixed_endpoint(provider, api_key, headers), 200)

    if provider == 'whisper':
        # Saved values come from the resolver the real transcription path uses, so the probe
        # cannot drift from an episode upload. Its base URL is empty when unconfigured, so
        # the key gate in the helper fails closed.
        return _whisper_connection_test(transcriber.settings._get_whisper_settings(), body)

    if provider == PROVIDER_SYSTEMONE_COMPATIBLE:
        db = Database()
        cfg = _PROVIDERS[provider]
        saved_base = db.get_customized_setting(cfg['base_url']) or os.environ.get(cfg['base_env'], '')
        base = body['baseUrl'] if 'baseUrl' in body else saved_base
        if not isinstance(base, str) or not base.strip():
            return json_response({'ok': False, 'reachable': False,
                                  'detail': 'Enter a base URL first.'}, 200)
        base = base.strip()
        if url_has_userinfo(base):
            return error_response(BASE_URL_USERINFO_ERROR, 400)
        try:
            validate_base_url(base)
        except SSRFError:
            return json_response({'ok': False, 'reachable': False,
                                  'detail': 'Base URL failed SSRF validation.'}, 200)
        saved_key = _resolve_key(db, cfg) or ''
        # Seeded rows count as unconfigured: only an explicitly saved base URL
        # (or an operator-set env var) may receive the stored key.
        gate_base = db.get_customized_setting(cfg['base_url']) \
            or os.environ.get(cfg['base_env'], '')
        saved_server = _same_server(base, gate_base)
        api_key = saved_key if saved_server else ''
        headers, err = _test_headers(request_headers_for(cfg['secret'], db) if saved_server else None, body)
        if err:
            return err
        return json_response(_probe_systemone_connection(provider, base, api_key, headers), 200)

    # Resolve the default like the real LLM client (DB, then env, then default);
    # the key gate below only ever sees an explicitly saved URL, never that
    # default: the registry seeds openai_base_url, so get_setting alone would
    # mistake the seeded row for an operator-designated server.
    cfg = _PROVIDERS[provider]
    db = Database()
    saved_base = get_effective_base_url()
    saved_key = _resolve_key(db, cfg) or ''
    gate_base = db.get_customized_setting(cfg['base_url']) \
        or os.environ.get(cfg['base_env'], '')

    base = body['baseUrl'] if 'baseUrl' in body else saved_base
    return _probe_models_for_base(
        provider, base, saved_key, gate_base, request_headers_for(cfg['secret'], db), body)


# Provider types the secondary slot accepts, matching VALID_LLM_PROVIDERS
# in api/settings/common.py (not importable here without a circular import).
_SECONDARY_PROVIDER_TYPES = (
    PROVIDER_ANTHROPIC, PROVIDER_OPENROUTER, PROVIDER_OPENAI_COMPATIBLE,
    PROVIDER_OLLAMA, PROVIDER_TYPESAFE, PROVIDER_SYSTEMONE_COMPATIBLE)


@api.route('/settings/providers/secondary/test-connection', methods=['POST'])
@limiter.limit('10 per minute')
def test_secondary_provider_connection():
    """End-to-end probe of the optional secondary provider slot.

    Mirrors /settings/providers/<provider>/test-connection but reads type, base URL and key
    from the secondary_provider_* settings and secondary_provider_api_key secret, so the
    operator can validate the slot before routing a stage to it. Fixed-endpoint types
    (anthropic/openrouter) probe their public URL with the secondary key; configurable ones
    (openai-compatible, ollama) probe the /models route. A `provider` body field overrides
    the saved type (like `baseUrl`) so an unsaved dropdown change can be tested. The saved
    key travels only when the requested type matches the saved type and the tested URL is
    the explicitly saved one.
    """
    body, err = _json_object_body()
    if err:
        return err
    db = Database()
    return _llm_slot_connection_test(
        db.get_setting('secondary_provider'), db.get_customized_setting('secondary_provider_base_url') or '',
        get_effective_secondary_provider_api_key, body,
        'Configure a secondary provider type first.', key_setting='secondary_provider_api_key')


@api.route('/settings/providers/failover/test-connection', methods=['POST'])
@limiter.limit('10 per minute')
def test_failover_provider_connection():
    """End-to-end probe of the shared LLM failover slot (#806); mirrors
    /settings/providers/secondary/test-connection against failover_llm_* settings."""
    body, err = _json_object_body()
    if err:
        return err
    return _llm_slot_connection_test(
        failover.failover_llm_config()['provider'],
        Database().get_customized_setting('failover_llm_base_url') or '',
        get_effective_failover_llm_api_key, body,
        'Configure a failover provider type first.', allow_systemone=False,
        key_setting='failover_llm_api_key')


def _llm_slot_connection_test(saved_type, gate_base: str, saved_key_fn, body: dict,
                              missing_type_detail: str, allow_systemone=True, *, key_setting: str):
    """Test a provider slot, reusing its saved key and headers only for the saved provider type."""
    provider = body['provider'] if 'provider' in body else saved_type
    if provider is not None and not isinstance(provider, str):
        return error_response('provider must be a string', 400)
    if not provider:
        return json_response(
            {'ok': False, 'reachable': False, 'detail': missing_type_detail}, 200)
    if provider not in _SECONDARY_PROVIDER_TYPES:
        return error_response(
            f'provider must be one of: {", ".join(_SECONDARY_PROVIDER_TYPES)}', 400)
    if not allow_systemone and provider in (PROVIDER_TYPESAFE, PROVIDER_SYSTEMONE_COMPATIBLE):
        return error_response('System One providers cannot be used for failover', 400)

    # The stored key was entered for the saved type, so an unsaved type
    # override must not borrow it: that would ship the key to a vendor the
    # operator never designated.
    saved_key = ''
    saved_headers = None
    if provider == (saved_type or ''):
        saved_key = saved_key_fn() or ''
        saved_headers = request_headers_for(key_setting)

    if provider in (PROVIDER_TYPESAFE, PROVIDER_SYSTEMONE_COMPATIBLE):
        base = (body['baseUrl'] if 'baseUrl' in body else gate_base) \
            if provider == PROVIDER_SYSTEMONE_COMPATIBLE else None
        if provider == PROVIDER_SYSTEMONE_COMPATIBLE:
            if not isinstance(base, str) or not base.strip():
                return json_response(
                    {'ok': False, 'reachable': False,
                     'detail': 'Enter a base URL first.'}, 200)
            base = base.strip()
            if url_has_userinfo(base):
                return error_response(BASE_URL_USERINFO_ERROR, 400)
            try:
                validate_base_url(base)
            except SSRFError:
                return json_response(
                    {'ok': False, 'reachable': False,
                     'detail': 'Base URL failed SSRF validation.'}, 200)
            saved_server = _same_server(base, gate_base)
            api_key = saved_key if saved_server else ''
            saved_headers = saved_headers if saved_server else None
        else:
            api_key = saved_key
        headers, err = _test_headers(saved_headers, body)
        if err:
            return err
        return json_response(_probe_systemone_connection(provider, base, api_key, headers), 200)

    if provider in _FIXED_PROVIDER_PROBES:
        headers, err = _test_headers(saved_headers, body)
        if err:
            return err
        return json_response(_probe_fixed_endpoint(provider, saved_key, headers), 200)

    # Effective default matches llm_route; the key gate below sees only an
    # explicitly saved URL, never that default.
    base = body['baseUrl'] if 'baseUrl' in body else (gate_base or DEFAULT_OPENAI_BASE_URL)
    return _probe_models_for_base(provider, base, saved_key, gate_base, saved_headers, body)


@api.route('/settings/providers/failover-whisper/test-connection', methods=['POST'])
@limiter.limit('10 per minute')
def test_failover_whisper_connection():
    """End-to-end probe of the whisper failover slot (#806); same contract as the
    primary whisper route, reading saved values via _get_failover_whisper_settings."""
    body, err = _json_object_body()
    if err:
        return err
    return _whisper_connection_test(transcriber.settings._get_failover_whisper_settings(), body)
