"""Applies the operator's requeue or cancel choice to runs stranded by a provider-account change.

Shared by every route that can change which account a slot points at, so the choice means the same
thing wherever it is sent.
"""
import logging

from config import PROVIDER_ANTHROPIC, PROVIDERS_NON_ANTHROPIC
from llm_client import clear_settings_cache
from llm_route import (
    SLOT_PRIMARY, SLOT_SECONDARY, account_identity_for_primary_provider,
    account_identity_for_slot,
)

logger = logging.getLogger(__name__)

AFFECTED_RUNS_ACTIONS = ('requeue', 'cancel')

_PRIMARY_TYPES = (PROVIDER_ANTHROPIC, *PROVIDERS_NON_ANTHROPIC)


def parse_action(body) -> tuple[str, str | None]:
    """(action, error): the body's affectedRunsAction, 'requeue' when absent."""
    action = (body or {}).get('affectedRunsAction', 'requeue')
    if action not in AFFECTED_RUNS_ACTIONS:
        return 'requeue', f'affectedRunsAction must be one of: {", ".join(AFFECTED_RUNS_ACTIONS)}'
    return action, None


def account_identities() -> dict[tuple[str, str | None], str | None]:
    """Account identity per (slot, provider type) as the settings cache sees it now.

    A frozen primary route keeps its own provider type, so each type is tracked on its own:
    selecting another type moves no run, changing a type's endpoint does.
    """
    ids: dict[tuple[str, str | None], str | None] = {
        (SLOT_PRIMARY, provider): account_identity_for_primary_provider(provider)
        for provider in _PRIMARY_TYPES}
    ids[(SLOT_SECONDARY, None)] = account_identity_for_slot(SLOT_SECONDARY)
    return ids


def snapshot_account_identities() -> dict[tuple[str, str | None], str | None]:
    """Identities read fresh from the database, taken before a write."""
    clear_settings_cache()
    return account_identities()


def runs_bound_to(account_id: str | None, credential_slot: str) -> list[dict]:
    if not account_id:
        return []
    from main_app.pipeline.admission import runs_for_account
    return runs_for_account(account_id, credential_slot)


def _apply_action(runs: list[dict], action: str) -> None:
    """Detach or cancel the runs an account change stranded.
    Both drop the frozen routes so a resumed run re-resolves; 'cancel' also asks the owner to stop now."""
    from cancel import request_cancellation
    from main_app.pipeline.admission import clear_route_snapshot
    for run in runs:
        clear_route_snapshot(run['runId'])
        if action == 'cancel':
            request_cancellation(run['slug'], run['episodeId'])


def affected_runs_payload(runs: list[dict], action: str | None = None) -> dict:
    payload = {'count': len(runs), 'runs': runs}
    if action is not None:
        payload['action'] = action
    return payload


def apply_account_change(before: dict, action: str) -> dict | None:
    """Apply `action` to runs bound to any account that `before` names and no longer matches.
    Returns the affectedRuns payload, or None when no account identity changed."""
    clear_settings_cache()
    after = account_identities()
    runs: dict[str, dict] = {}
    changed = False
    for key, old_id in before.items():
        if old_id is None or after.get(key) == old_id:
            continue
        changed = True
        for run in runs_bound_to(old_id, key[0]):
            runs.setdefault(run['runId'], run)
    if not changed:
        return None
    affected = list(runs.values())
    _apply_action(affected, action)
    logger.info("account identity changed; %d run(s) %sd", len(affected), action)
    return affected_runs_payload(affected, action)
