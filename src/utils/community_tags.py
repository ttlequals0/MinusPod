"""Contract pin, pattern source constants, sponsor seed and PII constants for community patterns."""
from __future__ import annotations

import csv
import os
import re
from functools import lru_cache
from urllib.parse import urlsplit


_SEED_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'seed_data')

# Upstream MinusPod repo identity, used by the update checker.
GITHUB_REPO = 'ttlequals0/MinusPod'

ADSIEVE_BATCH_LIMIT = 50  # patterns per submission or selected cleanup run; the UI repeats it

# ad_patterns.source values. Centralized so API/DB/UI agree on spelling.
PATTERN_SOURCE_LOCAL = 'local'
PATTERN_SOURCE_COMMUNITY = 'community'
PATTERN_SOURCE_IMPORTED = 'imported'
# Learned from SponsorBlock data (CC BY-NC-SA 4.0): an own source that never leaves for AdSieve.
PATTERN_SOURCE_SPONSORBLOCK = 'sponsorblock'
REJECT_SPONSORBLOCK = 'sponsorblock_source'
REASON_SPONSORBLOCK = 'Learned from SponsorBlock data, which cannot be shared to AdSieve.'

# disabled_reason values a community sync writes itself.
DISABLED_TIER_UNPLACEABLE = 'tier_unplaceable'
DISABLED_CATEGORY_FILTERED = 'category_filtered'
DISABLED_LANGUAGE_FILTERED = 'language_filtered'
DISABLED_DOWNVOTED = 'community_downvoted'
DISABLED_TAKEDOWN = 'community_takedown'

# The public AdSieve server; operators can point an instance elsewhere in Settings.
DEFAULT_SERVER_URL = 'https://adsieve.minuspod.app'
SERVER_URL_KEY = 'community_server_url'
SERVER_CHANGED_KEY = 'community_server_changed'


def server_origin(url: str) -> str:
    """scheme://host:port with the scheme's default port filled in, so https://x and https://x:443 match."""
    parts = urlsplit(url)
    port = parts.port or {'http': 80, 'https': 443}.get(parts.scheme)
    return f"{parts.scheme}://{parts.hostname or ''}" + (f":{port}" if port else '')


CONSENT_NEITHER = 'neither'
CONSENT_RECEIVE = 'receive'
CONSENT_CONTRIBUTE = 'contribute'
CONSENTS = (CONSENT_NEITHER, CONSENT_RECEIVE, CONSENT_CONTRIBUTE)
SYNC_FREQUENCIES = ('daily', 'weekly')
PINNED_CONTRACT_VERSION = '0.19.0'
PATTERN_SOURCES: frozenset[str] = frozenset({
    PATTERN_SOURCE_LOCAL, PATTERN_SOURCE_COMMUNITY, PATTERN_SOURCE_IMPORTED, PATTERN_SOURCE_SPONSORBLOCK,
})


def own_source_sql(alias: str = '') -> str:
    """SQL test for the operator's own pattern (local, imported or sponsorblock): every source except community."""
    return f"{alias + '.' if alias else ''}source != '{PATTERN_SOURCE_COMMUNITY}'"


@lru_cache(maxsize=1)
def sponsor_seed() -> list[dict[str, object]]:
    """List of {name, aliases: List[str]} read from
    `src/seed_data/validator_known_sponsors.csv`.

    The DB seed (see `_reseed_known_sponsors`) is gated by `sponsor_seed_revision`, so CSV edits no longer reach existing
    instances. This list sets the spelling a readiness check ships, flags absent sponsors as new, and is the
    prompt allowlist for synced sponsor names.

    Names are verbatim; aliases are pipe-delimited in the CSV.
    """
    path = os.path.join(_SEED_DIR, 'validator_known_sponsors.csv')
    rows: list[dict[str, object]] = []
    with open(path, 'r', encoding='utf-8') as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            name = (row.get('name') or '').strip()
            if not name:
                continue
            aliases_raw = (row.get('aliases') or '').strip()
            aliases = [a.strip() for a in aliases_raw.split('|') if a.strip()] if aliases_raw else []
            rows.append({'name': name, 'aliases': aliases})
    return rows


# Consumer email domains: stripped on export (best-effort, tunable).
CONSUMER_EMAIL_DOMAINS: frozenset[str] = frozenset({
    'gmail.com', 'yahoo.com', 'aol.com', 'hotmail.com', 'outlook.com',
    'icloud.com', 'me.com', 'mac.com', 'protonmail.com', 'proton.me',
    'mail.com', 'gmx.com', 'gmx.net', 'yandex.com', 'yandex.ru',
    'qq.com', '163.com', 'live.com', 'msn.com', 'hey.com', 'fastmail.com',
    'tutanota.com',
})

# Toll-free prefixes: phone numbers using these are kept in export text.
# Everything else matched by the phone regex is stripped.
TOLLFREE_PREFIXES_NANP: tuple[str, ...] = ('800', '833', '844', '855', '866', '877', '888')
TOLLFREE_PREFIXES_UK: tuple[str, ...] = ('0800', '0808')
TOLLFREE_PREFIX_AU: str = '1800'
TOLLFREE_PREFIX_UIFN: str = '+800'


# Conservative phone regex: must have at least one dash/paren/dot/space separator
# or a country code prefix. Bare 7-10 digit runs (likely codes, dates, etc.) are
# left alone. Captures the leading dialable prefix to classify toll-free.
PHONE_REGEX = re.compile(
    r'''(?x)
    (?<![\d.])                                  # not preceded by digit/dot
    (
        (?:\+?\d{1,3}[-.\s])?                   # optional country code
        (?:\(?(\d{3,4})\)?[-.\s])               # area/prefix with separator
        \d{3}[-.\s]?\d{3,4}                     # local
    )
    (?!\d)                                      # not followed by digit
    ''',
)

EMAIL_REGEX = re.compile(r'\b([A-Za-z0-9._%+-]+)@([A-Za-z0-9.-]+\.[A-Za-z]{2,})\b')

# Canonicalization stopwords for dedupe (token-bounded only).
CANONICAL_STOPWORDS: frozenset[str] = frozenset({
    'the', 'a', 'an', 'is', 'are', 'was', 'were', 'to', 'of', 'for', 'by',
    'and', 'or', 'but', 'in', 'on', 'at', 'with', 'from', 'this', 'that',
    'you', 'your', 'we', 'our', 'my', 'me', 'it', 'its', 'as',
})


CANONICAL_DAYS: frozenset[str] = frozenset({
    'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday', 'sunday',
    'mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun',
})

CANONICAL_MONTHS: frozenset[str] = frozenset({
    'january', 'february', 'march', 'april', 'may', 'june', 'july',
    'august', 'september', 'october', 'november', 'december',
    'jan', 'feb', 'mar', 'apr', 'jun', 'jul', 'aug', 'sep', 'sept',
    'oct', 'nov', 'dec',
})

CANONICAL_RELATIVE_TIME: frozenset[str] = frozenset({
    'today', 'tomorrow', 'yesterday', 'tonight', 'weekend', 'weekday',
})

YEAR_REGEX = re.compile(r'\b(19|20)\d{2}\b')
DATE_REGEX = re.compile(r'\b\d{1,2}[/\-]\d{1,2}(?:[/\-]\d{2,4})?\b')


def is_tollfree(phone_match: str) -> bool:
    """Return True if the captured phone string starts with a toll-free prefix."""
    digits_only = re.sub(r'[^\d+]', '', phone_match)
    # Strip optional leading +1 for NANP
    if digits_only.startswith('+1'):
        digits_only = digits_only[2:]
    elif digits_only.startswith('1') and len(digits_only) > 10:
        digits_only = digits_only[1:]
    if digits_only.startswith(TOLLFREE_PREFIXES_NANP):
        return True
    if digits_only.startswith(TOLLFREE_PREFIXES_UK):
        return True
    if digits_only.startswith(TOLLFREE_PREFIX_AU):
        return True
    if phone_match.startswith(TOLLFREE_PREFIX_UIFN):
        return True
    return False
