"""Queue AdSieve submissions: re-check each chosen pattern, then queue a submission or an upvote."""
import json

import community_outbox
from community_export import REASON_OMITTED, REASON_OMITTED_DEFAULT, check_readiness
from utils.community_tags import PATTERN_SOURCE_SPONSORBLOCK, REASON_SPONSORBLOCK
from community_submit import BAND_DUPLICATE, body_from_payload, record_confirmed_existing
from community_votes import cast_vote
from pattern_cleanup import unused_days_setting
from utils.community_tags import ADSIEVE_BATCH_LIMIT

OUTCOME_QUEUED = 'queued'
OUTCOME_CONFIRMED = 'confirmed_existing'
OUTCOME_REFUSED = 'refused'


class ItemError(ValueError):
    """A request item that is not shaped like {id, tier, overrides?}."""


def parse_items(raw) -> list[dict]:
    """Validate and de-duplicate the request items; raises ItemError."""
    if not isinstance(raw, list) or not 1 <= len(raw) <= ADSIEVE_BATCH_LIMIT:
        raise ItemError(f'items must be a list of 1 to {ADSIEVE_BATCH_LIMIT} entries')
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


def _clean_overrides(overrides: dict | None) -> dict | None:
    """Only the two fields the readiness check accepts, each of the right type; a legacy sponsor_tags key is dropped."""
    if not overrides:
        return None
    out = {}
    if isinstance(overrides.get('sponsor'), str):
        out['sponsor'] = overrides['sponsor']
    aliases = overrides.get('sponsor_aliases')
    if isinstance(aliases, list) and all(isinstance(v, str) for v in aliases):
        out['sponsor_aliases'] = aliases
    return out


def _confirm_existing(db, pattern_id: int, community_id: str) -> None:
    """Count the duplicate as an upvote on the AdSieve pattern it matches, unless a vote is already set."""
    existing = db.find_pattern_by_community_id(community_id)
    if existing is not None and existing.get('community_vote') is None:
        cast_vote(db, existing['id'], 'up')
    record_confirmed_existing(db, pattern_id)


def queue_items(db, items: list[dict], hold_until: str | None = None) -> list[dict]:
    """Queue each item the readiness check passes and report one outcome per item; hold_until holds queued rows."""
    tier_choices = {i['id']: i['tier'] for i in items}
    overrides = {i['id']: cleaned for i in items if (cleaned := _clean_overrides(i['overrides'])) is not None}
    result = check_readiness([i['id'] for i in items], db, overrides=overrides,
                             unused_days=unused_days_setting(db), tier_choices=tier_choices, band=True)
    refused = {r['id']: r['reasons'] for r in result.rejected}
    held_back = db.get_ad_patterns_by_ids([i['id'] for i in items])
    refused.update({pid: [REASON_SPONSORBLOCK] for pid, row in held_back.items()
                    if row.get('source') == PATTERN_SOURCE_SPONSORBLOCK})
    refused.update({o['id']: [REASON_OMITTED.get(o['reason'], REASON_OMITTED_DEFAULT)] for o in result.omitted})
    ready_ids = [i['id'] for i in items if i['id'] not in refused]
    payloads = dict(zip(ready_ids, result.ready, strict=True))
    outcomes = []
    for item in items:
        pid = item['id']
        if pid in refused:
            outcomes.append({'id': pid, 'outboxId': None, 'outcome': OUTCOME_REFUSED, 'reasons': refused[pid]})
            continue
        payload = payloads[pid]
        verdict = payload['dedupe_band']
        if verdict['band'] == BAND_DUPLICATE:
            _confirm_existing(db, pid, verdict['communityId'])
            outcomes.append({'id': pid, 'outboxId': None, 'outcome': OUTCOME_CONFIRMED})
            continue
        outbox_id = db.enqueue_outbox('submit', json.dumps(body_from_payload(payload)), pattern_id=pid,
                                      hold_until=hold_until)
        outcomes.append({'id': pid, 'outboxId': outbox_id, 'outcome': OUTCOME_QUEUED})
    if any(o['outcome'] in (OUTCOME_QUEUED, OUTCOME_CONFIRMED) for o in outcomes):
        community_outbox.outbox_tick(db)
    return outcomes
