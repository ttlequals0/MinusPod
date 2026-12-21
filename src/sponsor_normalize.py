"""Sponsor name sanitization and known_sponsors FK resolution.

All sponsor writes go through `get_or_create_known_sponsor()`, so
`known_sponsors` is the only place sponsor names live.
"""
import logging
import re
import string
from functools import lru_cache

from utils.constants import (
    NON_SPONSOR_LINK_DOMAINS, is_brand_token,
    is_hosting_platform_name, is_non_brand_name, strip_apostrophe_suffixes,
)

logger = logging.getLogger(__name__)


_STRIP_CHARS = string.whitespace + '\'"`.,;:!?-'
_MAX_LENGTH = 100
# The curly apostrophe is normalized by the shared helper, so one spelling.
_POSSESSIVE_SUFFIXES = ("'s",)
# Names are stored as typed, so a lookup has to try each spelling.
_POSSESSIVE_SPELLINGS = ("'s", "\u2019s")


# Substring match: the validator's confidence boost relies on hits like "visitacme.com".
SPONSOR_SUBSTRING_PATTERNS = re.compile(
    r'(?:betterhelp|athletic\s*greens|ag1|squarespace|nordvpn|'
    r'expressvpn|hellofresh|audible|masterclass|ziprecruiter|'
    r'raycon|manscaped|stamps\.com|indeed|linkedin|'
    r'casper|helix|brooklinen|bombas|calm|headspace|'
    r'better\s*help|honey|simplisafe|wix|shopify|'
    r'bluechew|roman|hims|keeps|factor|noom|'
    r'magic\s*spoon|athletic\s*brewing|liquid\s*iv)',
    re.IGNORECASE
)

# Whole words only, so "keeps" and "romance" do not yield description sponsors.
DESCRIPTION_SPONSOR_PATTERNS = re.compile(
    rf'(?<!\w){SPONSOR_SUBSTRING_PATTERNS.pattern}(?!\w)', re.IGNORECASE)

# Domains from href URLs (e.g., "bitwarden.com/twit" -> "bitwarden").
_DESCRIPTION_HREF_RE = re.compile(
    r'href=["\']?(?:https?://)?(?:www\.)?([a-z0-9-]+)\.(?:com|io|co|net|org)',
    re.IGNORECASE)


@lru_cache(maxsize=64)
def extract_description_sponsors(episode_description: str | None) -> frozenset:
    """Lowercase sponsor names from a description; cached and shared by detector and validator."""
    sponsors = set()
    if not episode_description:
        return frozenset()

    for match in _DESCRIPTION_HREF_RE.finditer(episode_description):
        domain = match.group(1).lower()
        # A description links to its host, its apps, and its socials next
        # to its sponsors, and a short outlet token matches normal speech.
        if domain in NON_SPONSOR_LINK_DOMAINS or not is_brand_token(domain):
            continue
        sponsors.add(domain)

    # Both the spoken form and the squashed one are kept, so "liquid iv"
    # confirms against a transcript however the brand is written.
    for match in DESCRIPTION_SPONSOR_PATTERNS.finditer(episode_description.lower()):
        sponsor = match.group(0).lower()
        sponsors.add(sponsor)
        sponsors.add(sponsor.replace(' ', ''))

    if sponsors:
        logger.info(f"Extracted sponsors from description: {sponsors}")

    return frozenset(sponsors)


def segment_category_for(label, overrides):
    """Segment category for a sponsor label: exact name or alias match, else
    the longest known name appearing in the label as a whole word."""
    if not label or not overrides:
        return None
    key = ' '.join(str(label).split()).lower()
    if key in overrides:
        return overrides[key]
    best = None
    for name, category in overrides.items():
        if len(name) >= 3 and re.search(rf'(?<!\w){re.escape(name)}(?!\w)', key):
            if best is None or len(name) > len(best[0]):
                best = (name, category)
    return best[1] if best else None


def _possessive_base(name):
    """Base name of a trailing possessive, else None."""
    bases = strip_apostrophe_suffixes(name, _POSSESSIVE_SUFFIXES)
    return bases[0] if bases else None


def sanitize_sponsor_name(name):
    """The cleaned sponsor name get_or_create_known_sponsor would store, or None if rejected."""
    if not isinstance(name, str):
        return None
    s = name.strip(_STRIP_CHARS)
    if any(
        (ord(c) < 0x20 and c not in '\t\n\r') or ord(c) == 0x7F
        for c in s
    ):
        return None
    s = ' '.join(s.split())
    if not s or len(s) > _MAX_LENGTH:
        return None
    if is_non_brand_name(s) or is_hosting_platform_name(s):
        return None
    return s


def _lookup_spellings(s):
    """Spellings find_known_sponsor tries for a cleaned name, in order."""
    base = _possessive_base(s)
    if base:
        return [s, base]
    # A possessive brand keeps its own spelling, so find it when the base name arrives.
    return [s] + [s + spelling for spelling in _POSSESSIVE_SPELLINGS]


def find_known_sponsor(db, name, conn=None):
    """Id of the known_sponsors row `name` resolves to (case, whitespace, possessive), else None.

    An active row wins by its name or any alias, so a merged-away name reaches the winner. A retired
    row matches by name only when no active row does, so a name retired as not a sponsor is reused, not recreated.
    """
    s = sanitize_sponsor_name(name)
    if s is None:
        return None
    spellings = _lookup_spellings(s)
    for spelling in spellings:
        active = db.get_active_sponsor_by_name_or_alias(spelling, conn=conn)
        if active:
            return active['id']
    for spelling in spellings:
        existing = db.get_known_sponsor_by_name(spelling, conn=conn)
        if existing:
            return existing['id']
    return None


def get_or_create_known_sponsor(db, name, conn=None, origin=None):
    """Resolve a free-text sponsor name to a `known_sponsors.id`.

    Sanitization, in order: must be a string; strip outer whitespace, quotes
    and punctuation; reject non-whitespace control chars (0x00-0x1F minus
    \\t \\n \\r, plus 0x7F); collapse internal whitespace; reject empty or
    over 100 characters.

    origin is stored on a newly created row only; callers that import from
    another instance pass 'sync'.

    Returns the existing row id on a case-insensitive match, a new row id if
    inserted, or `None` for rejected input.
    """
    found = find_known_sponsor(db, name, conn=conn)
    if found is not None:
        return found
    s = sanitize_sponsor_name(name)
    if s is None:
        return None
    return db.create_known_sponsor(name=s, origin=origin, conn=conn)


def is_known_sponsor_name(db, name):
    """Whether `name` is, as written, the name of an active known sponsor (case aside)."""
    s = sanitize_sponsor_name(name)
    if s is None or s != name:
        return False
    row = db.get_active_sponsor_by_name_or_alias(s)
    row_name = row.get('name') if isinstance(row, dict) else None
    return isinstance(row_name, str) and row_name.lower() == s.lower()
