"""Which registry brands a block of ad text actually reads, and which of them are another advertiser."""
from functools import lru_cache

from brand_matchers import (
    brand_match_candidates, find_foreign_sponsors, get_sponsor_row_or_stub, normalize_aliases)
from sponsor_service import has_brand_evidence, has_sponsorship_cue
from utils.constants import MIN_BRAND_MATCH_CHARS
from utils.text import pattern_offsets, word_boundary_re


# Non-ASCII chars that re.IGNORECASE equates with an ASCII letter but str.lower() does not map to it.
_ASCII_FOLD = str.maketrans({'\u017f': 's', '\u0131': 'i', '\u0130': 'i'})


@lru_cache(maxsize=8192)
def _match_terms(name: str, aliases) -> tuple[tuple[str, ...], bool]:
    """A brand's stripped match terms and whether all are ASCII, from its name and aliases (JSON string, tuple or None)."""
    row = {'name': name, 'aliases': list(aliases) if isinstance(aliases, tuple) else aliases}
    terms = tuple(variant.strip() for variant in brand_match_candidates(row)
                  if len(variant) >= MIN_BRAND_MATCH_CHARS)
    return terms, bool(terms) and all(term.isascii() for term in terms)


def _brand_row(brand) -> dict | None:
    """A sponsor-row shape for a registry row or a bare brand string."""
    if isinstance(brand, dict):
        return brand if (brand.get('name') or '').strip() else None
    name = str(brand).strip() if brand else ''
    return get_sponsor_row_or_stub(None, name) if name else None


def brand_mention_offsets(text: str, brands, compiled=None) -> dict[str, list[int]]:
    """Word-boundary offsets of each brand's mentions in `text`, by name.
    Absent brands are omitted, so len() counts distinct advertisers. ``compiled`` is
    SponsorService's matcher cache by canonical name; brands missing from it are compiled here."""
    if not text or not brands:
        return {}
    patterns = {}
    folded = None
    for brand in brands:
        row = _brand_row(brand)
        if row is None:
            continue
        aliases = row.get('aliases')
        if isinstance(aliases, list):
            aliases = tuple(str(a) for a in aliases if a)
        elif not isinstance(aliases, (str, tuple)):
            aliases = None
        terms, ascii_only = _match_terms(row['name'], aliases)
        # A whole-word match contains the literal term, so skip brands whose ASCII terms are absent.
        if ascii_only:
            if folded is None:
                folded = text.translate(_ASCII_FOLD).lower()
            if not any(term in folded for term in terms):
                continue
        pattern = (compiled or {}).get(row['name']) or word_boundary_re(terms)
        if pattern is not None:
            patterns[row['name']] = pattern
    return pattern_offsets(text, patterns)


def _bare_word_without_evidence(row, text) -> bool:
    """Whether text names row only through single words that neither evidence nor a sponsorship cue backs."""
    lowered = text.lower()
    aliases = normalize_aliases(row.get('aliases')) if row else []
    hits = [term for term in [row['name'], *aliases]
            if word_boundary_re([term.lower()]).search(lowered)] if row else []
    return (bool(hits) and all(len(term.split()) == 1 for term in hits)
            and not has_brand_evidence(row['name'], text, aliases)
            and not any(has_sponsorship_cue(term, text) for term in hits))


def contaminating_brands(ad_text: str, declared: set, rows: list[dict], compiled=None) -> list[str]:
    """Registry brands outside `declared` (lowercased names of the labeled sponsor) read inside the span.
    Two mentions is the validator's bar for a real read, so a single passing name-drop does not count,
    and a one-word name needs brand evidence. ``compiled`` is SponsorService's matcher cache."""
    # Word-boundary hits, not substring counts: "cramped" is not a Ramp read.
    mentions = brand_mention_offsets(ad_text, rows, compiled)
    by_name = {row['name']: row for row in rows}
    repeated = [by_name[name] for name, offsets in mentions.items() if len(offsets) >= 2 and name in by_name]
    return sorted(
        name for name in find_foreign_sponsors(ad_text, declared, repeated)
        if not _bare_word_without_evidence(by_name.get(name), ad_text))
