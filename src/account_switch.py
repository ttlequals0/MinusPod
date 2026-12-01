"""Finds and acts on the runs a provider-account change strands."""
import logging

from cancel import request_cancellation
from config import PROVIDER_ANTHROPIC, PROVIDERS_NON_ANTHROPIC
from llm_client import clear_settings_cache
from llm_route import (
    SLOT_PRIMARY, SLOT_SECONDARY, VALID_SLOTS,
    account_identity_for_primary_provider, account_identity_for_slot, cached_provider_setting,
)

logger = logging.getLogger(__name__)

AFFECTED_RUNS_ACTIONS = ('requeue', 'cancel')

_PRIMARY_TYPES = (PROVIDER_ANTHROPIC, *PROVIDERS_NON_ANTHROPIC)

# Payload keys that move an account, mapped to the setting they write.
PENDING_KEYS = {
    'openaiBaseUrl': 'openai_base_url',
    'systemoneBaseUrl': 'systemone_base_url',
    'secondaryProvider': 'secondary_provider',
    'secondaryProviderBaseUrl': 'secondary_provider_base_url',
}


def parse_choice(body) -> tuple[str, list[str] | None, str | None]:
    """(action, cancel_ids, error); cancel_ids limits a cancel to those runs, None means every stranded run."""
    if body is None:
        body = {}
    if not isinstance(body, dict):
        return 'requeue', None, 'request body must be a JSON object'
    action = body.get('affectedRunsAction', 'requeue')
    if action not in AFFECTED_RUNS_ACTIONS:
        return 'requeue', None, f'affectedRunsAction must be one of: {", ".join(AFFECTED_RUNS_ACTIONS)}'
    ids = body.get('affectedRunsCancelIds')
    if ids is not None and not (isinstance(ids, list) and all(isinstance(run_id, str) for run_id in ids)):
        return 'requeue', None, 'affectedRunsCancelIds must be a list of run ids'
    return action, ids, None


class _PendingSettings:
    """Saved settings with a save's pending values laid over them."""

    def __init__(self, pending: dict):
        self._pending = pending

    def get_setting(self, key: str):
        if key in self._pending:
            return self._pending[key]
        return cached_provider_setting(key)


def _pending_settings(params) -> _PendingSettings:
    """Overlay of a request's pending values, normalised the way the save stores them."""
    pending = {}
    for param, setting in PENDING_KEYS.items():
        if param not in params:
            continue
        value = params[param] or ''
        if param == 'systemoneBaseUrl':
            value = value.strip()
        elif param == 'secondaryProviderBaseUrl' and not value.strip():
            value = ''
        pending[setting] = value or None
    return _PendingSettings(pending)


def account_identities(settings=None) -> dict[tuple[str, str | None], str | None]:
    """Account identity per (slot, provider type); a frozen route keeps its type, so a type switch moves no run."""
    ids: dict[tuple[str, str | None], str | None] = {
        (SLOT_PRIMARY, provider): account_identity_for_primary_provider(provider, settings)
        for provider in _PRIMARY_TYPES}
    ids[(SLOT_SECONDARY, None)] = account_identity_for_slot(SLOT_SECONDARY, db=settings)
    return ids


def snapshot_account_identities() -> dict[tuple[str, str | None], str | None]:
    """Identities read fresh from the database, taken before a write."""
    clear_settings_cache()
    return account_identities()


def pending_account_identities(params) -> dict[tuple[str, str | None], str | None]:
    """Identities after a save of `params` (PENDING_KEYS) lands."""
    clear_settings_cache()
    return account_identities(_pending_settings(params))


def runs_bound_to(account_id: str | None, credential_slot: str) -> list[dict]:
    if not account_id:
        return []
    from main_app.pipeline.admission import runs_for_account  # imported lazily: main_app imports api
    return runs_for_account(account_id, credential_slot)


def stranded_runs(before: dict, after: dict, slots=VALID_SLOTS) -> tuple[bool, list[dict]]:
    """(an identity changed, runs bound to the replaced accounts): the one definition of "affected"."""
    runs: dict[str, dict] = {}
    changed = False
    for key, old_id in before.items():
        if key[0] not in slots or old_id is None or after.get(key) == old_id:
            continue
        changed = True
        for run in runs_bound_to(old_id, key[0]):
            runs.setdefault(run['runId'], run)
    return changed, list(runs.values())


def affected_runs_payload(runs: list[dict], action: str | None = None) -> dict:
    payload = {'count': len(runs), 'runs': runs}
    if action is not None:
        payload['action'] = action
    return payload


def attach_account_change(response: dict, before: dict, action: str, cancel_ids: list[str] | None = None) -> dict:
    """Apply the change and add accountChanged and affectedRuns to `response` when an account moved."""
    affected = apply_account_change(before, action, cancel_ids)
    if affected is not None:
        response['accountChanged'] = True
        response['affectedRuns'] = affected
    return response


def apply_account_change(before: dict, action: str, cancel_ids: list[str] | None = None) -> dict | None:
    """Requeue or cancel the runs stranded since `before` (a cancel only for `cancel_ids` when given); None if no account moved."""
    from main_app.pipeline.admission import clear_route_snapshot  # imported lazily: main_app imports api
    clear_settings_cache()
    changed, runs = stranded_runs(before, account_identities())
    if not changed:
        return None
    cancelled = 0
    for run in runs:
        wanted = action == 'cancel' and (cancel_ids is None or run['runId'] in cancel_ids)
        clear_route_snapshot(run['runId'])
        # A run that ended before the request has nothing to cancel and is not counted.
        cancel = wanted and request_cancellation(
            run['slug'], run['episodeId'], expected_run_id=run['runId']) is not None
        cancelled += cancel
        run['action'] = 'cancel' if cancel else 'requeue'
    logger.info("account identity changed; %d run(s) cancelled, %d requeued", cancelled, len(runs) - cancelled)
    payload = affected_runs_payload(runs, action)
    payload.update(cancelled=cancelled, requeued=len(runs) - cancelled)
    return payload
