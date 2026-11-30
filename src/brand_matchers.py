"""Brand-name matchers shared by sponsor lookup, pattern learning and the readiness check."""
from __future__ import annotations

import json
from typing import NamedTuple

from utils.constants import MIN_BRAND_MATCH_CHARS, is_non_brand_name
from utils.text import word_boundary_re


def normalize_aliases(value) -> list[str]:
    """Accept aliases as either a list (CSV-derived seed) or a JSON string
    (DB rows). Return a plain list of non-empty strings."""
    if isinstance(value, list):
        return [str(a) for a in value if a]
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return []
        if isinstance(parsed, list):
            return [str(a) for a in parsed if a]
    return []


def brand_match_candidates(sponsor_row: dict | None) -> set:
    """Lowercased sponsor name and aliases plus whitespace-stripped variants, for brand matching.

    The stripped forms let a sponsor stored as 'statefarm' match 'State Farm' and vice versa.
    Empty set when sponsor_row is missing or has no name.
    """
    if not sponsor_row:
        return set()
    name = (sponsor_row.get('name') or '').strip()
    if not name:
        return set()
    candidates = {name.lower()}
    no_ws = name.replace(' ', '').lower()
    if no_ws:
        candidates.add(no_ws)
    for alias in normalize_aliases(sponsor_row.get('aliases')):
        if not alias:
            continue
        candidates.add(alias.lower())
        alias_no_ws = alias.replace(' ', '').lower()
        if alias_no_ws:
            candidates.add(alias_no_ws)
    return candidates


def count_brand_occurrences(text: str, sponsor_row: dict | None) -> int:
    """Maximum case-insensitive substring count of the sponsor's name or any alias against `text`.

    Whitespace-stripped variants count too ('statefarm' vs 'State Farm'). Returns 0 when sponsor_row is
    missing, has no name/aliases, or no variant appears. The 2.5.13 pattern-correctness guard rejects
    patterns where the count is <2.
    """
    if not text:
        return 0
    candidates = brand_match_candidates(sponsor_row)
    if not candidates:
        return 0
    text_lower = text.lower()
    return max((text_lower.count(c) for c in candidates), default=0)


def first_brand_occurrence(text: str, sponsor_row: dict | None) -> int | None:
    """Earliest offset of any brand variant in `text`, or None when absent."""
    if not text:
        return None
    candidates = brand_match_candidates(sponsor_row)
    lowered = text.lower()
    hits = [p for p in (lowered.find(c) for c in candidates) if p >= 0]
    return min(hits) if hits else None


def brand_match_terms(row: dict) -> list[str]:
    """The name variants compile_brand_matchers matches for `row`; empty for a short or junk name."""
    name = row['name']
    if len(name) < MIN_BRAND_MATCH_CHARS or is_non_brand_name(name):
        return []
    return [variant for variant in brand_match_candidates(row) if len(variant) >= MIN_BRAND_MATCH_CHARS]


def compile_brand_matchers(rows: list[dict]) -> dict:
    """Word-boundary matcher per sponsor row, by canonical name. Short and junk names are left out.

    Lookarounds, not \\b, which never matches a brand ending in punctuation; whitespace-stripped
    variants let a 'State Farm' row match 'statefarm'.
    """
    compiled = {}
    for row in rows:
        pattern = word_boundary_re(brand_match_terms(row))
        if pattern is not None:
            compiled[row['name']] = pattern
    return compiled


def get_sponsor_row_or_stub(db, sponsor):
    """Return the known-sponsor row for `sponsor`, or a name-only stub ({'name': sponsor, 'aliases': '[]'})
    when there is no DB or stored sponsor, so brand matching still works against the bare string.
    """
    if db:
        row = db.get_known_sponsor_by_name(sponsor)
        if row:
            return row
    return {'name': sponsor, 'aliases': '[]'}


def declared_sponsor_names_lower(sponsor_row: dict | None) -> set:
    """Return the lowercased name + aliases set for a known_sponsors row (empty when missing or nameless).

    Callers can pass this straight to find_foreign_sponsors as `declared_names_lower`.
    """
    if not sponsor_row:
        return set()
    name = (sponsor_row.get('name') or '').lower()
    declared = {name} if name else set()
    for alias in normalize_aliases(sponsor_row.get('aliases')):
        if alias:
            declared.add(alias.lower())
    return declared


def find_foreign_sponsors(
    text: str,
    declared_names_lower: set,
    sponsors: list[dict],
    *,
    require_active: bool = False,
) -> list[str]:
    """Return canonical names of sponsors whose name or any alias appears in `text` on a word boundary.

    Rows whose own name/alias matches `declared_names_lower` are excluded; lookups are case-insensitive.
    `declared_names_lower` should hold every lowercased name you consider "us" (the declared sponsor plus
    aliases). Seed rows sharing an alias with the declared sponsor are skipped too, so the canonical name
    alone suffices when the seed list is authoritative.
    """
    if not text:
        return []
    text_l = text.lower()
    foreign: list[str] = []
    for s in sponsors:
        if require_active and not s.get('is_active'):
            continue
        name = s.get('name') or ''
        name_l = name.lower()
        if not name_l:
            continue
        candidates = [name_l] + [a.lower() for a in normalize_aliases(s.get('aliases'))]
        if any(c in declared_names_lower for c in candidates):
            continue
        # Lookarounds, not \b: a brand ending in punctuation ("Liquid I.V.")
        # has no word boundary after it and \b would never match it.
        pattern = word_boundary_re(candidates)
        if pattern is not None and pattern.search(text_l):
            foreign.append(name)
    return foreign


class BrandScan(NamedTuple):
    """The active sponsors another-advertiser checks run against, compiled once per run."""
    rows: list
    patterns: dict


def brand_scan(sponsors: list[dict]) -> BrandScan:
    patterns = compile_brand_matchers([s for s in sponsors if s.get('is_active')])
    rows = [s for s in sponsors if s.get('is_active') and s['name'] in patterns]
    return BrandScan(rows, patterns)
