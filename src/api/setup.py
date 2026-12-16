"""First-run setup routes: /setup/* endpoints."""
import logging

from api import api, error_response, get_database, json_response, limiter, log_request
from api.auth_state import SETUP_COMPLETED_SETTING, password_is_set, setup_is_complete
from base_url import base_url_state
from llm_client import get_api_key, llm_disabled
from secrets_crypto import KEY_BACKUP_ACK_SETTING, SOURCE_GENERATED, master_passphrase

logger = logging.getLogger('podcast.api')


def _llm_configured(db) -> bool:
    """True when nothing is left to configure: provider none, or a model and (where needed) a key are set."""
    try:
        return llm_disabled() or (bool(db.get_setting('claude_model')) and bool(get_api_key()))
    except Exception:
        logger.warning("Could not determine whether the LLM is configured", exc_info=True)
        return False


def _generated_key() -> str | None:
    """The key the app generated, or None when the passphrase comes from env or does not exist."""
    passphrase, source = master_passphrase()
    return passphrase if source == SOURCE_GENERATED else None


@api.route('/setup/state', methods=['GET'])
@log_request
def get_setup_state():
    """First-run setup progress: completion, saved feed address, encryption key and LLM readiness."""
    db = get_database()
    return json_response({
        'complete': setup_is_complete(db),
        'baseUrl': base_url_state(db),
        'encryptionKey': {
            'source': master_passphrase()[1],
            'backupAcknowledged': db.get_setting_bool(KEY_BACKUP_ACK_SETTING),
        },
        'llmConfigured': _llm_configured(db),
    })


@api.route('/setup/complete', methods=['POST'])
@log_request
def complete_setup():
    """Mark first-run setup as finished."""
    get_database().set_setting(SETUP_COMPLETED_SETTING, 'true', is_default=False)
    return json_response({'complete': True})


@api.route('/setup/encryption-key', methods=['GET'])
@limiter.limit('30 per hour')
@log_request
def get_encryption_key():
    """The generated encryption key, for restoring an encrypted backup; 404 unless the app generated it."""
    passphrase = _generated_key()
    if passphrase is None:
        return error_response('No generated encryption key', 404)
    if not password_is_set(get_database()):
        return error_response('Set the application password before viewing the encryption key', 409)
    response = json_response({'key': passphrase})
    response.headers['Cache-Control'] = 'no-store'
    return response


@api.route('/setup/encryption-key/acknowledge', methods=['POST'])
@log_request
def acknowledge_encryption_key():
    """Record that the operator saved the generated encryption key."""
    if _generated_key() is None:
        return error_response('No generated encryption key', 404)
    get_database().set_setting(KEY_BACKUP_ACK_SETTING, 'true', is_default=False)
    return json_response({'backupAcknowledged': True})
