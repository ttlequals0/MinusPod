"""Read-only cache of the AdSieve network sponsor list and stats; no part in detection, matching or known sponsors."""
import json
import logging
import re

import community_client
import community_consent
import community_contract
from community_text_rules import validate_sponsor_text
from utils.constants import canonical_sponsor_key
from utils.shared_rules import validate_sponsor_name
from utils.time import parse_iso_utc, utc_now, utc_now_iso

logger = logging.getLogger(__name__)

REQUIRED_CONTRACT = '0.17.0'  # first server version with GET /v1/sponsors and GET /v1/stats
CACHE_KEY = 'community_network_cache'  # {sponsors: {at, server}, stats: {at, server, body}}
MAX_SPONSORS = 2000
MAX_ALIASES = 20
SERIES_DAYS = 7
MAX_KEYS = 40
MAX_TEXT_CHARS = 64

STATUS_OK = 'ok'
STATUS_SYNC_OFF = 'sync_off'
STATUS_TOO_OLD = 'server_too_old'
STATUS_NOT_FETCHED = 'not_fetched'

_is_int = community_client._is_int
_DATE_RE = re.compile(r'\d{4}-\d{2}-\d{2}')
_STATS_COUNTS = ('patterns', 'sponsors', 'shows', 'contributors')
# stored snake_case key -> served camelCase key
_STATS_VIEW_KEYS = (
    ('patterns', 'patterns'), ('by_tier', 'byTier'), ('by_category', 'byCategory'), ('sponsors', 'sponsors'),
    ('shows', 'shows'), ('contributors', 'contributors'), ('active_users', 'activeUsers'), ('added_per_day', 'addedPerDay'),
    ('latest_change', 'latestChange'), ('version', 'serverVersion'), ('contract_version', 'contractVersion'),
)


def _label(value, limit: int) -> str | None:
    """The stripped text when it is a printable string of 1..limit characters, else None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if 0 < len(text) <= limit and text.isprintable() else None


def sponsor_row(entry) -> dict | None:
    """The row to store for one server entry, or None when its name, counts or flags fail the sync rules."""
    if not isinstance(entry, dict) or validate_sponsor_text(entry.get('name')):
        return None
    aliases = entry.get('aliases')
    if not isinstance(aliases, list) or not _is_int(entry.get('patterns'), 1) or not isinstance(entry.get('seed'), bool):
        return None
    kept = list(dict.fromkeys(a for a in aliases if validate_sponsor_name(a, 'sponsor alias') is None))[:MAX_ALIASES]
    keys = list(dict.fromkeys(k for k in map(canonical_sponsor_key, [entry['name'], *kept]) if k))
    return {'name': entry['name'], 'aliases': kept, 'patterns': entry['patterns'], 'seed': entry['seed'],
            'keys': keys}


def validate_sponsors(body) -> list[dict] | None:
    """Rows to store, or None when the body is malformed, over the server's cap or holds no valid entry."""
    entries = body.get('sponsors') if isinstance(body, dict) else None
    if not isinstance(entries, list) or len(entries) > MAX_SPONSORS or not all(isinstance(e, dict) for e in entries):
        return None
    rows = [r for r in map(sponsor_row, entries) if r]
    return rows if rows or not entries else None


def _counts(value) -> dict | None:
    if not isinstance(value, dict) or len(value) > MAX_KEYS:
        return None
    return dict(value) if all(_label(k, MAX_TEXT_CHARS) and _is_int(v, 0) for k, v in value.items()) else None


def _series(days) -> list[dict] | None:
    """The newest seven valid days, oldest first, one entry per date (the last one received wins)."""
    if not isinstance(days, list):
        return None
    by_date = {}
    for d in days:
        date = d.get('date') if isinstance(d, dict) else None
        if isinstance(date, str) and _DATE_RE.fullmatch(date) and parse_iso_utc(date + 'T00:00:00Z') and _is_int(d.get('patterns'), 0):
            by_date[date] = {'date': date, 'patterns': d['patterns']}
    return [by_date[k] for k in sorted(by_date)[-SERIES_DAYS:]]


def validate_stats(body) -> dict | None:
    """The stats body cut to the fields MinusPod reads, or None when any is missing or mistyped."""
    if not isinstance(body, dict):
        return None
    by_tier, by_category, series = _counts(body.get('by_tier')), _counts(body.get('by_category')), _series(body.get('added_per_day'))
    if by_tier is None or by_category is None or series is None:
        return None
    if not all(_is_int(body.get(k), 0) for k in _STATS_COUNTS):
        return None
    latest = body.get('latest_change')
    if not isinstance(latest, dict) or not _is_int(latest.get('seq'), 0):
        return None
    at = latest.get('at')
    if at is not None and not _label(at, MAX_TEXT_CHARS):
        return None
    version, contract = _label(body.get('version'), MAX_TEXT_CHARS), _label(body.get('contract_version'), MAX_TEXT_CHARS)
    if not version or not contract:
        return None
    active = body.get('active_users')  # newer servers only; a bad value drops just this field
    return {**{k: body[k] for k in _STATS_COUNTS},
            'active_users': active if _is_int(active, 0) else None,
            'by_tier': by_tier, 'by_category': by_category,
            'added_per_day': series, 'latest_change': {'seq': latest['seq'], 'at': at},
            'version': version, 'contract_version': contract}


def _still_current(db, base: str) -> bool:
    return community_consent.is_receiving(db) and community_consent.server_url(db) == base


def _stamp(db, section: str, base: str, **extra) -> None:
    """Record a fetch in the cache setting; call inside a settings transaction."""
    cache = db.get_json_setting(CACHE_KEY, {})
    cache[section] = {'at': utc_now_iso(), 'server': base, **extra}
    db.set_setting(CACHE_KEY, json.dumps(cache), is_default=False)


def _store_sponsors(db, rows: list[dict], base: str) -> None:
    db.replace_community_sponsors(rows, utc_now_iso())
    _stamp(db, 'sponsors', base)


def _store_stats(db, body: dict, base: str) -> None:
    _stamp(db, 'stats', base, body=body)


def _fetch_and_store(db, base: str, name: str, fetch, validate, store) -> None:
    """Fetch, validate and store one section; any failure, 404 or invalid body keeps what is stored."""
    result = fetch(base)
    if result.status == 'not_found':
        return
    valid = validate(result.body) if result.status == 'ok' else None
    if valid is None:
        logger.warning('AdSieve network %s not stored: %s', name, result.status if result.status != 'ok' else 'invalid body')
        return
    with db.settings_transaction():
        if _still_current(db, base):
            store(db, valid, base)


def _fresh(db, section: str, base: str) -> bool:
    """True when the section was fetched for this server within the contract refresh window."""
    entry = db.get_json_setting(CACHE_KEY, {}).get(section)
    if not isinstance(entry, dict) or entry.get('server') != base:
        return False
    fetched = parse_iso_utc(entry.get('at') or '')
    return fetched is not None and utc_now() - fetched < community_contract.REFRESH_AFTER


def refresh(db, client=community_client) -> None:
    """Fetch the sponsor list and the stats when receiving is on and the server has the routes; never raises."""
    if not community_consent.is_receiving(db) or not community_contract.server_supports(db, REQUIRED_CONTRACT):
        return
    base = community_consent.server_url(db)
    for name, fetch, validate, store in (
            ('sponsors', lambda b: client.get_sponsors(b), validate_sponsors, _store_sponsors),
            ('stats', lambda b: client.get_stats(b), validate_stats, _store_stats)):
        try:
            if _fresh(db, name, base):
                continue
            _fetch_and_store(db, base, name, fetch, validate, store)
        except Exception as exc:  # noqa: BLE001 - a display cache must never fail a sync
            logger.warning('AdSieve network fetch failed: %s', type(exc).__name__)


def _served(db, section: str) -> tuple[str, dict | None]:
    """(status, the stored entry when it was fetched for the current server); the entry is None unless ok."""
    if not community_consent.is_receiving(db):
        return STATUS_SYNC_OFF, None
    if community_contract.stored_contract(db) is None:
        return STATUS_NOT_FETCHED, None
    if not community_contract.server_supports(db, REQUIRED_CONTRACT):
        return STATUS_TOO_OLD, None
    entry = db.get_json_setting(CACHE_KEY, {}).get(section)
    if isinstance(entry, dict) and entry.get('server') == community_consent.server_url(db) and entry.get('at'):
        return STATUS_OK, entry
    return STATUS_NOT_FETCHED, None


def cached_sponsors(db) -> tuple[str, str | None, list[dict]]:
    """(status, fetched_at, rows)."""
    status, entry = _served(db, 'sponsors')
    return (status, entry['at'], db.get_community_sponsors()) if entry else (status, None, [])


def _local_ids(db) -> dict[str, int]:
    """Canonical key of every local sponsor name and alias -> its lowest sponsor id."""
    ids: dict[str, int] = {}
    for sponsor in sorted(db.get_known_sponsors(active_only=False), key=lambda s: s['id']):
        try:
            aliases = json.loads(sponsor.get('aliases') or '[]')
        except (TypeError, ValueError):
            aliases = []
        for name in [sponsor.get('name'), *(aliases if isinstance(aliases, list) else [])]:
            key = canonical_sponsor_key(name) if isinstance(name, str) else ''
            if key:
                ids.setdefault(key, sponsor['id'])
    return ids


def sponsors_view(db) -> dict:
    """The sponsor list route body."""
    status, fetched, rows = cached_sponsors(db)
    local = _local_ids(db) if rows else {}
    sponsors = [{
        'name': r['name'], 'aliases': r['aliases'], 'patterns': r['patterns'], 'seed': r['seed'],
        'localSponsorId': min((local[k] for k in r['keys'] if k in local), default=None),
    } for r in rows]
    return {'status': status, 'fetchedAt': fetched, 'sponsors': sponsors}


def stats_view(db) -> dict:
    """The network stats route body."""
    status, entry = _served(db, 'stats')
    body = entry.get('body') if entry else None
    if not isinstance(body, dict):
        return {'status': STATUS_NOT_FETCHED if status == STATUS_OK else status, 'fetchedAt': None, 'stats': None}
    # active_users is optional: a stats copy stored by 2.104.11 has no such key.
    return {'status': status, 'fetchedAt': entry['at'],
            'stats': {out: body.get(key) if key == 'active_users' else body[key] for key, out in _STATS_VIEW_KEYS}}


def spellings_by_key(db) -> dict[str, str]:
    """Canonical key of every network sponsor name and alias -> the network's display name; empty when not served."""
    index: dict[str, str] = {}
    for row in cached_sponsors(db)[2]:
        for key in row['keys']:
            index.setdefault(key, row['name'])
    return index
