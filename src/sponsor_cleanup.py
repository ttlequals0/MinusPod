"""Sponsor-name review for Pattern Cleanup: selection, prompt, validation, approve, reject and undo.

A proposal renames a sponsor row, merges it into another row as an alias, or marks it as not a sponsor.
Rows and states mirror pattern_cleanup_suggestions; the model's output is checked against the database
when it is stored and again when it is approved.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
from functools import lru_cache

from rapidfuzz import fuzz, process

from brand_matchers import normalize_aliases
from cleanup_shared import (
    MAX_REASONS, MIN_CONFIDENCE, SuggestionNotFoundError, SuggestionStaleError, SuggestionStateError, short,
)
from community_text_rules import MAX_ALIASES, validate_sponsor_name
from pattern_cleanup_hash import INVALID_MARKER
from sponsor_normalize import find_known_sponsor, sanitize_sponsor_name
from sponsor_service import SEED_SPONSORS
from utils.community_tags import sponsor_seed
from utils.json_fields import decode_json_list
from utils.pattern_catalog import invalidate_pattern_catalog_scope
from utils.time import utc_now_iso

KIND_RENAME = 'sponsor_rename'
KIND_MERGE = 'sponsor_merge'
KIND_NOT_SPONSOR = 'sponsor_not_sponsor'
KINDS = (KIND_RENAME, KIND_MERGE, KIND_NOT_SPONSOR)
_ACTION_KIND = {'rename': KIND_RENAME, 'merge': KIND_MERGE, 'not_sponsor': KIND_NOT_SPONSOR}

MAX_SAMPLES = 3
SAMPLE_CHARS = 300
MAX_NEAREST = 3
NEAREST_MIN_SCORE = 80
_STATE_FIELDS = ('id', 'name', 'aliases', 'tags', 'is_active', 'origin')

SPONSOR_SYSTEM_PROMPT = """You review one sponsor name that a podcast ad detector learned from transcripts.
Transcription errors are common, so a name can be a misspelling or mishearing of a real company.
Some rows are a podcast, a show host, a network or a production company and are not advertisers at all.
Two rows can be the same company under different names.

You are given the stored name, its aliases, the nearest names on a reference list of known sponsors,
and a few samples of the ad text stored for this sponsor.

Answer with one JSON object:
- action "keep": the name is a correct advertiser name. Use this when unsure.
- action "rename": the name is a misspelling or mishearing of a company. Put the corrected name in "name".
- action "merge": this row is the same company as another stored sponsor. Put that sponsor's exact name in "into".
- action "not_sponsor": the name is a show, host, network or other non-advertiser.
Also give "confidence" from 0 to 1 and up to five short "reasons".
Never invent a company the evidence does not support."""

SPONSOR_REVIEW_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["keep", *_ACTION_KIND]},
        "name": {"type": ["string", "null"]},
        "into": {"type": ["string", "null"]},
        "confidence": {"type": "number"},
        "reasons": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["action", "confidence"],
}


# Reference names

@lru_cache(maxsize=1)
def _seed_display_names() -> tuple[str, ...]:
    return tuple(dict.fromkeys(row['name'] for row in sponsor_seed()))


@lru_cache(maxsize=1)
def _seed_names_lower() -> frozenset[str]:
    return frozenset(
        ' '.join(name.split()).lower()
        for name in (*_seed_display_names(), *(row['name'] for row in SEED_SPONSORS)))


def is_protected(sponsor: dict) -> bool:
    """Seed-list names and sponsors made by community sync are never renamed, merged away or retired here.

    Startup seeding re-adds a seed name that is missing, and a sync re-creates a synced name and re-links its patterns.
    """
    return (sponsor.get('origin') is not None
            or ' '.join((sponsor.get('name') or '').split()).lower() in _seed_names_lower())


def nearest_seed_names(name: str, limit: int = MAX_NEAREST) -> list[str]:
    hits = process.extract(name, _seed_display_names(), scorer=fuzz.WRatio, limit=limit,
                           score_cutoff=NEAREST_MIN_SCORE)
    return [hit[0] for hit in hits]


# Sponsor views and selection

def _tags(value) -> list[str]:
    return [t for t in (decode_json_list(value) or []) if isinstance(t, str)]


def _view(row: dict) -> dict:
    return {**row, 'aliases': normalize_aliases(row.get('aliases')), 'tags': _tags(row.get('tags'))}


def get_sponsor(db, sponsor_id: int, conn=None) -> dict | None:
    rows = db.get_sponsor_cleanup_rows(sponsor_id=sponsor_id, conn=conn)
    return _view(rows[0]) if rows else None


def _state(sponsor: dict) -> dict:
    return {field: sponsor.get(field) for field in _STATE_FIELDS}


def review_hash(sponsor: dict) -> str:
    """Hash of what a review judged: the name, the aliases and the set of learned patterns."""
    raw = json.dumps([' '.join((sponsor.get('name') or '').split()).lower(),
                      sorted(a.strip().lower() for a in sponsor.get('aliases') or []),
                      sorted(sponsor.get('pattern_ids') or [])], ensure_ascii=True, separators=(',', ':'))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def select_sponsors(db, *, batch_size: int) -> list[dict]:
    """Sponsors due for review: local, active, with learned patterns, never reviewed first.

    A sponsor is skipped while its review hash matches its name, aliases and learned pattern ids;
    an unusable one is parked until a forced run. Seed-list and synced sponsors are not reviewed.
    """
    out = []
    for row in db.get_sponsor_cleanup_rows():
        sponsor = _view(row)
        if is_protected(sponsor):
            continue
        stamp = sponsor.get('cleanup_name_reviewed_hash')
        if stamp == INVALID_MARKER or stamp == review_hash(sponsor):
            continue
        out.append(sponsor)
        if len(out) >= batch_size:
            break
    return out


# Prompt

def build_prompt(db, sponsor: dict) -> str:
    """The stored name, its aliases, the nearest reference names and a small sample of pattern text."""
    near = nearest_seed_names(sponsor['name'])
    lines = [f"Sponsor name: {sponsor['name']}",
             f"Aliases: {', '.join(sponsor['aliases']) or 'none'}",
             f"Nearest names on the reference list: {', '.join(near) or 'none'}"]
    for i, text in enumerate(db.get_sponsor_pattern_samples(sponsor['id'], MAX_SAMPLES), 1):
        lines.append(f"\nPattern text sample {i}:\n<<<\n{' '.join(text.split())[:SAMPLE_CHARS]}\n>>>")
    return '\n'.join(lines)


# Validation of the model's answer

def _norm(text: str | None) -> str:
    return ' '.join((text or '').lower().split())


def _confidence(raw) -> float | None:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    try:
        value = float(raw)
    except OverflowError:
        return None
    return value if math.isfinite(value) and 0 <= value <= 1 else None


def _alias_ok(name: str) -> bool:
    return validate_sponsor_name(name, 'alias') is None


def _renamed_aliases(sponsor: dict, new_name: str) -> list[str] | None:
    """The alias list after a rename: the old name first, the new name dropped; None when it no longer fits."""
    if not _alias_ok(sponsor['name']):
        return None
    kept = [a for a in sponsor['aliases'] if _norm(a) not in (_norm(new_name), _norm(sponsor['name']))]
    aliases = [sponsor['name'], *kept]
    return aliases if len(aliases) <= MAX_ALIASES else None


def _merged_aliases(subject: dict, target: dict) -> tuple[list[str], list[str]] | None:
    """(target aliases after the merge, the aliases added); None when the result would be too long or the name unusable."""
    if not _alias_ok(subject['name']):
        return None
    have = {_norm(target['name']), *(_norm(a) for a in target['aliases'])}
    added = []
    for name in (subject['name'], *subject['aliases']):
        if _norm(name) not in have and _alias_ok(name):
            added.append(name)
            have.add(_norm(name))
    merged = [*target['aliases'], *added]
    return (merged, added) if len(merged) <= MAX_ALIASES else None


def _gained_tags(subject: dict, target: dict) -> list[str]:
    """Tags a merge adds to the kept sponsor."""
    return list(dict.fromkeys(t for t in subject['tags'] if t not in target['tags']))


def _check_rename(db, subject: dict, raw: dict) -> dict | None:
    name = raw.get('name')
    if not isinstance(name, str) or validate_sponsor_name(name) is not None:
        return None
    if sanitize_sponsor_name(name) != name or _norm(name) == _norm(subject['name']):
        return None
    # A name another row already holds is a merge, never a rename.
    if find_known_sponsor(db, name) not in (None, subject['id']):
        return None
    if _renamed_aliases(subject, name) is None:
        return None
    return {'payload': {'name': name}, 'touches': {subject['id']}}


def _check_merge(db, subject: dict, raw: dict, claimed: set) -> dict | None:
    into = raw.get('into')
    if not isinstance(into, str):
        return None
    target_id = find_known_sponsor(db, into)
    target = get_sponsor(db, target_id) if target_id is not None else None
    if target is None or target['id'] == subject['id'] or not target['is_active']:
        return None
    if claimed & {subject['id'], target['id']} or _merged_aliases(subject, target) is None:
        return None
    return {'payload': {'into_id': target['id'], 'into': target['name'],
                        'gained_tags': _gained_tags(subject, target)},
            'touches': {subject['id'], target['id']}}


def validate_review(db, sponsor: dict, raw, claimed: set | None = None) -> dict | None:
    """Gate the model's answer; None means unusable, a verdict with no kind means keep.

    `claimed` holds the sponsor ids already used by a proposal in this run, so no sponsor is
    changed twice and no merge can chain or loop; an accepted proposal adds its ids.
    """
    if not isinstance(raw, dict):
        return None
    confidence = _confidence(raw.get('confidence'))
    if confidence is None or confidence < MIN_CONFIDENCE:
        return None
    action = raw.get('action')
    action = action.strip().lower() if isinstance(action, str) else ''
    raw_reasons = raw.get('reasons') if isinstance(raw.get('reasons'), list) else []
    verdict = {'kind': None, 'payload': {}, 'confidence': round(confidence, 3),
               'reasons': [r for r in map(short, raw_reasons) if r][:MAX_REASONS]}
    if action == 'keep':
        return verdict
    claimed = set() if claimed is None else claimed
    if action not in _ACTION_KIND or is_protected(sponsor) or not sponsor.get('is_active'):
        return None
    if sponsor['id'] in claimed:
        return None
    if action == 'rename':
        found = _check_rename(db, sponsor, raw)
    elif action == 'merge':
        found = _check_merge(db, sponsor, raw, claimed)
    else:
        found = {'payload': {}, 'touches': {sponsor['id']}}
    if found is None:
        return None
    claimed.update(found['touches'])
    verdict.update(kind=_ACTION_KIND[action], payload=found['payload'])
    return verdict


# Storing

def store_proposal(db, run_id: int | None, sponsor: dict, verdict: dict, conn=None) -> int:
    """Store a validated proposal with the before state it was judged against; returns the suggestion id."""
    if conn is None:
        with db.transaction(immediate=True) as own:
            return store_proposal(db, run_id, sponsor, verdict, conn=own)
    before = {'sponsor': _state(sponsor)}
    target_id = verdict['payload'].get('into_id')
    if target_id is not None:
        before['target'] = _state(get_sponsor(db, target_id, conn=conn))
    return db.upsert_sponsor_cleanup_suggestion(
        run_id, sponsor['id'], verdict['kind'], verdict['confidence'], verdict['reasons'],
        verdict['payload'], before, conn=conn)


# Approve, reject, undo

def _load(db, conn, suggestion_id: int, required_status: str) -> dict:
    suggestion = db.get_sponsor_cleanup_suggestion(suggestion_id, conn=conn)
    if suggestion is None:
        raise SuggestionNotFoundError(f'suggestion {suggestion_id} not found')
    if suggestion['status'] != required_status:
        raise SuggestionStateError(
            f"suggestion {suggestion_id} is {suggestion['status']}, not {required_status}")
    return suggestion


_COMPARED = ('name', 'aliases', 'tags', 'is_active', 'origin')


def _same(current: dict | None, snapshot: dict | None) -> bool:
    return (current is not None and isinstance(snapshot, dict)
            and all(current.get(f) == snapshot.get(f) for f in _COMPARED))


def _plan(db, conn, suggestion: dict) -> dict | None:
    """The change to apply, or None when the sponsors differ from the review or the answer no longer validates."""
    before = suggestion.get('before') or {}
    subject = get_sponsor(db, suggestion['sponsor_id'], conn=conn)
    if not _same(subject, before.get('sponsor')):
        return None
    payload = suggestion.get('payload') or {}
    kind = suggestion['kind']
    target = None
    raw = {'confidence': 1.0}
    if kind == KIND_RENAME:
        raw.update(action='rename', name=payload.get('name'))
    elif kind == KIND_MERGE:
        target = get_sponsor(db, payload.get('into_id'), conn=conn) if isinstance(payload.get('into_id'), int) else None
        if not _same(target, before.get('target')):
            return None
        raw.update(action='merge', into=(target or {}).get('name'))
    elif kind == KIND_NOT_SPONSOR:
        raw.update(action='not_sponsor')
    else:
        return None
    verdict = validate_review(db, subject, raw)
    if verdict is None or verdict['kind'] != kind or (target and verdict['payload'].get('into_id') != target['id']):
        return None
    return {'subject': subject, 'target': target}


def _write_aliases(conn, sponsor_id: int, aliases: list[str]) -> None:
    conn.execute("UPDATE known_sponsors SET aliases = ? WHERE id = ?", (json.dumps(aliases), sponsor_id))


def _apply_rename(db, conn, suggestion: dict, plan: dict) -> dict:
    subject, new_name = plan['subject'], suggestion['payload']['name']
    aliases = _renamed_aliases(subject, new_name)
    conn.execute("UPDATE known_sponsors SET name = ?, aliases = ? WHERE id = ?",
                 (new_name, json.dumps(aliases), subject['id']))
    removed = [a for a in subject['aliases'] if _norm(a) == _norm(new_name)]
    return {'added_aliases': [subject['name']], 'removed_aliases': removed, 'after_aliases': aliases}


def _apply_merge(db, conn, suggestion: dict, plan: dict) -> dict:
    subject, target = plan['subject'], plan['target']
    merged, added = _merged_aliases(subject, target)
    tags = _gained_tags(subject, target)
    patterns = [r['id'] for r in conn.execute("SELECT id FROM ad_patterns WHERE sponsor_id = ? ORDER BY id", (subject['id'],))]
    corrections = [r['id'] for r in conn.execute(
        "SELECT id FROM pattern_corrections WHERE sponsor_id = ? ORDER BY id", (subject['id'],))]
    conn.execute("UPDATE ad_patterns SET sponsor_id = ? WHERE sponsor_id = ?", (target['id'], subject['id']))
    conn.execute("UPDATE pattern_corrections SET sponsor_id = ? WHERE sponsor_id = ?", (target['id'], subject['id']))
    conn.execute("UPDATE known_sponsors SET aliases = ?, tags = ? WHERE id = ?",
                 (json.dumps(merged), json.dumps([*target['tags'], *tags]), target['id']))
    conn.execute("UPDATE known_sponsors SET is_active = 0 WHERE id = ?", (subject['id'],))
    return {'moved_pattern_ids': patterns, 'moved_correction_ids': corrections,
            'added_aliases': added, 'added_tags': tags, 'after_aliases': merged}


def _apply_not_sponsor(db, conn, suggestion: dict, plan: dict) -> dict:
    conn.execute("UPDATE known_sponsors SET is_active = 0 WHERE id = ?", (plan['subject']['id'],))
    return {}


_APPLY = {KIND_RENAME: _apply_rename, KIND_MERGE: _apply_merge, KIND_NOT_SPONSOR: _apply_not_sponsor}


def _refresh_caches(db) -> None:
    """The catalog version moves with the table triggers; this drops the per-run catalog and cached sponsor lists."""
    invalidate_pattern_catalog_scope()
    db.note_sponsors_changed()


def _restore_stamp(conn, sponsor_id: int, applied: dict) -> None:
    """Put back the review stamp the sponsor had before the approval, so undo leaves the row as it was."""
    at, stamp = applied.get('review_stamp') or [None, None]
    conn.execute("UPDATE known_sponsors SET cleanup_name_reviewed_at = ?, cleanup_name_reviewed_hash = ? WHERE id = ?",
                 (at, stamp, sponsor_id))


def _stamp(db, conn, sponsor_id: int) -> None:
    current = get_sponsor(db, sponsor_id, conn=conn)
    if current is not None:
        db.stamp_sponsor_cleanup_reviewed(sponsor_id, review_hash(current), conn=conn)


def apply_suggestion(db, suggestion_id: int) -> dict:
    """Approve: apply the change in one transaction. A suggestion that no longer holds is cleared and refused."""
    applied = None
    with db.transaction(immediate=True) as conn:
        suggestion = _load(db, conn, suggestion_id, 'pending')
        plan = _plan(db, conn, suggestion)
        if plan is None:
            db.supersede_sponsor_cleanup_suggestion(suggestion_id, conn=conn)
        else:
            applied = _APPLY[suggestion['kind']](db, conn, suggestion, plan)
            applied['review_stamp'] = [plan['subject'].get('cleanup_name_reviewed_at'),
                                       plan['subject'].get('cleanup_name_reviewed_hash')]
            applied['after'] = _state(get_sponsor(db, plan['subject']['id'], conn=conn))
            if plan['target']:
                applied['after_target'] = _state(get_sponsor(db, plan['target']['id'], conn=conn))
            applied['applied_at'] = utc_now_iso()
            applied['applied_seq'] = time.time_ns()
            db.set_sponsor_cleanup_suggestion_status(suggestion_id, 'approved', applied=applied, conn=conn)
            touched = [plan['subject']['id'], *([plan['target']['id']] if plan['target'] else [])]
            db.supersede_pending_sponsor_suggestions(touched, conn=conn, keep_id=suggestion_id)
            _stamp(db, conn, plan['subject']['id'])
    if applied is None:
        raise SuggestionStaleError()
    _refresh_caches(db)
    return db.get_sponsor_cleanup_suggestion(suggestion_id)


def reject_suggestion(db, suggestion_id: int) -> dict:
    """Reject: leave the sponsors alone. A review of an unchanged sponsor is stamped so it is not asked again."""
    with db.transaction(immediate=True) as conn:
        suggestion = _load(db, conn, suggestion_id, 'pending')
        subject = get_sponsor(db, suggestion['sponsor_id'], conn=conn)
        db.set_sponsor_cleanup_suggestion_status(suggestion_id, 'rejected', conn=conn)
        if _same(subject, (suggestion.get('before') or {}).get('sponsor')):
            _stamp(db, conn, suggestion['sponsor_id'])
    return db.get_sponsor_cleanup_suggestion(suggestion_id)


def _has_later_approval(db, conn, suggestion: dict) -> bool:
    mine = (suggestion['applied'] or {}).get('applied_seq') or 0
    ids = {suggestion['sponsor_id'], (suggestion.get('payload') or {}).get('into_id')} - {None}
    return any(
        other['id'] != suggestion['id'] and ((other['applied'] or {}).get('applied_seq') or 0) >= mine
        for sid in ids for other in db.get_approved_sponsor_cleanup_suggestions(sid, conn=conn))


def _restore_aliases(current: list[str], applied: dict, before: list[str]) -> list[str]:
    """The pre-change list when nothing touched it since; otherwise this change's aliases taken out and put back."""
    if current == applied.get('after_aliases'):
        return list(before)
    added = {_norm(a) for a in applied.get('added_aliases') or []}
    kept = [a for a in current if _norm(a) not in added]
    return kept + [a for a in applied.get('removed_aliases') or [] if _norm(a) not in {_norm(k) for k in kept}]


def _undo_rename(db, conn, suggestion: dict, subject: dict) -> None:
    applied, before = suggestion['applied'], suggestion['before']['sponsor']
    if subject['name'] != suggestion['payload']['name'] or subject['is_active'] != before['is_active']:
        raise SuggestionStateError('the sponsor changed after this suggestion was applied')
    if db.find_sponsor_name_conflict(before['name'], exclude_id=subject['id'], conn=conn):
        raise SuggestionStateError(
            f"another sponsor now uses the name '{before['name']}'; rename or retire it, then undo again")
    conn.execute("UPDATE known_sponsors SET name = ?, aliases = ? WHERE id = ?",
                 (before['name'], json.dumps(_restore_aliases(subject['aliases'], applied, before['aliases'])),
                  subject['id']))


def _moved_still_on(conn, table: str, ids: list[int], sponsor_id: int) -> bool:
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        rows = conn.execute(
            f"SELECT sponsor_id FROM {table} WHERE id IN ({','.join('?' * len(chunk))})", chunk)  # noqa: S608
        if any(r['sponsor_id'] != sponsor_id for r in rows):
            return False
    return True


def _set_sponsor(conn, table: str, ids: list[int], sponsor_id: int) -> None:
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        conn.execute(f"UPDATE {table} SET sponsor_id = ? WHERE id IN ({','.join('?' * len(chunk))})",  # noqa: S608
                     (sponsor_id, *chunk))


def _undo_merge(db, conn, suggestion: dict, subject: dict) -> None:
    applied, before = suggestion['applied'], suggestion['before']
    target_id = suggestion['payload']['into_id']
    target = get_sponsor(db, target_id, conn=conn)
    patterns, corrections = applied.get('moved_pattern_ids') or [], applied.get('moved_correction_ids') or []
    if subject['is_active'] and target is not None:
        raise SuggestionStateError(
            f"'{subject['name']}' was turned back on after the merge; retire it again, then undo")
    if (target is None or subject['is_active'] or subject['name'] != before['sponsor']['name']
            or subject['aliases'] != before['sponsor']['aliases']
            or not _moved_still_on(conn, 'ad_patterns', patterns, target_id)
            or not _moved_still_on(conn, 'pattern_corrections', corrections, target_id)):
        raise SuggestionStateError('the sponsors changed after this suggestion was applied')
    _set_sponsor(conn, 'ad_patterns', patterns, subject['id'])
    _set_sponsor(conn, 'pattern_corrections', corrections, subject['id'])
    added_tags = applied.get('added_tags') or []
    untouched = target['tags'] == [*before['target']['tags'], *added_tags]
    tags = before['target']['tags'] if untouched else [t for t in target['tags'] if t not in added_tags]
    conn.execute("UPDATE known_sponsors SET aliases = ?, tags = ? WHERE id = ?",
                 (json.dumps(_restore_aliases(target['aliases'], applied, before['target']['aliases'])),
                  json.dumps(tags), target_id))
    conn.execute("UPDATE known_sponsors SET is_active = ? WHERE id = ?",
                 (before['sponsor']['is_active'], subject['id']))


def _undo_not_sponsor(db, conn, suggestion: dict, subject: dict) -> None:
    before = suggestion['before']['sponsor']
    if subject['is_active'] or subject['name'] != before['name']:
        raise SuggestionStateError('the sponsor changed after this suggestion was applied')
    conn.execute("UPDATE known_sponsors SET is_active = ? WHERE id = ?", (before['is_active'], subject['id']))


_UNDO = {KIND_RENAME: _undo_rename, KIND_MERGE: _undo_merge, KIND_NOT_SPONSOR: _undo_not_sponsor}


def undo_suggestion(db, suggestion_id: int) -> dict:
    """Undo an approved suggestion, restoring the rows and references it changed; refused when they changed since."""
    with db.transaction(immediate=True) as conn:
        suggestion = _load(db, conn, suggestion_id, 'approved')
        subject = get_sponsor(db, suggestion['sponsor_id'], conn=conn)
        if subject is None:
            raise SuggestionStateError('the sponsor no longer exists')
        if _has_later_approval(db, conn, suggestion):
            raise SuggestionStateError('undo the later approved suggestion on this sponsor first')
        _UNDO[suggestion['kind']](db, conn, suggestion, subject)
        db.set_sponsor_cleanup_suggestion_status(suggestion_id, 'undone', conn=conn)
        _restore_stamp(conn, suggestion['sponsor_id'], suggestion['applied'])
    _refresh_caches(db)
    return db.get_sponsor_cleanup_suggestion(suggestion_id)
