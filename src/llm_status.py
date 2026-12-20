"""The `llm` block of GET /system/status, built from recorded state only; it makes no LLM call."""
import logging

from config import SYSTEMONE_PROVIDERS
from database.settings import registry_default
from llm_client import PROVIDER_NONE, circuit_breaker_view, get_effective_provider, llm_disabled
from llm_route import ModelNotConfiguredError, resolve_route, review_route_is_systemone

logger = logging.getLogger(__name__)


def _reviewer_block(db, provider: str, configured: bool) -> dict:
    raw = db.get_setting('enable_ad_review')
    enabled = str(registry_default('enable_ad_review') if raw is None else raw).strip().lower() == 'true'
    needs_llm = enabled and any(review_route_is_systemone(db, phase) for phase in ('detection', 'verification'))
    can_run = configured and provider not in SYSTEMONE_PROVIDERS and not needs_llm
    return {'enabled': enabled, 'canRun': can_run, 'recommended': can_run and not enabled}


def llm_status_block(db) -> dict:
    """Provider and model for detection, breaker state in this worker, the last real call and the reviewer."""
    provider = get_effective_provider()
    configured = not llm_disabled(provider) and provider != PROVIDER_NONE
    block = {
        'configured': configured, 'provider': provider if configured else None, 'model': None,
        'breaker': None, 'lastCall': None, 'reviewer': _reviewer_block(db, provider, configured),
    }
    if not configured:
        return block
    try:
        route = resolve_route('detection')
    except ModelNotConfiguredError:
        route = None
    except Exception as exc:
        logger.warning('LLM status route lookup failed: %s', type(exc).__name__)
        route = None
    if route is not None:
        block['provider'], block['model'] = route.provider_key, route.model_id
        state, retry = circuit_breaker_view(route.provider_key, route.credential_slot, route.base_url)
        block['breaker'] = {'state': state, 'retryAfterSeconds': None if retry is None else round(retry)}
    last = db.get_last_llm_call()
    if last:
        block['lastCall'] = {
            'at': last['finalized_at'], 'outcome': 'success' if last['state'] == 'success' else 'failure',
            'provider': last['provider_key'], 'model': last['configured_model'],
            'errorClass': last['error_class'] if last['state'] == 'failure' else None,
        }
    return block
