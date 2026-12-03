"""Queue AdSieve submissions: re-check each chosen pattern, then queue a submission or an upvote."""
import json

import community_consent
import community_outbox
from community_export import check_readiness
from community_submit import BAND_DUPLICATE, BAND_VARIANT, body_from_payload, dedupe, record_confirmed_existing
from community_votes import cast_vote
from pattern_cleanup import unused_days_setting
from utils.community_tags import CONSENT_CONTRIBUTE

MAX_ITEMS = 50
OUTCOME_QUEUED = 'queued'
OUTCOME_CONFIRMED = 'confirmed_existing'
OUTCOME_REFUSED = 'refused'
_OMITTED_TEXT = {
    'submitted': 'Already submitted.',
    'disabled': 'Turned off, so it is left out.',
    'unused': 'Not matched lately, so it is left out.',
}


class ItemError(ValueError):
    """A request item that is not shaped like {id, tier, overrides?}."""


def parse_items(raw) -> list[dict]:
    """Validate and de-duplicate the request items; raises ItemError."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ITEMS:
        raise ItemError(f'items must be a list of 1 to {MAX_ITEMS} entries')
    items: dict[int, dict] = {}
    for entry in raw:
        if not isinstance(entry, dict):
            raise ItemError('each item must be an object')
        pid, tier, overrides = entry.get('id'), entry.get('tier'), entry.get('overrides')
        if isinstance(pid, bool) or not isinstance(pid, int):
            raise ItemError('item id must be an integer')
        if not isinstance(tier, str) or not tier:
            raise ItemError('item tier is required')
        if overrides is not None and not isinstance(overrides, dict):
            raise ItemError('item overrides must be an object')
        items.setdefault(pid, {'id': pid, 'tier': tier, 'overrides': overrides})
    return list(items.values())


def consent_ok(db) -> bool:
    return community_consent.get_consent(db) == CONSENT_CONTRIBUTE


def _clean_overrides(overrides: dict | None) -> dict | None:
    """Only the three fields the readiness check accepts, each of the right type."""
    if not overrides:
        return None
    out = {}
    if isinstance(overrides.get('sponsor'), str):
        out['sponsor'] = overrides['sponsor']
    for key in ('sponsor_aliases', 'sponsor_tags'):
        value = overrides.get(key)
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            out[key] = value
    return out


def _confirm_existing(db, pattern_id: int, community_id: str) -> None:
    """Count the duplicate as an upvote on the AdSieve pattern it matches, unless a vote is already set."""
    existing = db.find_pattern_by_community_id(community_id)
    if existing is not None and existing.get('community_vote') is None:
        cast_vote(db, existing['id'], 'up')
    record_confirmed_existing(db, pattern_id)


def queue_items(db, items: list[dict]) -> list[dict]:
    """Queue each item the readiness check passes and report one outcome per item, in order."""
    tier_choices = {i['id']: i['tier'] for i in items}
    overrides = {i['id']: cleaned for i in items if (cleaned := _clean_overrides(i['overrides'])) is not None}
    result = check_readiness([i['id'] for i in items], db, overrides=overrides,
                             unused_days=unused_days_setting(db), tier_choices=tier_choices)
    refused = {r['id']: r['reasons'] for r in result.rejected}
    refused.update({o['id']: [_OMITTED_TEXT.get(o['reason'], 'Left out.')] for o in result.omitted})
    ready_ids = [i['id'] for i in items if i['id'] not in refused]
    payloads = dict(zip(ready_ids, result.ready, strict=True))
    outcomes = []
    for item in items:
        pid = item['id']
        if pid in refused:
            outcomes.append({'id': pid, 'outboxId': None, 'outcome': OUTCOME_REFUSED, 'reasons': refused[pid]})
            continue
        payload = payloads[pid]
        verdict = {'band': BAND_VARIANT} if payload.get('variant_of') else dedupe(db, payload)
        if verdict['band'] == BAND_DUPLICATE:
            _confirm_existing(db, pid, verdict['communityId'])
            outcomes.append({'id': pid, 'outboxId': None, 'outcome': OUTCOME_CONFIRMED})
            continue
        if verdict['band'] == BAND_VARIANT and not payload.get('variant_of'):
            payload = {**payload, 'variant_of': verdict['communityId']}
        outbox_id = db.enqueue_outbox('submit', json.dumps(body_from_payload(payload)), pattern_id=pid)
        outcomes.append({'id': pid, 'outboxId': outbox_id, 'outcome': OUTCOME_QUEUED})
    if any(o['outcome'] in (OUTCOME_QUEUED, OUTCOME_CONFIRMED) for o in outcomes):
        community_outbox.outbox_tick(db)
    return outcomes
