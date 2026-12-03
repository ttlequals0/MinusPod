"""Shared intro/outro variant derivation, union, dedupe, and cap (#399).

Used by manual create, manual merge and auto-promotion. Manual patterns start
with empty variant arrays, so these are derived from text_template; merge and
promotion union arrays. Arrays stay distinct (>=95% similar phrases fold) and
capped at VARIANT_CAP.
"""
import json
from collections.abc import Sequence

from text_pattern_matcher import _extract_intro_phrase, _extract_outro_phrase
from utils.constants import VARIANT_CAP
from utils.pattern_similarity import (
    DUPLICATE_THRESHOLD,
    canonicalize_for_dedupe,
    similarity,
)



def _as_list(value) -> list[str]:
    """Coerce a variants field (list or JSON-string) into a list of strings."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            return []
    if not isinstance(value, list):
        return []
    return [v for v in value if isinstance(v, str) and v.strip()]


def derive_intro_outro(text_template: str) -> tuple[list[str], list[str]]:
    """Return ([intro], [outro]) phrases derived from a full ad template,
    each empty when extraction yields nothing."""
    if not text_template:
        return [], []
    intro = _extract_intro_phrase(text_template)
    outro = _extract_outro_phrase(text_template)
    return ([intro] if intro else []), ([outro] if outro else [])


def dedupe_and_cap(phrases: Sequence[str], cap: int = VARIANT_CAP,
                   language: str | None = None) -> list[str]:
    """Keep distinct phrases in order, dropping any >=95% similar (on the
    canonical form) to one already kept, capped at `cap`."""
    kept: list[str] = []
    kept_canon: list[str] = []
    for p in phrases:
        if not isinstance(p, str) or not p.strip():
            continue
        cp = canonicalize_for_dedupe(p, language)
        if cp and any(similarity(cp, kc) >= DUPLICATE_THRESHOLD for kc in kept_canon):
            continue
        kept.append(p)
        kept_canon.append(cp)
        if len(kept) >= cap:
            break
    return kept


def variants_for_pattern(pattern: dict) -> tuple[list[str], list[str]]:
    """Intro/outro variants for one pattern: use its stored variants, deriving
    from text_template for whichever side is empty (manual rows have none)."""
    intros = _as_list(pattern.get('intro_variants'))
    outros = _as_list(pattern.get('outro_variants'))
    if not intros or not outros:
        di, do = derive_intro_outro(pattern.get('text_template') or '')
        if not intros:
            intros = di
        if not outros:
            outros = do
    return intros, outros


def merge_variants(patterns: Sequence[dict]) -> tuple[list[str], list[str]]:
    """Union intro/outro variants across patterns (deriving where empty), then
    dedupe + cap each side. Returns (intro_variants, outro_variants)."""
    all_intros: list[str] = []
    all_outros: list[str] = []
    for p in patterns:
        intros, outros = variants_for_pattern(p)
        all_intros.extend(intros)
        all_outros.extend(outros)
    langs = {p.get('source_language') for p in patterns}
    language = langs.pop() if len(langs) == 1 else None
    return dedupe_and_cap(all_intros, language=language), dedupe_and_cap(all_outros, language=language)
