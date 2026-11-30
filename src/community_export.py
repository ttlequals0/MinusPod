"""Community pattern readiness check.

Given a local pattern's id, runs the quality gates, strips personal data and local metadata, classifies the
sponsor against the seed list and returns the payload together with non-blocking warnings.

Pipeline:

1. Quality gates (text, language, category, sponsor, foreign advertisers)
2. Tag validation
3. PII strip (consumer emails by domain whitelist; phone numbers, keep
   toll-free, strip all else)
4. Metadata strip
5. Sponsor name classification (exact / alias / fuzzy / unknown)
6. Generate fresh fields (community_id, version=1, submitted_at,
   submitted_app_version)
7. Readiness warnings (long, new sponsor, missing tag, foreign domain, ragged edges, episode specific)
"""
from __future__ import annotations

import json
import logging
import re
import unicodedata
import uuid
from functools import lru_cache
from datetime import datetime, timezone

from brand_contamination import contaminating_brands
from brand_matchers import BrandScan, brand_scan, normalize_aliases
from config import SEGMENT_CATEGORIES
from community_text_rules import MAX_ALIASES, clean, valid_language, validate_sponsor_name
from pattern_usage import is_unused
from sponsor_service import foreign_domain_labels
from utils.constants import canonical_sponsor, names_the_show
from utils.language import get_pattern_language
from utils.text import word_boundary_re
from utils.community_tags import (
    BUNDLE_FORMAT,
    BUNDLE_VERSION,
    CANONICAL_MONTHS,
    CONSUMER_EMAIL_DOMAINS,
    EMAIL_REGEX,
    PHONE_REGEX,
    app_version,
    is_tollfree,
    sponsor_seed,
    valid_tags,
)

logger = logging.getLogger('podcast.community_export')

MIN_TEXT_LEN = 50
MAX_TEXT_LEN = 3500
LONG_DURATION_SECONDS = 120
MAX_DURATION_SECONDS = 300
SHOW_TIER_CATEGORIES = ('intro', 'outro', 'recap', 'interaction')
NAMED_PROMO_CATEGORIES = ('cross_promo', 'self_promo')
EPISODE_SPECIFIC_CATEGORIES = ('intro', 'outro')
# Words that open a clause rather than a sentence.
FRAGMENT_START_WORDS = frozenset({'and', 'but', 'or', 'nor', 'because', 'which', 'whose', 'then', 'of'})
# Full stops, question and exclamation marks of Latin, CJK, Indic, Arabic, Armenian, Ethiopic and Khmer text.
SENTENCE_END_CHARS = frozenset('.!?\u2026\u3002\uff01\uff1f\uff0e\uff61\u0964\u0965\u06d4\u061f\u0589\u1362\u1367\u1368'
                               '\u104b\u17d4\u17d5\u203c\u2047\u2048\u2049\u05c3\u037e\u055e')
# Only the capitalized "May" is a month, so "may 3 differ" is not a date.
_MONTH_NAMES = '|'.join('(?-i:May)' if m == 'may' else m for m in sorted(CANONICAL_MONTHS, key=len, reverse=True))
_EPISODE_RE = re.compile(
    r'(?:\b(?:episodes?|ep|episodio|\u00e9pisode|folge|aflevering|odcinek)\.?\s*#?\s*\d|(?<!\w)#\d{2,})',
    re.IGNORECASE)
_DATE_RE = re.compile(
    rf'\b(?:(?:{_MONTH_NAMES})\.?\s+\d{{1,2}}(?:st|nd|rd|th)?\b|\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?(?:{_MONTH_NAMES})\b'
    rf'|(?:{_MONTH_NAMES})\.?,?\s+(?:19|20)\d{{2}}\b|\d{{1,2}}[/.-]\d{{1,2}}[/.-]\d{{2,4}}|(?:19|20)\d{{2}}-\d{{2}}-\d{{2}})',
    re.IGNORECASE)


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


def _names_contain(a: str, b: str) -> bool:
    """Whether either name holds the other as whole words, case-folded."""
    a, b = a.lower(), b.lower()
    return bool(word_boundary_re([a]).search(b) or word_boundary_re([b]).search(a))


def _foreign_advertisers(text: str, declared: list[str], own_names: tuple, scan: BrandScan) -> list[str]:
    """Other advertisers read in `text`, by the test pattern learning uses.

    The show's own name and network are not advertisers, and a name that holds the pattern's own
    name (or the reverse) is the same advertiser.
    """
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
    if duration > MAX_DURATION_SECONDS:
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


def _validate_tags(pattern: dict, sponsor_row: dict, override: dict | None = None, sponsor_name: str = '') -> list[str]:
    """Reject any tag not in VALID_TAGS, among the tags the payload will carry."""
    bad: list[str] = []
    vt = valid_tags()
    if override and override.get('sponsor_tags') is not None:
        # Refuse to coerce a non-list (`list("universal")` would explode into single chars and yield
        # nonsense "unknown tag" rejections). The route layer filters allowed fields; this is defense in depth.
        raw_tags = override['sponsor_tags']
        tags = list(raw_tags) if isinstance(raw_tags, list) else []
    elif _seed_tags(sponsor_name, override) is not None:
        return []
    else:
        try:
            tags = json.loads(sponsor_row.get('tags') or '[]')
        except (TypeError, ValueError):
            tags = []
    for t in tags or []:
        if t not in vt:
            bad.append(t)
    return [f'unknown tag: {t}' for t in bad]


@lru_cache(maxsize=1)
def _seed_index() -> tuple[dict, dict]:
    """Seed rows by lowercased name and by lowercased alias."""
    rows = sponsor_seed()
    by_name = {row['name'].lower(): row for row in rows}
    by_alias = {a.lower(): row for row in rows for a in row['aliases']}
    return by_name, by_alias


def _classify_sponsor(sponsor_name: str) -> tuple[str, dict | None]:
    """How the sponsor maps to the seed list, exact|alias|fuzzy|unknown, and the seed row for exact or alias."""
    if not sponsor_name:
        return 'unknown', None
    lname = canonical_sponsor(sponsor_name).strip().lower()
    by_name, by_alias = _seed_index()
    if lname in by_name:
        return 'exact', by_name[lname]
    if lname in by_alias:
        return 'alias', by_alias[lname]
    # Cheap fuzzy: substring match in either direction.
    if any(nm in lname or lname in nm for nm in by_name):
        return 'fuzzy', None
    return 'unknown', None


def _seed_tags(sponsor_name: str, override: dict | None) -> list[str] | None:
    """The seed list's tags that replace the sponsor's own, or None when the contributor set tags or none apply."""
    if isinstance((override or {}).get('sponsor_tags'), list):
        return None
    _, seed_row = _classify_sponsor(sponsor_name)
    return list(seed_row['tags']) if seed_row and seed_row['tags'] else None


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
    sponsor_aliases = normalize_aliases(sponsor_row.get('aliases'))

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
        if category in NAMED_PROMO_CATEGORIES:
            tag_sponsor = _promo_name(pattern, sponsors, override)[0]
        else:
            tag_sponsor = ((override or {}).get('sponsor') or '').strip() or sponsor_row.get('name')
        failures.extend(_validate_tags(pattern, sponsor_row, override=override, sponsor_name=tag_sponsor or ''))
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

    sponsor_match, seed_row = _classify_sponsor(payload['sponsor'])
    if sponsor_match == 'exact' and not show_tier:
        _use_seed_spelling(payload, seed_row['name'])
    seed_tags = _seed_tags(payload['sponsor'], override)
    if seed_tags and not show_tier:
        payload['sponsor_tags'] = seed_tags

    payload.update({
        'community_id': str(uuid.uuid4()),
        'version': 1,
        'submitted_at': datetime.now(timezone.utc).isoformat(),
        'submitted_app_version': app_version(),
        'sponsor_match': sponsor_match,
    })
    return payload


def _use_seed_spelling(payload: dict, seed_name: str) -> None:
    """Ship the seed list's spelling and keep the original as an alias so the name still appears in the text.

    Left alone when the alias list is full, since the original is then the only spelling the text holds.
    """
    original = payload['sponsor']
    if original == seed_name:
        return
    aliases = payload['sponsor_aliases']
    if any(a.lower() == original.lower() for a in aliases):
        payload['sponsor'] = seed_name
    elif len(aliases) < MAX_ALIASES:
        payload['sponsor'] = seed_name
        payload['sponsor_aliases'] = [*aliases, original]


def _sponsor_name_for(pattern: dict, sponsors: list[dict]) -> str | None:
    sponsor_id = pattern.get('sponsor_id')
    if sponsor_id is None:
        return None
    row = next((s for s in sponsors if s['id'] == sponsor_id), None)
    return row.get('name') if row else None


def _readiness_warnings(pattern: dict, payload: dict) -> list[dict]:
    """Non-blocking findings for a pattern that is ready: `[{code, message}]` with a stable snake_case code."""
    found = []
    if (pattern.get('avg_duration') or 0) > LONG_DURATION_SECONDS:
        found.append({'code': 'long_duration', 'message': 'long, check for more than one ad'})
    if payload.get('tier_limit') != 'show':
        if _gate_category(pattern) == 'sponsor' and payload['sponsor_match'] not in ('exact', 'alias'):
            found.append({'code': 'new_sponsor', 'message': 'new sponsor, check the spelling'})
        if not payload['sponsor_tags']:
            found.append({'code': 'missing_tag', 'message': 'add a tag'})
        if foreign_domain_labels(payload['sponsor'], payload['text_template'], payload['sponsor_aliases']):
            found.append({'code': 'foreign_domain', 'message': "names a web domain that is not the sponsor's"})
    found.extend(_ragged_edge_warnings(payload['text_template'], pattern.get('category')))
    return found


def _starts_mid_sentence(text: str) -> bool:
    first = text[0]
    if first.isalpha():
        words = text.split(None, 1)[0].strip(',;:').lower()
        return first.islower() or words in FRAGMENT_START_WORDS
    return unicodedata.category(first).startswith('P') and first not in '"\'([{\u201c\u2018\u00bf\u00a1\u300c\u300e'


def _ends_mid_sentence(text: str) -> bool:
    end = text.rstrip()
    while end and (unicodedata.category(end[-1]) in ('Pe', 'Pf') or end[-1] in '"\''):
        end = end[:-1].rstrip()
    return not end or end[-1] not in SENTENCE_END_CHARS


def _ragged_edge_warnings(text: str, category: str | None) -> list[dict]:
    text = text.strip()
    if not text:
        return []
    found = []
    # Without any sentence punctuation the transcript is unpunctuated and edges cannot be judged.
    punctuated = any(ch in SENTENCE_END_CHARS for ch in text)
    if punctuated and _starts_mid_sentence(text):
        found.append({'code': 'ragged_start', 'message': 'may start mid-sentence'})
    if punctuated and _ends_mid_sentence(text):
        found.append({'code': 'ragged_end', 'message': 'may end mid-sentence'})
    if category in EPISODE_SPECIFIC_CATEGORIES and (_EPISODE_RE.search(text) or _DATE_RE.search(text)):
        found.append({'code': 'episode_specific', 'message': 'names an episode number or date'})
    return found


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
