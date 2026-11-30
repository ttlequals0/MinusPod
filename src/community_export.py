"""Community pattern export pipeline.

Given a local pattern's id, runs quality gates, PII stripping, metadata stripping and sponsor
classification, and produces a JSON document in the community pattern format. Returns a structured dict the API layer hands to the frontend.

Pipeline:

1. Quality gates
2. Tag validation
3. PII strip (consumer emails by domain whitelist; phone numbers, keep
   toll-free, strip all else)
4. Metadata strip
5. Sponsor name classification (exact / alias / fuzzy / unknown)
6. Generate fresh fields (community_id, version=1, submitted_at,
   submitted_app_version)
7. JSON output
"""
from __future__ import annotations

import json
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import NamedTuple

from config import SEGMENT_CATEGORIES
from community_text_rules import MAX_ALIASES, clean, valid_language, validate_sponsor_name
from pattern_usage import is_unused
from utils.constants import MIN_BRAND_MATCH_CHARS, is_non_brand_name, names_the_show
from utils.language import get_pattern_language
from utils.text import word_boundary_re
from utils.community_tags import (
    BUNDLE_FORMAT,
    BUNDLE_VERSION,
    CONSUMER_EMAIL_DOMAINS,
    EMAIL_REGEX,
    PHONE_REGEX,
    app_version,
    is_tollfree,
    valid_tags,
)

logger = logging.getLogger('podcast.community_export')

MIN_TEXT_LEN = 50
MAX_TEXT_LEN = 3500
MAX_DURATION_SECONDS = 120
SHOW_TIER_CATEGORIES = ('intro', 'outro', 'recap', 'interaction')
NAMED_PROMO_CATEGORIES = ('cross_promo', 'self_promo')


class ExportError(Exception):
    """Raised when a pattern fails the export pipeline."""

    def __init__(self, reasons: list[str]):
        super().__init__('; '.join(reasons))
        self.reasons = reasons



def _strip_emails(text: str) -> str:
    """Strip consumer-domain emails from a text body; business addresses (not in CONSUMER_EMAIL_DOMAINS) are kept."""
    def _sub(m: re.Match) -> str:
        domain = m.group(2).lower()
        if domain in CONSUMER_EMAIL_DOMAINS:
            return '[email]'
        return m.group(0)

    return EMAIL_REGEX.sub(_sub, text)


def _strip_phones(text: str) -> str:
    """Strip non-toll-free phone numbers from a text body."""
    def _sub(m: re.Match) -> str:
        phone = m.group(0)
        return phone if is_tollfree(phone) else '[phone]'

    return PHONE_REGEX.sub(_sub, text)


def strip_pii(text: str) -> str:
    """Apply email + phone PII stripping in order."""
    if not text:
        return text
    return _strip_phones(_strip_emails(text))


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


def compile_brand_matchers(rows: list[dict]) -> dict:
    """Word-boundary matcher per sponsor row, by canonical name. Short and junk names are left out.

    Lookarounds, not \\b, which never matches a brand ending in punctuation; whitespace-stripped
    variants let a 'State Farm' row match 'statefarm'.
    """
    compiled = {}
    for row in rows:
        name = row['name']
        if len(name) < MIN_BRAND_MATCH_CHARS or is_non_brand_name(name):
            continue
        pattern = word_boundary_re(
            variant for variant in brand_match_candidates(row) if len(variant) >= MIN_BRAND_MATCH_CHARS)
        if pattern is not None:
            compiled[name] = pattern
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


def _names_contain(a: str, b: str) -> bool:
    """Whether either name holds the other as whole words, case-folded."""
    a, b = a.lower(), b.lower()
    return bool(word_boundary_re([a]).search(b) or word_boundary_re([b]).search(a))


def _foreign_advertisers(text: str, declared: list[str], own_names: tuple, scan: BrandScan) -> list[str]:
    """Other advertisers read in `text`, by the test pattern learning uses.

    The show's own name and network are not advertisers, and a name that holds the pattern's own
    name (or the reverse) is the same advertiser.
    """
    # split_planning imports this module, so the import stays local.
    from split_planning import contaminating_brands

    by_name = {row['name']: row for row in scan.rows}
    foreign = []
    for name in contaminating_brands(text, {n.lower() for n in declared if n}, scan.rows, scan.patterns):
        names = [name, *normalize_aliases(by_name[name].get('aliases'))]
        if any(names_the_show(n, own) for n in names for own in own_names):
            continue
        if any(_names_contain(n, d) for n in names for d in declared if n):
            continue
        foreign.append(name)
    return foreign


def _gate_category(pattern: dict) -> str:
    """The category the gates apply; unset or unknown counts as a sponsor read."""
    category = pattern.get('category')
    if category in SHOW_TIER_CATEGORIES or category in NAMED_PROMO_CATEGORIES:
        return category
    return 'sponsor'


def _promo_name(pattern: dict, sponsors: list[dict], override: dict | None) -> tuple[str | None, list[str]]:
    """The name and aliases a cross or self promo is checked against; the sponsor row is optional."""
    row = next((s for s in sponsors if s['id'] == pattern.get('sponsor_id')), None)
    name = ((override or {}).get('sponsor') or '').strip() or pattern.get('sponsor') or (row or {}).get('name')
    aliases = (override or {}).get('sponsor_aliases')
    if aliases is None:
        same_row = row and (name or '').lower() == (row.get('name') or '').lower()
        aliases = normalize_aliases(row.get('aliases')) if same_row else []
    return name, list(aliases)


def _promo_name_reasons(pattern: dict, sponsors: list[dict], text: str, override: dict | None) -> list[str]:
    name, aliases = _promo_name(pattern, sponsors, override)
    if not name:
        return ['name is required']
    reasons = []
    if len(aliases) > MAX_ALIASES:
        reasons.append(f'more than {MAX_ALIASES} sponsor aliases')
    for i, value in enumerate([name] + aliases):
        reason = validate_sponsor_name(value, 'name' if i == 0 else 'name alias')
        if reason:
            reasons.append(reason)
    name_re = word_boundary_re([name] + aliases)
    if name_re is None or not name_re.search(text):
        reasons.append('name (or any alias) does not appear in text_template')
    return reasons


def _quality_gates(
    pattern: dict,
    sponsors: list[dict],
    override: dict | None = None,
    scan: BrandScan | None = None,
    own_names: tuple = (),
) -> list[str]:
    """Run quality gates. Returns a list of failure reasons (empty = pass)."""
    reasons: list[str] = []
    text = clean(pattern.get('text_template') or '')

    if len(text) < MIN_TEXT_LEN:
        reasons.append(f'text_template too short ({len(text)} < {MIN_TEXT_LEN})')
    if len(text) > MAX_TEXT_LEN:
        reasons.append(f'text_template too long ({len(text)} > {MAX_TEXT_LEN})')

    duration = pattern.get('avg_duration') or 0
    if duration and duration > MAX_DURATION_SECONDS:
        reasons.append(f'avg_duration too long ({duration:.0f}s > {MAX_DURATION_SECONDS}s)')

    fp = pattern.get('false_positive_count') or 0
    cc = pattern.get('confirmation_count') or 0
    if fp > cc:
        reasons.append(f'false_positive_count ({fp}) > confirmation_count ({cc})')

    if not valid_language(pattern.get('source_language')):
        reasons.append('language unknown')

    if pattern.get('category') and pattern['category'] not in SEGMENT_CATEGORIES:
        return reasons + [f"unknown category: {pattern['category']}"]

    category = _gate_category(pattern)
    if category in SHOW_TIER_CATEGORIES:
        return reasons

    if category in NAMED_PROMO_CATEGORIES:
        return reasons + _promo_name_reasons(pattern, sponsors, text, override)

    sponsor_id = pattern.get('sponsor_id')
    if not sponsor_id:
        reasons.append('sponsor_id is required')
        return reasons

    sponsor_row = next((s for s in sponsors if s['id'] == sponsor_id), None)
    if not sponsor_row:
        reasons.append('sponsor not found')
        return reasons

    # Per-export override: the contributor refined the sponsor in the Export dialog. Re-run the
    # sponsor-in-text check on the overridden values so an edit that strips the brand name from the
    # text fails the gate like the original would.
    if override:
        override_name = (override.get('sponsor') or '').strip() or None
        override_aliases = override.get('sponsor_aliases')
    else:
        override_name = None
        override_aliases = None

    sponsor_name = override_name if override_name else sponsor_row['name']
    if override_aliases is not None:
        declared_aliases = list(override_aliases)
    else:
        declared_aliases = normalize_aliases(sponsor_row.get('aliases'))
    sponsor_names = [sponsor_name] + declared_aliases
    if len(declared_aliases) > MAX_ALIASES:
        reasons.append(f'more than {MAX_ALIASES} sponsor aliases')
    for i, name in enumerate(sponsor_names):
        reason = validate_sponsor_name(name, 'sponsor' if i == 0 else 'sponsor alias')
        if reason:
            reasons.append(reason)

    name_re = word_boundary_re(sponsor_names)
    if name_re is None or not name_re.search(text):
        reasons.append('sponsor name (or any alias) does not appear in text_template')

    foreign = _foreign_advertisers(text, sponsor_names, own_names, scan or brand_scan(sponsors))
    if foreign:
        reasons.append(f'foreign sponsor names appear in text: {", ".join(foreign[:3])}')

    return reasons


def _validate_tags(pattern: dict, sponsor_row: dict, override: dict | None = None) -> list[str]:
    """Reject any tag not in VALID_TAGS."""
    bad: list[str] = []
    vt = valid_tags()
    if override and override.get('sponsor_tags') is not None:
        # Refuse to coerce a non-list (`list("universal")` would explode into single chars and yield
        # nonsense "unknown tag" rejections). The route layer filters allowed fields; this is defense in depth.
        raw_tags = override['sponsor_tags']
        tags = list(raw_tags) if isinstance(raw_tags, list) else []
    else:
        try:
            tags = json.loads(sponsor_row.get('tags') or '[]')
        except (TypeError, ValueError):
            tags = []
    for t in tags or []:
        if t not in vt:
            bad.append(t)
    return [f'unknown tag: {t}' for t in bad]


def _classify_sponsor(sponsor_name: str, sponsors: list[dict]) -> str:
    """Classify how the sponsor maps to the seed list: exact|alias|fuzzy|unknown."""
    if not sponsor_name:
        return 'unknown'
    lname = sponsor_name.lower()
    for s in sponsors:
        if s.get('name', '').lower() == lname:
            return 'exact'
        try:
            aliases = json.loads(s.get('aliases') or '[]')
        except (TypeError, ValueError):
            aliases = []
        for a in aliases or []:
            if a.lower() == lname:
                return 'alias'
    # Cheap fuzzy: substring match in either direction.
    for s in sponsors:
        nm = s.get('name', '').lower()
        if nm and (nm in lname or lname in nm):
            return 'fuzzy'
    return 'unknown'


def _safe_parse_variants(value) -> list[str]:
    """Decode the JSON-encoded intro/outro_variants column into a list[str].

    Older `text_pattern_matcher.py` paths pre-encoded the list with `json.dumps` before
    `Database.create_ad_pattern` encoded it again, so existing rows hold a double-encoded value that one
    `json.loads` turns into a string. Detect that by decoding a second time when the first returned a
    string. Idempotent on correctly-encoded rows.
    """
    if not value:
        return []
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError):
        return []
    if isinstance(parsed, str):
        try:
            parsed = json.loads(parsed)
        except (TypeError, ValueError):
            return []
    if not isinstance(parsed, list):
        return []
    return [v for v in parsed if isinstance(v, str)]


def _strip_metadata(pattern: dict, sponsor_row: dict) -> dict:
    """Build the export payload, omitting fields the plan lists as stripped."""
    intro_variants = _safe_parse_variants(pattern.get('intro_variants'))
    outro_variants = _safe_parse_variants(pattern.get('outro_variants'))
    try:
        sponsor_tags = json.loads(sponsor_row.get('tags') or '[]')
    except (TypeError, ValueError):
        sponsor_tags = []
    try:
        sponsor_aliases = json.loads(sponsor_row.get('aliases') or '[]')
    except (TypeError, ValueError):
        sponsor_aliases = []

    text_template = clean(strip_pii(pattern.get('text_template') or ''))
    intro_variants = [clean(strip_pii(v)) for v in intro_variants]
    outro_variants = [clean(strip_pii(v)) for v in outro_variants]

    # Community patterns travel without a podcast_id / network_id, so a 'podcast' or 'network' scope
    # would never match on the receiver. Receiver eligibility is sponsor tags vs the podcast's tag set
    # (text_pattern_matcher._filter_patterns_by_scope), not the legacy scope column. Force global here.

    payload = {
        'scope': 'global',
        'text_template': text_template,
        'intro_variants': intro_variants,
        'outro_variants': outro_variants,
        'avg_duration': pattern.get('avg_duration'),
        'sponsor': sponsor_row.get('name'),
        'sponsor_aliases': sponsor_aliases,
        'sponsor_tags': sponsor_tags,
        'source_language': pattern.get('source_language'),
    }
    # Segment category (#565) only when set. Emitting an explicit null would
    # re-import as a present-and-None category, the representation the pattern
    # read layer exists to keep out; a missing key defaults to 'sponsor'.
    if pattern.get('category'):
        payload['category'] = pattern['category']
    return payload


def build_export_payload(
    pattern: dict,
    sponsors: list[dict],
    override: dict | None = None,
    scan: BrandScan | None = None,
    own_names: tuple = (),
) -> dict:
    """Run the full pipeline and return the JSON payload + sponsor classification.

    `scan` and `own_names` (the show's title and network) let a bundle run share one compiled sponsor scan.
    """
    sponsor_id = pattern.get('sponsor_id')
    sponsor_row = next((s for s in sponsors if s['id'] == sponsor_id), None)
    category = _gate_category(pattern)
    show_tier = category in SHOW_TIER_CATEGORIES

    failures = _quality_gates(pattern, sponsors, override=override, scan=scan, own_names=own_names)
    if sponsor_row and not show_tier:
        failures.extend(_validate_tags(pattern, sponsor_row, override=override))
    if failures:
        raise ExportError(failures)

    if show_tier:
        sponsor_row = {}
    elif category in NAMED_PROMO_CATEGORIES:
        name, aliases = _promo_name(pattern, sponsors, override)
        sponsor_row = {'name': name, 'aliases': json.dumps(aliases), 'tags': (sponsor_row or {}).get('tags') or '[]'}
    payload = _strip_metadata(pattern, sponsor_row)
    if show_tier:
        payload['tier_limit'] = 'show'

    if override and not show_tier:
        # `or '').strip()` matches _quality_gates: an empty or whitespace-only sponsor override means
        # "no override", so the payload mirrors the gate's view. Aliases / tags only apply when the
        # override is a list (strings would silently coerce to chars).
        sponsor_override = (override.get('sponsor') or '').strip()
        if sponsor_override:
            payload['sponsor'] = sponsor_override
        raw_aliases = override.get('sponsor_aliases')
        if isinstance(raw_aliases, list):
            payload['sponsor_aliases'] = list(raw_aliases)
        raw_tags = override.get('sponsor_tags')
        if isinstance(raw_tags, list):
            payload['sponsor_tags'] = list(raw_tags)

    sponsor_match = _classify_sponsor(payload['sponsor'], sponsors)

    payload.update({
        'community_id': str(uuid.uuid4()),
        'version': 1,
        'submitted_at': datetime.now(timezone.utc).isoformat(),
        'submitted_app_version': app_version(),
        'sponsor_match': sponsor_match,
    })
    return payload


def _sponsor_name_for(pattern: dict, sponsors: list[dict]) -> str | None:
    sponsor_id = pattern.get('sponsor_id')
    if sponsor_id is None:
        return None
    row = next((s for s in sponsors if s['id'] == sponsor_id), None)
    return row.get('name') if row else None


def _readiness_warnings(pattern: dict, payload: dict) -> list[dict]:
    """Non-blocking findings for a pattern that is ready: `[{code, message}]` with a stable snake_case code."""
    return []


def _learned_language(db, slug: str | None, cache: dict) -> str | None:
    """The language learning would stamp for this feed; None for 'auto' or empty."""
    if slug not in cache:
        cache[slug] = (get_pattern_language(db, slug=slug) or '').strip().lower() or None
    return cache[slug]


def _own_show_names(db, slug: str | None, cache: dict) -> tuple:
    """The show's title and effective network name; empty for a pattern with no podcast."""
    if slug not in cache:
        row = (db.get_podcast_row(slug) if slug else None) or {}
        names = (row.get('title'), row.get('network_id_override') or row.get('network_id'))
        cache[slug] = tuple(n.strip() for n in names if isinstance(n, str) and n.strip())
    return cache[slug]


def build_bundle(
    pattern_ids: list[int],
    db,
    overrides: dict[int, dict] | None = None,
    *,
    unused_days: int,
) -> tuple[dict, list[dict], list[dict], list[dict]]:
    """Run the export pipeline on each id and produce one bundle JSON.

    `overrides` maps pattern id -> partial field dict forwarded to build_export_payload (e.g. a corrected
    sponsor name). `unused_days` is the Pattern Cleanup window for leaving out long-unused patterns.
    Returns (bundle_payload, rejected, warnings, omitted):
    - `rejected`: `{id, sponsor, reasons:[str]}` for patterns that failed pre-flight.
    - `warnings`: `{id, sponsor, warnings:[{code, message}]}` for ready patterns with non-blocking findings.
    - `omitted`: `{id, reason}` ('disabled' or 'unused') for patterns left out of the list, not rejected.
    """
    sponsors = db.get_known_sponsors(active_only=False)
    scan = brand_scan(sponsors)
    show_names: dict = {}
    patterns_by_id = db.get_ad_patterns_by_ids(pattern_ids)
    ready: list[dict] = []
    rejected: list[dict] = []
    warnings: list[dict] = []
    omitted: list[dict] = []
    languages: dict = {}
    for pid in pattern_ids:
        pattern = patterns_by_id.get(pid)
        if not pattern:
            rejected.append({'id': pid, 'sponsor': None, 'reasons': ['pattern not found']})
            continue
        if (pattern.get('source') or 'local') != 'local':
            rejected.append({
                'id': pid,
                'sponsor': _sponsor_name_for(pattern, sponsors),
                'reasons': [f"pattern source is '{pattern.get('source')}', only 'local' can be submitted"],
            })
            continue
        if not pattern.get('is_active', 1):
            omitted.append({'id': pid, 'reason': 'disabled'})
            continue
        if is_unused(pattern, unused_days):
            omitted.append({'id': pid, 'reason': 'unused'})
            continue
        if not (pattern.get('source_language') or '').strip():
            # Copy so the stored row stays untouched; the language goes into the payload only.
            pattern = {**pattern, 'source_language': _learned_language(db, pattern.get('podcast_id'), languages)}
        try:
            override = (overrides or {}).get(pid)
            payload = build_export_payload(
                pattern, sponsors, override=override, scan=scan,
                own_names=_own_show_names(db, pattern.get('podcast_id'), show_names))
        except ExportError as e:
            rejected.append({
                'id': pid,
                'sponsor': _sponsor_name_for(pattern, sponsors),
                'reasons': list(e.reasons),
            })
            continue
        ready.append(payload)
        found = _readiness_warnings(pattern, payload)
        if found:
            warnings.append({'id': pid, 'sponsor': _sponsor_name_for(pattern, sponsors), 'warnings': found})
    bundle = {
        'format': BUNDLE_FORMAT,
        'bundle_version': BUNDLE_VERSION,
        'submitted_at': datetime.now(timezone.utc).isoformat(),
        'submitted_app_version': app_version(),
        'pattern_count': len(ready),
        'patterns': ready,
    }
    return bundle, rejected, warnings, omitted
