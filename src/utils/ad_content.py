"""Whether transcript text still reads as ad copy; shared by boundary extension and the slot cap."""
import re

from config import AD_CONTENT_PHONE_PATTERNS, AD_CONTENT_PROMO_PHRASES, AD_CONTENT_URL_PATTERNS
from sponsor_context import (
    BARE_LINK_RE, BRAND_LINK_RE, COMMERCIAL_CONTEXT_RE, CTA_LINK_RE, SPONSOR_THANKS_RE,
    domain_labels,
)
from utils.constants import is_brand_token, mentions_advertising

_OFFER_RE = re.compile(
    r'\$\s?\d|\d\s*%|\b(?:dollars?|bucks|percent)\b|'
    r'\b(?:promo|offer|coupon|discount|referral)\s+code\b|\b(?:click|download|learn\s+more)\b',
    re.IGNORECASE)


def text_has_ad_content(text: str, sponsor_names: set = None) -> bool:
    """Check if lowercase text contains ad-like content indicators.

    sponsor_names are lowercase names of the parent ad.
    """
    if not text:
        return False

    if sponsor_names:
        for sponsor in sponsor_names:
            if sponsor in text:
                return True

    for pattern_list in (AD_CONTENT_URL_PATTERNS, AD_CONTENT_PHONE_PATTERNS,
                         AD_CONTENT_PROMO_PHRASES):
        for pattern in pattern_list:
            if pattern in text:
                return True

    return False


def _spoken(text: str) -> str:
    return ' '.join(re.sub(r'[^a-z0-9]+', ' ', text.lower().replace('.', ' dot ')).split())


def _names_sponsor(text: str, sponsors) -> bool:
    haystack = f' {_spoken(text)} '
    for sponsor in sponsors:
        names = {_spoken(sponsor), *map(_spoken, domain_labels(str(sponsor)))}
        if any(name and is_brand_token(name) and f' {name} ' in haystack for name in names):
            return True
    return False


def tail_may_be_ad(text: str, sponsors=()) -> bool:
    """Whether text could still be ad copy: any ad evidence at all, so a doubtful tail stays in the cut."""
    if not text:
        return False
    lowered = text.lower()
    flat = re.sub(r'\s+\.', '.', lowered)
    return bool(
        mentions_advertising(text)
        or text_has_ad_content(flat)
        or domain_labels(text)
        or any(rx.search(flat) for rx in (
            COMMERCIAL_CONTEXT_RE, BRAND_LINK_RE, BARE_LINK_RE, CTA_LINK_RE,
            SPONSOR_THANKS_RE, _OFFER_RE))
        or _names_sponsor(text, sponsors))
