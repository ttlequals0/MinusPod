"""Build AdSieve submissions, band them against the local catalog and record what the server answered."""
from difflib import SequenceMatcher

from utils.app_version import APP_VERSION
from utils.community_tags import PATTERN_SOURCE_COMMUNITY
from utils.pattern_similarity import DUPLICATE_THRESHOLD, VARIANT_THRESHOLD, canonicalize_for_dedupe
from utils.pattern_tiers import TIER_ID_FIELDS
from utils.time import utc_now_iso

BAND_NEW = 'new'
BAND_VARIANT = 'variant'
BAND_DUPLICATE = 'duplicate'
SUBMIT_RESULTS = frozenset({'created', 'variant', 'duplicate'})
# Results that count as a submission: the pattern is not offered again.
SUBMITTED_RESULTS = SUBMIT_RESULTS | {'confirmed_existing'}
# Results where the server took the pattern as its own; a duplicate or a local confirm never vetted the spelling.
ACCEPTED_RESULTS = ('created', 'variant')
RESULT_REJECTED = 'rejected'
# The only keys a request may carry; nothing local (ids, feed, episode) is ever copied in.
BODY_FIELDS = (
    'text_template', 'intro_variants', 'outro_variants', 'avg_duration', 'category', 'sponsor',
    'sponsor_aliases', 'source_language',
)
_VERSION_MAX = 32
EXCERPT_CHARS = 120


def body_from_payload(payload: dict) -> dict:
    """The exact request body for a readiness payload: contract fields, its tier and tier id, and the variant link."""
    tier = payload['tier']
    body = {key: payload[key] for key in BODY_FIELDS if payload.get(key) is not None}
    body['tier'] = tier
    id_field = TIER_ID_FIELDS.get(tier)
    if id_field and payload.get(id_field):
        body[id_field] = payload[id_field]
    if payload.get('variant_of'):
        body['variant_of'] = payload['variant_of']
    elif payload.get('dedupe_band', {}).get('band') == BAND_VARIANT:
        body['variant_of'] = payload['dedupe_band']['communityId']
    body['submitted_app_version'] = APP_VERSION[:_VERSION_MAX]
    return body


def _primary_language(value: str | None) -> str:
    return (value or '').split('-')[0].lower()


def _matcher(a: str, b: str) -> SequenceMatcher:
    """Autojunk off so a 3 KB text scores the same whichever side is first; the similarity shared with merge keeps it on."""
    return SequenceMatcher(None, a, b, autojunk=False)


def _excerpt(text: str | None) -> str:
    """The text on one line, cut to EXCERPT_CHARS on a word boundary when it is longer."""
    flat = ' '.join((text or '').split())
    if len(flat) <= EXCERPT_CHARS:
        return flat
    room = EXCERPT_CHARS - 3
    cut = flat[:room]
    if flat[room] != ' ' and ' ' in cut:
        cut = cut.rsplit(' ', 1)[0]
    return cut.rstrip() + '...'


def _match_fields(db, community_id: str) -> dict:
    """The local row a band points at, so the review can name it without loading the catalog."""
    row = db.find_pattern_by_community_id(community_id)
    if not row:
        return {}
    sponsor = db.get_known_sponsor_by_id(row['sponsor_id']) if row.get('sponsor_id') is not None else None
    return {'matchPatternId': row['id'], 'matchSponsor': sponsor['name'] if sponsor else None, 'matchExcerpt': _excerpt(row.get('text_template'))}


def load_candidates(db, payload: dict, cache: dict | None = None) -> list[tuple[str, str]]:
    """(community_id, canonical text) of AdSieve rows with the payload's sponsor and language; `cache` reads each pair once."""
    key = ((payload.get('sponsor') or '').casefold(), _primary_language(payload.get('source_language')))
    if cache is not None and key in cache:
        return cache[key]
    found = [(c['community_id'], canonicalize_for_dedupe(c['text'])) for c in db.list_dedupe_candidates(*key)]
    if cache is not None:
        cache[key] = found
    return found


def dedupe(db, payload: dict, candidates: list[tuple[str, str]] | None = None) -> dict:
    """Band a payload against local AdSieve rows of the same sponsor and language."""
    text = canonicalize_for_dedupe(payload.get('text_template') or '')
    best_score, best_id = 0.0, None
    for community_id, cand_text in load_candidates(db, payload) if candidates is None else candidates:
        matcher = _matcher(text, cand_text)
        if matcher.real_quick_ratio() < VARIANT_THRESHOLD or matcher.quick_ratio() < VARIANT_THRESHOLD:
            continue
        score = matcher.ratio()
        if score > best_score:
            best_score, best_id = score, community_id
    if best_score >= DUPLICATE_THRESHOLD:
        return {'band': BAND_DUPLICATE, 'communityId': best_id, 'similarity': round(best_score, 4), **_match_fields(db, best_id)}
    if best_score >= VARIANT_THRESHOLD:
        return {'band': BAND_VARIANT, 'communityId': best_id, 'similarity': round(best_score, 4), **_match_fields(db, best_id)}
    return {'band': BAND_NEW, 'communityId': None, 'similarity': round(best_score, 4) if best_id else None}


def band_of(db, payload: dict, cache: dict | None = None) -> dict:
    """The dedupe band of a readiness payload; one that already links to an original is a variant."""
    if payload.get('variant_of'):
        return {'band': BAND_VARIANT, 'communityId': payload['variant_of'], 'similarity': None}
    return dedupe(db, payload, load_candidates(db, payload, cache))


def dedupe_edited(row: dict, payload: dict) -> dict:
    """Band an edited AdSieve row against its own parent only; `duplicate` means the edit is too small."""
    parent = row.get('community_id')
    original = row.get('community_synced_text')
    if not original:
        return {'band': BAND_VARIANT, 'communityId': parent, 'similarity': None}
    score = _matcher(canonicalize_for_dedupe(payload.get('text_template') or ''), canonicalize_for_dedupe(original)).ratio()
    band = BAND_DUPLICATE if score >= DUPLICATE_THRESHOLD else BAND_VARIANT
    return {'band': band, 'communityId': parent, 'similarity': round(score, 4)}


def _stamp(result: str) -> dict:
    return {'community_submitted_at': utc_now_iso(), 'community_submit_result': result}


def record_result(db, row: dict, outcome: str, server_body: dict | None) -> None:
    """Store a finished submission on its local pattern; `outcome` is created, variant, duplicate or rejected."""
    pattern = db.get_ad_pattern_by_id(row['pattern_id']) if row.get('pattern_id') else None
    if pattern is None:
        return
    fields = _stamp(outcome)
    returned = (server_body or {}).get('community_id')
    if outcome in ('created', 'variant') and returned:
        fields['community_variant_id' if pattern.get('source') == PATTERN_SOURCE_COMMUNITY else 'community_id'] = returned
    db.update_ad_pattern(pattern['id'], **fields)
    db.record_community_activity(f'submit_{outcome}')


def record_confirmed_existing(db, pattern_id: int) -> None:
    """A duplicate was counted as a confirm on the existing pattern instead of being submitted."""
    db.update_ad_pattern(pattern_id, **_stamp('confirmed_existing'))
    db.record_community_activity('submit_duplicate')
