"""Sponsor and normalization service - single source of truth for sponsor data."""
import re
import logging
import threading
import unicodedata

from rapidfuzz import fuzz

from sponsor_normalize import is_known_sponsor_name
from utils.text import is_plausible_sponsor_name
from utils.constants import (
    INVALID_SPONSOR_VALUES,
    INVALID_SPONSOR_CAPTURE_WORDS,
    NON_BRAND_WORDS,
    is_brand_token,
    is_non_brand_name,
    is_non_brand_token,
    REASON_DESCRIPTION_WORDS,
    REASON_DESCRIPTION_MAX,
    DOMAIN_TLDS,
    SPONSOR_DOMAIN_TLDS,
    MAX_BRAND_WORDS,
    MAX_SPAN_WORDS,
    squash_brand,
    is_sponsor_reasoning_rationale,
    mentions_advertising,
    SEED_SPONSORS,
    SEED_NORMALIZATIONS,
    KNOWN_SHORT_BRANDS,
    canonical_sponsor,
    SPONSOR_ALIASES,
)
from brand_matchers import compile_brand_matchers, normalize_aliases
from utils.community_tags import CANONICAL_STOPWORDS, sponsor_seed
from utils.text import pattern_offsets
from utils.ttl_cache import TTLCache

logger = logging.getLogger(__name__)

# Re-export for back-compat: callers may still do `from sponsor_service import SEED_SPONSORS`.
__all__ = ['SponsorService', 'SEED_SPONSORS', 'SEED_NORMALIZATIONS']

# A brand is a capitalized run. Dot and slash are outside the character class,
# so "Patreon.com/Show" breaks into "Patreon" and "Show" rather than one run.
# Letters are not limited to A-Z: an ASCII-only class cut "Fj\u00e4llmark" to "Fj".
# `re` has no \p{Lu}, so the capitals are those from Latin-1 through Cyrillic Supplement
# (0xC0-0x52F); [^\W_] is any letter or digit.
_UPPER = 'A-Z' + ''.join(c for c in map(chr, range(0xC0, 0x530)) if c.isupper())
_BRAND_WORD = r"[%s](?:[^\W_]|[&'\u2019-])*" % _UPPER
_BRAND_RUN_RE = re.compile(r"%s(?:\s+%s)*" % (_BRAND_WORD, _BRAND_WORD))
# Bounded quantifier: an unbounded run of [A-Za-z0-9-] here is the
# py/polynomial-redos shape fixed in 1.1.1. 63 is the DNS label limit.
_DOMAIN_RE = re.compile(
    r'\b([A-Za-z0-9][A-Za-z0-9-]{0,62})\.(?:%s)\b' % '|'.join(sorted(SPONSOR_DOMAIN_TLDS)),
    re.IGNORECASE)
# Labels are capped at 63 characters (the DNS limit) so an unbroken run cannot go quadratic.
# Label before a TLD in a URL or bare domain ("ventionteams" counts too).
_URL_BRAND_RE = re.compile(
    r'(?:https?://)?(?:www\.)?([a-z0-9]{1,63})(?:teams|\.com|\.tv|\.io|\.co|\.org)')
_DOTCOM_RE = re.compile(r'([a-z]{1,63})\s*(?:dot\s*com|\.com)')
# Written ("acme.com") or spoken ("acme dot com") domain on a DOMAIN_TLDS ending;
# the lookahead keeps "co-founder" out.
_ANY_TLD_DOMAIN_RE = re.compile(
    r'([a-z0-9-]{1,63})(?:\s*\.|\s+dot\s+)(?:%s)(?![\w-])' % '|'.join(sorted(DOMAIN_TLDS)))
_PROMO_CODE_RE = re.compile(
    r'\b(?:(?:promo|coupon|offer|discount|referral)\s+code|'
    r'(?:use|enter|with|using)\s+(?:the\s+)?code)\s+(?:is\s+)?([a-z0-9]+)')
_RUN_SPLIT_RE = re.compile(r"[\s'\u2019-]+")
_LABELER_STOPWORDS = NON_BRAND_WORDS | REASON_DESCRIPTION_WORDS
# Parts allowed inside a leading hyphenated descriptor ("Host-read") that is
# dropped whole; a single non-descriptor part (Full-Circle) keeps the token.
_HYPHEN_DESCRIPTOR_WORDS = INVALID_SPONSOR_CAPTURE_WORDS | NON_BRAND_WORDS


# NFKC form of each seed name to the seed's own spelling. No case folding: SQLite and
# Python lower-case differently, so only the exact seed spelling counts.
_SEED_SPELLINGS = {unicodedata.normalize('NFKC', name): name
                   for name in [*(s['name'] for s in SEED_SPONSORS),
                                *(s['name'] for s in sponsor_seed())]}


def seed_spelling(name):
    """The seed sponsor's own spelling when `name` matches one exactly (NFKC), else None."""
    return _SEED_SPELLINGS.get(unicodedata.normalize('NFKC', name or ''))


def prompt_sponsor_name(name, origin):
    """The sponsor name an LLM prompt may carry, or None for a name only a sync created."""
    seed = seed_spelling(name)
    if origin == 'sync':
        return seed
    return name if seed or is_plausible_sponsor_name(name) else None


SEED_BRAND_NAMES = frozenset(
    name.lower() for seed in SEED_SPONSORS for name in [seed['name'], *seed['aliases']])


def registry_name_set(rows) -> set[str]:
    """Lowercase names and aliases of registry rows that can serve as brands."""
    return {name.lower() for row in rows or [] if not is_non_brand_name(row['name'])
            for name in [row['name'], *normalize_aliases(row.get('aliases'))]}


def is_known_single_word_sponsor(label: str, registry_names, active_pattern_sponsors) -> bool:
    """Whether a single-word label is an already known sponsor, directly or as a transcriber misspelling."""
    keys = {label.strip().lower(), (canonical_sponsor(label.strip()) or '').lower()}
    return any(key in registry_names or key in active_pattern_sponsors
               or key in KNOWN_SHORT_BRANDS or key in SEED_BRAND_NAMES for key in keys)


def learning_sponsor_blocked(sponsor: str, registry_rows, registry_names, active_pattern_sponsors,
                             evidence_text=None) -> bool:
    """Whether `sponsor` may not name a learned pattern, logged: Gate A, a strict prefix of a registry sponsor's
    name; Gate B, an unknown single word under 6 characters unless `evidence_text()` writes the brand's own domain."""
    sponsor_lower = sponsor.lower()
    for row in registry_rows or []:
        known = row['name'].lower()
        if known != sponsor_lower and known.startswith(sponsor_lower + ' '):
            logger.info(f"Skipping pattern: '{sponsor}' is prefix of '{row['name']}'")
            return True
    words = sponsor.strip().split()
    if (len(words) == 1 and len(sponsor.strip()) < 6
            and not is_known_single_word_sponsor(sponsor, registry_names, active_pattern_sponsors)
            and not (evidence_text and not is_non_brand_token(sponsor)
                     and has_own_domain(sponsor.strip(), evidence_text()))):
        logger.info(f"Skipping pattern for unknown short sponsor: '{sponsor}'")
        return True
    return False


_LABEL_PREFIXES = ('try', 'get', 'join', 'go', 'use', 'shop', 'my', 'the')
_LABEL_SUFFIXES = ('app', 'hq', 'teams')
# Shorter names must equal the label so "day" never rides on "today" or "holidaydeals".
_EXACT_NAME_MAX_CHARS = 4
_FUZZY_NAME_MIN_CHARS = 5
BRAND_FUZZY_FLOOR = 85.0


_NAME_TLD_RE = re.compile(r'\.(?:%s)$' % '|'.join(sorted(SPONSOR_DOMAIN_TLDS)), re.IGNORECASE)


def _label_forms(label: str) -> set[str]:
    """A squashed label plus the forms with a leading or trailing filler word removed."""
    base = squash_brand(label)
    heads = {base} | {base[len(p):] for p in _LABEL_PREFIXES if base.startswith(p)}
    forms = heads | {h[:-len(x)] for h in heads for x in _LABEL_SUFFIXES if h.endswith(x)}
    return {f for f in forms if f}


def _name_variants(name: str, aliases) -> set[str]:
    """Squashed name, its aliases and the transcriber spellings that share its canonical name."""
    canon = canonical_sponsor(name)
    names = [name, *aliases, canon,
             *(k for k, v in SPONSOR_ALIASES.items() if v == canon)]
    # A row named by its domain ("acme.com") is evidenced by the bare label.
    names += [_NAME_TLD_RE.sub('', n) for n in names if n and _NAME_TLD_RE.search(n)]
    return {k for k in (squash_brand(n or '') for n in names) if k}


def _label_backs_name(key: str, label: str, strip_digits: bool) -> bool:
    forms = _label_forms(label.rstrip('0123456789') if strip_digits else label)
    if len(key) <= _EXACT_NAME_MAX_CHARS:
        return key in forms
    if key in squash_brand(label):
        return True
    return len(key) >= _FUZZY_NAME_MIN_CHARS and any(
        fuzz.ratio(key, f) >= BRAND_FUZZY_FLOOR for f in forms)


def _domain_matches(lowered: str) -> list[re.Match]:
    """Written or spoken domains in lowercased text; group 1 is the label before the TLD."""
    return [m for regex in (_URL_BRAND_RE, _DOTCOM_RE, _ANY_TLD_DOMAIN_RE) for m in regex.finditer(lowered)]


def has_brand_evidence(name: str, text: str, aliases=()) -> bool:
    """Whether text ties name (or an alias) to a brand: a domain on it, a spoken domain, or a promo code."""
    keys = _name_variants(name, aliases) if name else set()
    if not keys or not text:
        return False
    lowered = text.lower()
    domains = [m.group(1) for m in _domain_matches(lowered)]
    codes = [m.group(1) for m in _PROMO_CODE_RE.finditer(lowered)]
    return any(_label_backs_name(key, label, strip_digits)
               for key in keys
               for labels, strip_digits in ((domains, False), (codes, True))
               for label in labels)


# Characters that may start a host in prose: a URL scheme, "www.", an e-mail
# address, brackets or quotes. Anything else before a label (a letter, a
# combining mark, a dash, an underscore) means the pattern began mid-word.
_HOST_START_CHARS = './@:("\''


def has_own_domain(name: str, text: str) -> bool:
    """Whether text writes a domain whose whole label is name: "ikea.se", "www.ikea.se" or
    "info@pwc.se" for IKEA or PwC, on a DOMAIN_TLDS ending.

    Stricter than has_brand_evidence: written domains only (not "x dot com"), no promo
    codes, no filler prefixes, no containment, and the label must start the host (after
    whitespace or one of _HOST_START_CHARS), so "bilförsäkring.se" and "amazon-music.com"
    do not count. Limit: a host the transcriber writes with a space ("Magic Spoon.com")
    is read as its last word, so "Spoon" would pass; lowercased text cannot tell that
    apart from "på Ikea.se".
    """
    keys = _name_variants(name, ()) if name else set()
    if not keys or not text:
        return False
    lowered = text.lower()

    def starts_host(m):
        prev = lowered[:m.start(1)][-1:]
        return not prev or prev.isspace() or prev in _HOST_START_CHARS

    return any(squash_brand(m.group(1)) in keys
               for m in _ANY_TLD_DOMAIN_RE.finditer(lowered)
               if '.' in lowered[m.end(1):m.end()] and starts_host(m))


def _is_subsequence(a: str, b: str) -> bool:
    it = iter(b)
    return all(ch in it for ch in a)


def foreign_domain_labels(name: str, text: str, aliases=()) -> list[str]:
    """Labels of domains in text that do not belong to name or an alias, by the matching has_brand_evidence uses.

    Spoken or spelled-out names ("state farm dot com") and vanity abbreviations count as the name's own.
    """
    keys = _name_variants(name, aliases) if name else set()
    if not keys or not text:
        return []
    # A brand drops its legal or generic tail in its domain: "Globex Corp" owns globex.com.
    runs = {squash_brand(' '.join(words[i:j]))
            for n in (name, canonical_sponsor(name), *aliases) if n
            for words in [n.split()] for i in range(len(words)) for j in range(i + 1, len(words) + 1)}
    owned = keys | runs
    lowered = text.lower()
    foreign = []
    for m in _domain_matches(lowered):
        label = m.group(1)
        # One or two letters is a spelled-out name or a transcription scrap, not a domain.
        if len(label) < 3 or label in CANONICAL_STOPWORDS or any(_label_backs_name(key, label, False) for key in owned):
            continue
        squashed = squash_brand(label)
        if len(squashed) >= 4 and any(
                squashed in k or (k[:1] == squashed[:1] and _is_subsequence(squashed, k)) for k in keys):
            continue
        before = re.findall(r'[^\W_]+', lowered[:m.start(1)])[-12:]
        spoken = {squash_brand(''.join(before[i:]) + label) for i in range(len(before))}
        if not keys.isdisjoint(spoken):
            continue
        foreign.append(label)
    return list(dict.fromkeys(foreign))


# Sponsorship cues that introduce a brand; "thanks to" is deliberately absent.
_SPONSOR_CUE = (r"(?:brought\s+to\s+you\s+by|sponsored\s+by|supported\s+by|and\s+by|presented\s+by|"
                r"is\s+made\s+possible\s+by|support(?:\s+for(?:\s+[\w'-]+){1,6})?\s+comes\s+from)")


def has_sponsorship_cue(name: str, text: str) -> bool:
    """Whether a sponsorship cue directly introduces name ("sponsored by Acme")."""
    if not name or not text:
        return False
    return bool(re.search(rf"\b{_SPONSOR_CUE}[\s,.:;\"'-]*(?:the\s+)?{re.escape(name)}(?!\w)",
                          text, re.IGNORECASE))


def _brand_run_words(run: str) -> list[str] | None:
    """Words of `run` with leading filler dropped, or None if it names nothing.

    Only INVALID_SPONSOR_CAPTURE_WORDS come off the front; trimming ad
    vocabulary would drop the first word of real names ("Full Circle").
    """
    words = run.split()
    while words:
        head = words[0].lower()
        parts = [p for p in head.split('-') if p]
        if head in INVALID_SPONSOR_CAPTURE_WORDS:
            words.pop(0)
        elif len(parts) > 1 and all(p in _HYPHEN_DESCRIPTOR_WORDS for p in parts):
            words.pop(0)
        else:
            break
    if not words:
        return None
    run = ' '.join(words)
    if len(run) < 3 or run.lower() in INVALID_SPONSOR_VALUES:
        return None
    parts = [p for p in _RUN_SPLIT_RE.split(run.lower()) if p]
    if all(p in _LABELER_STOPWORDS for p in parts):
        return None
    return None if is_sponsor_reasoning_rationale(run) else words


def _starts_any(domains):
    """Predicate: some domain begins with the given brand head."""
    return lambda head: any(d.startswith(head) for d in domains)


class SponsorService:
    """Single source of truth for sponsors and normalizations."""

    def __init__(self, db):
        """Initialize with database instance."""
        self.db = db
        self._cache_sponsors = None
        # Cache freshness gate; payload lives on instance attrs above and
        # _compiled_patterns below. Single key '_loaded'.
        self._freshness = TTLCache(ttl_seconds=300.0)  # 5 minutes
        self._seen_origin_epoch = self.db.sponsor_origin_epoch
        self._cache_lock = threading.Lock()  # guards the cache rebuild
        self._compiled_patterns = {}  # {canonical_name: compiled_regex}
        # Display corrections are normalizations whose replacement has an uppercase
        # char ("Wegovy"); lowercase-only ones ("ag1") are matcher canonicalizations.
        self._cache_transcript_corrections = []

    def is_known_sponsor_name(self, name):
        """Whether `name` is already an active known sponsor, so the brand-shape check does not apply."""
        return is_known_sponsor_name(self.db, name)

    def _refresh_cache_if_needed(self):
        """Cache for 5 minutes to avoid constant DB hits.

        Rebuild holds a lock and sets the freshness flag last, so parallel threads
        neither double-rebuild nor read a half-built cache.
        """
        if self._seen_origin_epoch != self.db.sponsor_origin_epoch:
            self._seen_origin_epoch = self.db.sponsor_origin_epoch
            self.invalidate_cache()
        if self._freshness.get('_loaded') is not None:
            return

        with self._cache_lock:
            # Another thread may have rebuilt while we blocked on the lock.
            if self._freshness.get('_loaded') is not None:
                return

            cache_normalizations = self.db.get_sponsor_normalizations(active_only=True)
            cache_sponsors = self.db.get_known_sponsors(active_only=True)

            # Build the transcript-correction list from the normalizations cache.
            # Convention: any active normalization whose replacement contains an
            # uppercase character is a display correction.
            transcript_corrections = []
            for norm in cache_normalizations or []:
                replacement = norm.get('replacement', '')
                if not any(c.isupper() for c in replacement):
                    continue
                try:
                    compiled = re.compile(norm['pattern'], re.IGNORECASE)
                except re.error as e:
                    logger.warning(
                        f"Skipping invalid transcript-correction regex "
                        f"'{norm['pattern']}': {e}"
                    )
                    continue
                transcript_corrections.append((compiled, replacement))

            compiled_patterns = compile_brand_matchers(cache_sponsors)

            # Publish all caches, then flip the freshness flag last so no reader
            # ever observes a partially-built cache.
            self._cache_sponsors = cache_sponsors
            self._cache_transcript_corrections = transcript_corrections
            self._compiled_patterns = compiled_patterns
            self._freshness.set('_loaded', True)

            logger.debug(f"Refreshed sponsor cache: {len(cache_sponsors)} sponsors, "
                        f"{len(cache_normalizations)} normalizations")

    def invalidate_cache(self):
        """Call after any updates."""
        self._freshness.clear()
        self._cache_sponsors = None
        self._cache_transcript_corrections = []

    # ========== Initialization ==========

    def seed_initial_data(self):
        """Idempotent startup seed: inserts SEED rows whose names are not in the DB.

        Existing rows (and user-edited aliases) are never touched, so only new
        SEED_SPONSORS / SEED_NORMALIZATIONS entries land on an existing DB.
        """
        existing_names = {s['name'].lower() for s in self.db.get_known_sponsors(active_only=False)}
        added = 0
        for sponsor in SEED_SPONSORS:
            if sponsor['name'].lower() in existing_names:
                continue
            try:
                self.db.create_known_sponsor(
                    name=sponsor['name'],
                    aliases=sponsor.get('aliases', []),
                    category=sponsor.get('category'),
                )
                added += 1
            except Exception as e:
                logger.warning(f"Failed to seed sponsor {sponsor['name']}: {e}")

        existing_patterns = {n['pattern'] for n in self.db.get_sponsor_normalizations(active_only=False)}
        norm_added = 0
        for norm in SEED_NORMALIZATIONS:
            if norm['pattern'] in existing_patterns:
                continue
            try:
                self.db.create_sponsor_normalization(
                    pattern=norm['pattern'],
                    replacement=norm['replacement'],
                    category=norm['category'],
                )
                norm_added += 1
            except Exception as e:
                logger.warning(f"Failed to seed normalization {norm['pattern']}: {e}")

        self.invalidate_cache()
        if added or norm_added:
            logger.info(f"Seeded {added} new sponsors and {norm_added} new normalizations (existing rows preserved)")

    # ========== Normalization ==========

    def apply_transcript_corrections(self, text: str) -> str:
        """Apply display-preserving corrections to transcript text.

        Returns the input unchanged when no rule matches; text outside the matched
        span keeps its casing and whitespace. Only uppercase-replacement entries
        apply (see __init__).
        """
        if not text:
            return text
        self._refresh_cache_if_needed()
        for pattern, replacement in self._cache_transcript_corrections:
            text = pattern.sub(replacement, text)
        return text

    # ========== Sponsors ==========

    def get_sponsors(self) -> list[dict]:
        """Get all active sponsors."""
        self._refresh_cache_if_needed()
        return self._cache_sponsors or []

    def find_sponsor_in_text(self, text: str) -> str | None:
        """Identify sponsor mentioned in text. Returns canonical sponsor name or None.

        Word-boundary patterns avoid matches inside longer words; names/aliases
        under 3 characters are skipped.
        """
        if not text:
            return None

        self._refresh_cache_if_needed()
        for name, pattern in self._compiled_patterns.items():
            if pattern.search(text):
                return name

        return None

    def brand_rows(self) -> list[dict]:
        """Registry rows usable as brand matchers: the ones the compiled cache
        kept after the length and junk-name filters."""
        self._refresh_cache_if_needed()
        return [row for row in (self._cache_sponsors or [])
                if row['name'] in self._compiled_patterns]

    def compiled_brand_patterns(self) -> dict:
        """The registry's compiled brand matchers by canonical name. Read-only:
        callers that scan text themselves (split planning) reuse this cache
        instead of recompiling a regex per brand per call."""
        self._refresh_cache_if_needed()
        return self._compiled_patterns

    def brand_mention_offsets(self, text: str) -> dict[str, list[int]]:
        """Offsets of each registry brand's mentions in text, by canonical name.
        Brands absent from the text are left out, so len() is how many distinct
        advertisers the text names."""
        if not text:
            return {}
        self._refresh_cache_if_needed()
        return pattern_offsets(text, self._compiled_patterns)

    def mentions_brand(self, text: str, name: str) -> bool:
        """Whether text mentions the registry brand with this canonical name."""
        if not text:
            return False
        self._refresh_cache_if_needed()
        pattern = self._compiled_patterns.get(name)
        return bool(pattern and pattern.search(text))

    def count_sponsor_mentions(self, text: str) -> int:
        """Total registry brand mentions in text, summed over every sponsor.

        Two mentions is the pattern-learning evidence bar; one passing mention is not a read.
        """
        if not text:
            return 0
        self._refresh_cache_if_needed()
        return sum(len(pattern.findall(text))
                   for pattern in self._compiled_patterns.values())

    # ========== Export for Claude prompt / Whisper ==========

    def get_claude_sponsor_list(self) -> str:
        """Format sponsors for the prompt, leaving out names only a sync created."""
        names = (prompt_sponsor_name(s['name'], s.get('origin')) for s in self.get_sponsors())
        return ', '.join(n for n in names if n)

    # ========== Sponsor Extraction from Text ==========

    @staticmethod
    def extract_sponsor_from_text(ad_text: str) -> str | None:
        """Extract a sponsor name from ad text via domain names and phrases like "sponsored by X"."""
        if not ad_text:
            return None

        # Look for URLs/domains mentioned in the text.
        # Bounded quantifier + input cap prevent polynomial ReDoS on adversarial text.
        domain_pattern = r'(?:visit\s+)?(?:www\.)?([a-zA-Z0-9-]{1,63})\.(?:com|ai|io|org|net|co|gov)(?:/\S{0,200})?'
        # A transcribed possessive or contraction ("Acme's.com") would otherwise split the label.
        text = re.sub(r"(?<=\w)['\u2019](?=\w)", "", ad_text.lower()[:5000])
        domains = re.findall(domain_pattern, text)

        ignore_domains = {'example', 'website', 'podcast', 'episode', 'click', 'link'}
        domains = [d for d in domains if d not in ignore_domains]

        if domains:
            sponsor = domains[0].replace('-', ' ').title()
            return sponsor

        # Look for "brought to you by X" or "sponsored by X" patterns
        sponsor_patterns = [
            r'brought to you by\s+([A-Z][a-zA-Z0-9\s]+?)(?:\.|,|!|\s+is|\s+where|\s+the)',
            r'sponsored by\s+([A-Z][a-zA-Z0-9\s]+?)(?:\.|,|!|\s+is|\s+where|\s+the)',
            r'thanks to\s+([A-Z][a-zA-Z0-9\s]+?)(?:\s+for|\.|,|!)',
        ]

        for pattern in sponsor_patterns:
            match = re.search(pattern, ad_text, re.IGNORECASE)
            if match:
                sponsor = match.group(1).strip()
                if len(sponsor) < 50:
                    return sponsor

        return None

    @staticmethod
    def extract_sponsor_from_reason(text: str) -> str | None:
        """Extract a sponsor name from an LLM ad-reason string, else None.

        A brand is a capitalized run narrowed to the span a domain in the same text
        agrees with; the LLM rewords reasons each run, so phrase-keyed patterns miss.
        """
        if not text:
            return None
        # A reason that is entirely the model explaining itself names no
        # advertiser, and a capitalized run inside it is just its first word.
        if is_sponsor_reasoning_rationale(text):
            return None
        # Prose that never mentions advertising names no advertiser either.
        # Without this the first capitalized word of any sentence becomes a
        # brand: "Discussion of the guest's new book" gave "Discussion".
        if not mentions_advertising(text):
            return None
        # Input cap, same reason as the bounded quantifiers above: this runs on
        # whatever string the model put in the field.
        text = text[:REASON_DESCRIPTION_MAX]

        # The first advertiser named labels the break, so stop at the first
        # usable run: a later one with a URL must not win the label.
        words = next(
            (w for w in (_brand_run_words(m.group(0))
                         for m in _BRAND_RUN_RE.finditer(text)) if w),
            None)
        if not words:
            return None

        domains = {squash_brand(m.group(1)) for m in _DOMAIN_RE.finditer(text)}
        # A domain fixes both brand ends, so search spans, not prefixes ("Full
        # ZipRecruiter" narrows without a blind trim). Leftmost-longest first so
        # "Jack Archer" is not cut to "Jack".
        span_words = words[:MAX_SPAN_WORDS]
        spans = [(squash_brand(' '.join(span_words[i:j])), i, j)
                 for i in range(len(span_words))
                 for j in range(len(span_words), i, -1)]
        for match_domain in (domains.__contains__, _starts_any(domains)):
            for head, i, j in spans:
                if head and match_domain(head):
                    return ' '.join(span_words[i:j])
        # Nothing agrees, so there is no signal for where the brand ends. Cap
        # it: past this a run is the model describing the product, not naming
        # a brand ("LEGO Land Discovery Center Westchester Ninjago event").
        return ' '.join(words[:MAX_BRAND_WORDS])

    @staticmethod
    def own_site_tokens(podcast_name: str) -> set:
        """Domain labels formed from the show's own name, not advertisers.

        Runs of two or more words plus the whole name; a single title word can be a real brand."""
        words = re.findall(r'[a-z0-9]+', (podcast_name or '').lower())
        runs = [''.join(words[i:j])
                for i in range(len(words))
                for j in range(i + 2, len(words) + 1)]
        runs.append(''.join(words))
        return {token for token in runs if len(token) >= 4}

    @staticmethod
    def extract_sponsors_from_transcript(text: str, ad_reason: str = None,
                                         exclude: set = None) -> set:
        """Return lowercase brand tokens from domains, spoken "dot com" and the ad reason.

        ``exclude`` drops non-advertiser tokens (see own_site_tokens), so the host's
        own site is not read as ad content. merge_same_sponsor_ads uses this to
        test whether adjacent ads share a brand.
        """
        sponsors = set()
        if not text:
            text = ''
        text_lower = text.lower()

        # Extract domain names from URLs (e.g., "vention" from "ventionteams.com").
        # is_brand_token, not a length floor: these tokens reach boundary
        # extension as advertisers, where a generic web word moves a cut.
        for match in _URL_BRAND_RE.finditer(text_lower):
            if is_brand_token(match.group(1)):
                sponsors.add(match.group(1))

        # Also look for explicit "dot com" mentions
        for match in _DOTCOM_RE.finditer(text_lower):
            if is_brand_token(match.group(1)):
                sponsors.add(match.group(1))

        # Brand in the ad reason: reuse the labeler so merging sees the same brand
        # the marker was labeled with.
        brand = SponsorService.extract_sponsor_from_reason(ad_reason)
        if brand:
            squashed = squash_brand(brand)
            if len(squashed) > 2 and squashed not in NON_BRAND_WORDS:
                sponsors.add(squashed)

        return sponsors - (exclude or set())

    # ========== CRUD Wrappers ==========

    def add_sponsor(self, name: str, aliases: list[str] = None,
                    category: str = None, segment_category: str = None) -> int:
        """Add a new sponsor. Returns sponsor ID."""
        sponsor_id = self.db.create_known_sponsor(
            name, aliases, category, segment_category=segment_category)
        self.invalidate_cache()
        return sponsor_id

    def update_sponsor(self, sponsor_id: int, **kwargs) -> bool:
        """Update a sponsor."""
        result = self.db.update_known_sponsor(sponsor_id, **kwargs)
        if result:
            self.invalidate_cache()
        return result

    def delete_sponsor(self, sponsor_id: int) -> tuple:
        """Permanently delete a sponsor. Linked patterns are unlinked, not
        deleted. Returns (deleted, unlinked_patterns)."""
        deleted, unlinked = self.db.hard_delete_known_sponsor(sponsor_id)
        if deleted:
            self.invalidate_cache()
        return deleted, unlinked

    def add_normalization(self, pattern: str, replacement: str, category: str) -> int:
        """Add a new normalization. Returns normalization ID."""
        norm_id = self.db.create_sponsor_normalization(pattern, replacement, category)
        self.invalidate_cache()
        return norm_id

    def update_normalization(self, norm_id: int, **kwargs) -> bool:
        """Update a normalization."""
        result = self.db.update_sponsor_normalization(norm_id, **kwargs)
        if result:
            self.invalidate_cache()
        return result

    def delete_normalization(self, norm_id: int) -> bool:
        """Delete (deactivate) a normalization."""
        result = self.db.delete_sponsor_normalization(norm_id)
        if result:
            self.invalidate_cache()
        return result
