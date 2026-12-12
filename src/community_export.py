"""Community pattern readiness check: quality gates, PII strip and sponsor classification on local patterns."""
from __future__ import annotations

import logging
import re
import unicodedata
from functools import lru_cache
from typing import NamedTuple

from brand_contamination import contaminating_brands
from brand_matchers import BrandScan, brand_scan, normalize_aliases
from config import SEGMENT_CATEGORIES, is_queued
from database.podcasts import is_local_feed
import community_network
from community_submit import ACCEPTED_RESULTS, SUBMITTED_RESULTS, BAND_DUPLICATE, band_of, dedupe_edited
from community_text_rules import MAX_ALIASES, MAX_DURATION_SECONDS, clean, valid_language, validate_sponsor_name
from pattern_usage import is_unused
from sponsor_service import foreign_domain_labels
from utils.constants import canonical_sponsor_key, names_the_show
from utils.language import get_pattern_language
from utils.json_fields import decode_json_list
from utils.pattern_edit import edit_state
from utils.pattern_merge import is_own
from utils.pattern_tiers import (
    SCOPE_TO_TIER, TIER_ALL, TIER_ID_FIELDS, TierResult, feed_facts, pattern_tiers, tier_id,
)
from utils.shared_rules import names_in_text
from utils.community_tags import (
    CANONICAL_MONTHS,
    PATTERN_SOURCE_SPONSORBLOCK,
    REASON_SPONSORBLOCK,
    REJECT_SPONSORBLOCK,
    CONSUMER_EMAIL_DOMAINS,
    EMAIL_REGEX,
    PHONE_REGEX,
    is_tollfree,
    sponsor_seed,
)

logger = logging.getLogger('podcast.community_export')

MIN_TEXT_LEN = 50
MAX_TEXT_LEN = 3500
LONG_DURATION_SECONDS = 120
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
    return names_in_text([a], b) or names_in_text([b], a)


def _foreign_advertisers(text: str, declared: list[str], own_names: tuple, scan: BrandScan) -> list[str]:
    """Other advertisers read in `text`, by the test pattern learning uses; the show, its network and the pattern's own sponsor do not count."""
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


class _Subject(NamedTuple):
    """What a pattern is exported as: its tier, its stored sponsor row, and the name and aliases it ships."""
    category: str
    row: dict | None
    name: str | None
    aliases: list[str]

    @property
    def show_tier(self) -> bool:
        return self.category in SHOW_TIER_CATEGORIES


def _resolve_subject(pattern: dict, sponsors: list[dict], override: dict | None) -> _Subject:
    """The one place the category, stored sponsor row and contributor override are combined."""
    category = _gate_category(pattern)
    if category in SHOW_TIER_CATEGORIES:
        return _Subject(category, None, None, [])
    override = override or {}
    row = next((s for s in sponsors if s['id'] == pattern.get('sponsor_id')), None)
    override_name = (override.get('sponsor') or '').strip() or None
    override_aliases = override.get('sponsor_aliases')
    if category in NAMED_PROMO_CATEGORIES:
        name = override_name or pattern.get('sponsor') or (row or {}).get('name')
        if isinstance(override_aliases, list):
            aliases = list(override_aliases)
        elif row and (name or '').lower() == (row.get('name') or '').lower():
            aliases = normalize_aliases(row.get('aliases'))
        else:
            aliases = []
    else:
        name = override_name or (row['name'] if row else None)
        if isinstance(override_aliases, list):
            aliases = list(override_aliases)
        else:
            aliases = normalize_aliases(row.get('aliases')) if row else []
    return _Subject(category, row, name, aliases)


def _promo_name_reasons(subject: _Subject, text: str) -> list[str]:
    if not subject.name:
        return ['name is required']
    reasons = []
    if len(subject.aliases) > MAX_ALIASES:
        reasons.append(f'more than {MAX_ALIASES} sponsor aliases')
    for i, value in enumerate([subject.name] + subject.aliases):
        reason = validate_sponsor_name(value, 'name' if i == 0 else 'name alias')
        if reason:
            reasons.append(reason)
    if not names_in_text([subject.name] + subject.aliases, text):
        reasons.append('name (or any alias) does not appear in text_template')
    return reasons


def _quality_gates(
    pattern: dict,
    subject: _Subject,
    sponsors: list[dict],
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

    if subject.show_tier:
        return reasons

    if subject.category in NAMED_PROMO_CATEGORIES:
        return reasons + _promo_name_reasons(subject, text)

    if not pattern.get('sponsor_id'):
        reasons.append('sponsor_id is required')
        return reasons

    if not subject.row:
        reasons.append('sponsor not found')
        return reasons

    # The contributor may have refined the sponsor in the Export dialog, so the name check runs on
    # the overridden values: an edit that strips the brand name from the text fails like the original.
    sponsor_names = [subject.name] + subject.aliases
    if len(subject.aliases) > MAX_ALIASES:
        reasons.append(f'more than {MAX_ALIASES} sponsor aliases')
    for i, name in enumerate(sponsor_names):
        reason = validate_sponsor_name(name, 'sponsor' if i == 0 else 'sponsor alias')
        if reason:
            reasons.append(reason)

    if not names_in_text(sponsor_names, text):
        reasons.append('sponsor name (or any alias) does not appear in text_template')

    foreign = _foreign_advertisers(text, sponsor_names, own_names, scan or brand_scan(sponsors))
    if foreign:
        reasons.append(f'foreign sponsor names appear in text: {", ".join(foreign[:3])}')

    return reasons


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
    lname = canonical_sponsor_key(sponsor_name)
    by_name, by_alias = _seed_index()
    if lname in by_name:
        return 'exact', by_name[lname]
    if lname in by_alias:
        return 'alias', by_alias[lname]
    # Cheap fuzzy: substring match in either direction.
    if any(nm in lname or lname in nm for nm in by_name):
        return 'fuzzy', None
    return 'unknown', None


def _safe_parse_variants(value) -> list[str]:
    """The string items of the intro/outro_variants column, which older rows hold encoded twice."""
    parsed = decode_json_list(value, 2) if isinstance(value, str) else None
    return [v for v in parsed or [] if isinstance(v, str)]


def _strip_metadata(pattern: dict, subject: _Subject, tier: str, shared_id: str | None) -> dict:
    """Build the export payload from the pattern and its resolved subject, leaving out local metadata."""
    duration = pattern.get('avg_duration') or 0
    payload = {
        # The tier and its shared id replace the local scope; no slug, podcast id or URL travels.
        'tier': tier,
        'text_template': clean(strip_pii(pattern.get('text_template') or '')),
        'intro_variants': [clean(strip_pii(v)) for v in _safe_parse_variants(pattern.get('intro_variants'))],
        'outro_variants': [clean(strip_pii(v)) for v in _safe_parse_variants(pattern.get('outro_variants'))],
        # The server accepts null or a positive duration; a stored 0 means unknown.
        'avg_duration': duration if duration > 0 else None,
        'sponsor': subject.name,
        'sponsor_aliases': list(subject.aliases),
        'source_language': pattern.get('source_language'),
    }
    if shared_id:
        payload[TIER_ID_FIELDS[tier]] = shared_id
    # An explicit null category would re-import as present-and-None; a missing key defaults to 'sponsor'.
    if pattern.get('category'):
        payload['category'] = pattern['category']
    return payload


def build_export_payload(
    pattern: dict,
    sponsors: list[dict],
    override: dict | None = None,
    scan: BrandScan | None = None,
    own_names: tuple = (),
    tier: str = TIER_ALL,
    shared_id: str | None = None,
) -> dict:
    """Run the gates and strips and return the cleaned payload with its sponsor classification.

    `scan` and `own_names` (the show's title and network) let a batch share one compiled sponsor scan.
    `tier` and `shared_id` are the sharing tier and the id that goes with it.
    """
    subject = _resolve_subject(pattern, sponsors, override)
    failures = _quality_gates(pattern, subject, sponsors, scan=scan, own_names=own_names)
    if failures:
        raise ExportError(failures)

    payload = _strip_metadata(pattern, subject, tier, shared_id)
    sponsor_match, seed_row = _classify_sponsor(payload['sponsor'])
    if subject.show_tier:
        payload['tier_limit'] = 'show'
    else:
        if sponsor_match == 'exact':
            _use_seed_spelling(payload, seed_row['name'])
    payload['sponsor_match'] = sponsor_match
    return payload


def _base_values(pattern, sponsors, payload, override, build_kwargs) -> dict:
    """Sponsor and aliases the payload carries with no override, the starting point for the editor."""
    if override:
        try:
            payload = build_export_payload(pattern, sponsors, **build_kwargs)
        except ExportError:
            # Runs when the stored values fail a gate that the override cleared; start from them unprocessed.
            subject = _resolve_subject(pattern, sponsors, None)
            return {'sponsor': subject.name or '', 'aliases': list(subject.aliases)}
    return {
        'sponsor': payload.get('sponsor') or '',
        'aliases': list(payload.get('sponsor_aliases') or []),
    }


def _use_seed_spelling(payload: dict, seed_name: str) -> None:
    """Ship the seed list's spelling and keep the original as an alias so the name still appears in the text; left alone when the alias list is full."""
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


def _accepted_sponsor_keys(db) -> frozenset[str]:
    """Normalized names and aliases of sponsors AdSieve already accepted a submission for."""
    names = db.get_accepted_submission_sponsor_names(ACCEPTED_RESULTS)
    return frozenset(canonical_sponsor_key(n) for n in names)


MIN_FUZZY_CHARS = 4


class _KnownSponsors:
    """Spellings a readiness run checks against: keys AdSieve accepted from us, and the network list, loaded on first use."""

    def __init__(self, accepted: frozenset[str], load_network):
        self.accepted = accepted
        self._load_network = load_network
        self._network: dict[str, str] | None = None
        self._lookups: dict[str, tuple[bool, str | None]] = {}

    def lookup(self, key: str) -> tuple[bool, str | None]:
        """(key is on the network list, the network's name for it or for the closest name)."""
        if key not in self._lookups:
            if self._network is None:
                self._network = self._load_network()
            network = self._network
            close = sorted((k for k in network if min(len(k), len(key)) >= MIN_FUZZY_CHARS and (k in key or key in k)),
                           key=lambda k: (abs(len(k) - len(key)), k))
            self._lookups[key] = (True, network[key]) if key in network else (False, network[close[0]] if close else None)
        return self._lookups[key]


def _sponsor_warnings(payload: dict, known: _KnownSponsors) -> list[dict]:
    """new_sponsor, or sponsor_spelling for another spelling on the network list; `suggestion` is the network's."""
    sponsor = payload['sponsor']
    key = canonical_sponsor_key(sponsor)
    on_network, name = known.lookup(key)
    if on_network:
        if name == sponsor:
            return []
        return [{'code': 'sponsor_spelling', 'message': f'AdSieve lists this sponsor as {name}', 'suggestion': name}]
    if key in known.accepted:
        return []
    warning = {'code': 'new_sponsor', 'message': 'new sponsor, check the spelling'}
    if name:
        warning.update(message=f'new sponsor, check the spelling (AdSieve lists {name})', suggestion=name)
    return [warning]


def _readiness_warnings(pattern: dict, payload: dict, known: _KnownSponsors) -> list[dict]:
    """Non-blocking findings for a pattern that is ready: `[{code, message}]` with a stable snake_case code; a spelling hint adds `suggestion`."""
    found = []
    if (pattern.get('avg_duration') or 0) > LONG_DURATION_SECONDS:
        found.append({'code': 'long_duration', 'message': 'long, check for more than one ad'})
    if payload.get('tier_limit') != 'show':
        if _gate_category(pattern) == 'sponsor' and payload['sponsor_match'] not in ('exact', 'alias'):
            found.extend(_sponsor_warnings(payload, known))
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


def _podcast_row(db, slug: str | None, rows: dict) -> dict | None:
    """The podcasts row of a slug, read once per run."""
    if slug and slug not in rows:
        rows[slug] = db.get_podcast_row(slug)
    return rows.get(slug)


def _own_show_names(db, slug: str | None, cache: dict, rows: dict) -> tuple:
    """The show's title and effective network name; empty for a pattern with no podcast."""
    if slug not in cache:
        row = _podcast_row(db, slug, rows) or {}
        names = (row.get('title'), row.get('network_id_override') or row.get('network_id'))
        cache[slug] = tuple(n.strip() for n in names if isinstance(n, str) and n.strip())
    return cache[slug]


class Readiness(NamedTuple):
    """Outcome of a readiness check.

    ready: the cleaned payload of each ready pattern.
    rejected: `{id, sponsor, reasons:[str], code}` for patterns that failed pre-flight; `code` names the kind of failure.
    warnings: `{id, sponsor, warnings:[{code, message}]}` for ready patterns with non-blocking findings.
    omitted: `{id, reason}` ('disabled', 'queued' or 'unused') for patterns left out of the list, not rejected.
    tiers: `{id, allowed:[tier], narrowest}` for each ready pattern; a pattern with no allowed tier is rejected.
    """
    ready: list[dict]
    rejected: list[dict]
    warnings: list[dict]
    omitted: list[dict]
    tiers: list[dict]


def _feed_facts_for(db, patterns: list[dict], rows: dict):
    """Feed facts, scope ids and origin slugs, reading each feed and the ad scope lists once."""
    # Active scopes only: a retired network or platform is not offered for new submissions.
    network_ids = {i for i, _ in db.get_ad_scope_names('networks')}
    platform_ids = {i for i, _ in db.get_ad_scope_names('platforms')}
    episode_slugs = db.get_podcast_slugs_for_episodes(
        [p.get('created_from_episode_id') for p in patterns if not p.get('podcast_id')])
    facts, slugs = {}, {}
    for pattern in patterns:
        slug = pattern.get('podcast_id') or episode_slugs.get(pattern.get('created_from_episode_id'))
        slugs[pattern['id']] = slug
        row = _podcast_row(db, slug, rows)
        facts[pattern['id']] = feed_facts(row, network_ids, platform_ids) if row else None
    return facts, network_ids, platform_ids, slugs


REASON_UNEDITED = 'Unchanged AdSieve pattern. Edit it to submit your version as a variant.'
REASON_NOT_SYNCED = "AdSieve has not confirmed this pattern's original yet. Run a sync first."
REASON_ORIGINAL_REMOVED = 'Its original was removed from AdSieve, so it cannot be a variant.'
REASON_VARIANT_KEEPS_SPONSOR = "A variant keeps the original's sponsor and language."
REASON_TOO_CLOSE = 'Too close to the AdSieve original to be a variant.'
REASON_LOCAL_FEED = 'This pattern comes from a local feed, which is not shared.'
REASON_TIER_NOT_ALLOWED = 'That sharing tier is not allowed for this pattern.'
# Stable `code` of a rejection; only `invalid` can be fixed by editing the sponsor.
REJECT_NOT_FOUND = 'not_found'
REJECT_ADSIEVE_STATE = 'adsieve_state'
REJECT_LOCAL_FEED = 'local_feed'
REJECT_TIER = 'tier'
REJECT_INVALID = 'invalid'
REJECT_VARIANT = 'variant'
REASON_OMITTED_DEFAULT = 'Left out.'
REASON_OMITTED = {
    'submitted': 'Already submitted.',
    'disabled': 'Turned off, so it is left out.',
    'unused': 'Not matched lately, so it is left out.',
    'queued': 'Waiting for its automatic cleanup review, so it is left out.',
}


def _adsieve_refusal(pattern: dict) -> str | None:
    """Why an AdSieve row cannot be submitted at all, else None for an edited row that can."""
    state = edit_state(pattern)
    if state == 'not_synced':
        return REASON_NOT_SYNCED
    if state == 'unedited':
        return REASON_UNEDITED
    if pattern.get('community_removal_reason'):
        return REASON_ORIGINAL_REMOVED
    return None


def _already_submitted(pattern: dict) -> bool:
    return pattern.get('community_submit_result') in SUBMITTED_RESULTS


def _own_tier_only(pattern: dict, tier: TierResult) -> TierResult:
    """An edited AdSieve row may only go out at the level of its own scope."""
    own = SCOPE_TO_TIER.get(pattern.get('scope'), TIER_ALL)
    if own in tier.allowed:
        return TierResult((own,), own, {})
    return TierResult((), None, {own: tier.blocked.get(own) or REASON_TIER_NOT_ALLOWED})


def _variant_mismatch(pattern: dict, payload: dict) -> bool:
    """True when the sponsor or language no longer equals the server's, which the variant link requires."""
    same_sponsor = (payload.get('sponsor') or '').casefold() == (pattern.get('community_synced_sponsor') or '').casefold()
    language = (payload.get('source_language') or '').split('-')[0].lower()
    return not (same_sponsor and language == (pattern.get('community_synced_language') or '').lower())


def _variant_refusal(pattern: dict, payload: dict) -> str | None:
    """Why an edited AdSieve row cannot go out as a variant of its original, else None."""
    if _variant_mismatch(pattern, payload):
        return REASON_VARIANT_KEEPS_SPONSOR
    if dedupe_edited(pattern, payload)['band'] == BAND_DUPLICATE:
        return REASON_TOO_CLOSE
    return None


def check_readiness(
    pattern_ids: list[int],
    db,
    overrides: dict[int, dict] | None = None,
    *,
    unused_days: int,
    tier_choices: dict[int, str] | None = None,
    band: bool = False,
) -> Readiness:
    """Run the export checks on each id.

    `overrides` maps pattern id -> partial field dict forwarded to build_export_payload (e.g. a corrected
    sponsor name). `unused_days` is the Pattern Cleanup window for leaving out long-unused patterns.
    `tier_choices` maps pattern id -> the sharing tier to build the payload for; a tier the pattern cannot use rejects it.
    `band` adds the AdSieve dedupe band to each ready payload as `dedupe_band`.
    """
    sponsors = db.get_known_sponsors(active_only=False)
    scan = brand_scan(sponsors)
    known_sponsors = _KnownSponsors(_accepted_sponsor_keys(db), lambda: community_network.spellings_by_key(db))
    show_names: dict = {}
    patterns_by_id = db.get_ad_patterns_by_ids(pattern_ids)
    ready: list[dict] = []
    rejected: list[dict] = []
    warnings: list[dict] = []
    omitted: list[dict] = []
    tiers: list[dict] = []
    languages: dict = {}
    podcast_rows: dict = {}
    candidates: dict = {}
    facts, network_ids, platform_ids, slugs = _feed_facts_for(db, list(patterns_by_id.values()), podcast_rows)

    def reject(pid: int, pattern: dict | None, reasons: list[str], code: str) -> None:
        sponsor = _sponsor_name_for(pattern, sponsors) if pattern else None
        rejected.append({'id': pid, 'sponsor': sponsor, 'reasons': list(reasons), 'code': code})

    for pid in pattern_ids:
        pattern = patterns_by_id.get(pid)
        if not pattern:
            reject(pid, None, ['pattern not found'], REJECT_NOT_FOUND)
            continue
        if pattern.get('source') == PATTERN_SOURCE_SPONSORBLOCK:
            reject(pid, pattern, [REASON_SPONSORBLOCK], REJECT_SPONSORBLOCK)
            continue
        adsieve = not is_own(pattern)
        if adsieve:
            refusal = _adsieve_refusal(pattern)
            if refusal:
                reject(pid, pattern, [refusal], REJECT_ADSIEVE_STATE)
                continue
        if not pattern.get('is_active', 1):
            omitted.append({'id': pid, 'reason': 'disabled'})
            continue
        if is_queued(pattern):
            omitted.append({'id': pid, 'reason': 'queued'})
            continue
        if is_unused(pattern, unused_days):
            omitted.append({'id': pid, 'reason': 'unused'})
            continue
        if _already_submitted(pattern) or (adsieve and pattern.get('community_variant_id')):
            omitted.append({'id': pid, 'reason': 'submitted'})
            continue
        if band and is_local_feed(_podcast_row(db, slugs[pid], podcast_rows)):
            reject(pid, pattern, [REASON_LOCAL_FEED], REJECT_LOCAL_FEED)
            continue
        if not (pattern.get('source_language') or '').strip():
            # Copy so the stored row stays untouched; the language goes into the payload only.
            pattern = {**pattern, 'source_language': _learned_language(db, slugs[pid], languages)}
        tier = pattern_tiers(pattern, facts.get(pid), network_ids, platform_ids)
        if adsieve:
            tier = _own_tier_only(pattern, tier)
        chosen = (tier_choices or {}).get(pid)
        if chosen and tier.allowed and chosen not in tier.allowed:
            reject(pid, pattern, [REASON_TIER_NOT_ALLOWED], REJECT_TIER)
            continue
        chosen = chosen or tier.narrowest
        try:
            override = (overrides or {}).get(pid)
            build_kwargs = {
                'scan': scan, 'tier': chosen or TIER_ALL,
                'own_names': _own_show_names(db, slugs[pid], show_names, podcast_rows),
                'shared_id': tier_id(chosen, pattern, facts.get(pid))}
            payload = build_export_payload(pattern, sponsors, override=override, **build_kwargs)
        except ExportError as e:
            reject(pid, pattern, e.reasons, REJECT_INVALID)
            continue
        if not tier.allowed:
            reject(pid, pattern, list(tier.blocked.values()), REJECT_TIER)
            continue
        entry = {'id': pid, 'allowed': list(tier.allowed), 'narrowest': tier.narrowest}
        if adsieve:
            refusal = _variant_refusal(pattern, payload)
            if refusal:
                reject(pid, pattern, [refusal], REJECT_VARIANT)
                continue
            payload['variant_of'] = entry['variantOf'] = pattern['community_id']
        if band:
            payload['dedupe_band'] = band_of(db, payload, candidates)
            payload['base'] = _base_values(pattern, sponsors, payload, override, build_kwargs)
        ready.append(payload)
        tiers.append(entry)
        found = _readiness_warnings(pattern, payload, known_sponsors)
        if found:
            warnings.append({'id': pid, 'sponsor': _sponsor_name_for(pattern, sponsors), 'warnings': found})
    return Readiness(ready, rejected, warnings, omitted, tiers)
