"""Which sharing tiers a pattern can use, and the narrowest that fits.

Wire names are the export vocabulary (all, network, ad_platform, show); local scopes keep their own
names (global, network, platform, podcast). The mapping lives here and nowhere else.
Pure: the caller passes the feed facts and the active ad scope ids, so one readiness run reads them once.
"""
from dataclasses import dataclass

TIER_ALL = 'all'
TIER_NETWORK = 'network'
TIER_AD_PLATFORM = 'ad_platform'
TIER_SHOW = 'show'

SCOPE_TO_TIER = {'global': TIER_ALL, 'network': TIER_NETWORK, 'platform': TIER_AD_PLATFORM, 'podcast': TIER_SHOW}
TIER_TO_SCOPE = {tier: scope for scope, tier in SCOPE_TO_TIER.items()}

# How far a tier reaches: a show, one network or ad platform, everyone.
_REACH = {TIER_SHOW: 1, TIER_NETWORK: 2, TIER_AD_PLATFORM: 2, TIER_ALL: 3}
# Tie order between equally wide tiers when the local scope does not decide.
_TIE_ORDER = (TIER_SHOW, TIER_NETWORK, TIER_AD_PLATFORM, TIER_ALL)

SHOW_ONLY_CATEGORIES = ('intro', 'outro', 'recap', 'interaction')
# open: the design lists self promo under the show tier and does not say it may not go wider; show only is the narrower reading.
SELF_PROMO_TIERS = (TIER_SHOW,)
# open: the design puts a cross-promo on the ad platform tier; all is left out as the wider reading.
CROSS_PROMO_TIERS = (TIER_NETWORK, TIER_AD_PLATFORM, TIER_SHOW)
SPONSOR_TIERS = (TIER_ALL, TIER_NETWORK, TIER_AD_PLATFORM, TIER_SHOW)

REASON_NO_FEED = 'no feed is known for this pattern'


@dataclass(frozen=True)
class FeedFacts:
    """What a pattern's originating feed allows, read once per run."""
    source_guid: str | None
    source_guid_status: str | None
    network_shareable: bool
    platform_shareable: bool
    network_id: str | None = None
    dai_platform: str | None = None


@dataclass(frozen=True)
class TierResult:
    allowed: tuple
    narrowest: str | None
    blocked: dict  # tier -> operator-facing reason, for tiers the category allows but the feed facts do not


def feed_facts(podcast_row: dict, network_ids, platform_ids) -> FeedFacts:
    """Facts from a podcasts row and the active ad scope ids.

    A typed-in network (an override), a network that is not an active list row, or a retired one cannot be shared.
    """
    network = podcast_row.get('network_id')
    return FeedFacts(
        source_guid=podcast_row.get('source_guid') or None,
        source_guid_status=podcast_row.get('source_guid_status'),
        network_shareable=not podcast_row.get('network_id_override') and bool(network) and network in network_ids,
        platform_shareable=bool(podcast_row.get('dai_platform')) and podcast_row['dai_platform'] in platform_ids,
        network_id=network, dai_platform=podcast_row.get('dai_platform'))


def _category_tiers(category: str | None) -> tuple:
    if category in SHOW_ONLY_CATEGORIES:
        return (TIER_SHOW,)
    if category == 'self_promo':
        return SELF_PROMO_TIERS
    if category == 'cross_promo':
        return CROSS_PROMO_TIERS
    return SPONSOR_TIERS


def _show_reason(facts: FeedFacts | None) -> str | None:
    if facts is None:
        return "no show is known for this pattern, so it cannot be shared at show level"
    if facts.source_guid:
        return None
    if facts.source_guid_status == 'private':
        return "this show's feed is private, so the pattern cannot be shared at show level"
    if facts.source_guid_status == 'self':
        return "this show's feed is served by this instance, so the pattern cannot be shared at show level"
    return "this show has no source guid yet; refresh the feed and check again"


def _network_reason(pattern: dict, facts: FeedFacts | None, network_ids) -> str | None:
    if facts is None:
        own = pattern.get('network_id')
        return None if pattern.get('scope') == 'network' and own in network_ids else \
            'no network is known for this pattern, so it cannot be shared at network level'
    if facts.network_shareable:
        return None
    return "this show's network was typed in or not detected, so the pattern cannot be shared at network level"


def _platform_reason(pattern: dict, facts: FeedFacts | None, platform_ids) -> str | None:
    if facts is None:
        own = pattern.get('dai_platform')
        return None if pattern.get('scope') == 'platform' and own in platform_ids else \
            'no ad platform is known for this pattern, so it cannot be shared at ad platform level'
    if facts.platform_shareable:
        return None
    return "this show's ad platform was not detected, so the pattern cannot be shared at ad platform level"


def pattern_tiers(pattern: dict, facts: FeedFacts | None, network_ids, platform_ids) -> TierResult:
    """The tiers a pattern may use and the narrowest that fits.

    `facts` is None for a pattern with no originating feed (its podcast is unknown or deleted): it then
    gets a network or platform tier only when its own scope and stored id are on the active list, and no show tier.
    The narrowest tier is the narrowest allowed one that reaches at least as far as the pattern's local scope;
    when none does, the widest allowed one.
    """
    category = pattern.get('category')
    checks = {
        TIER_SHOW: lambda: _show_reason(facts),
        TIER_NETWORK: lambda: _network_reason(pattern, facts, network_ids),
        TIER_AD_PLATFORM: lambda: _platform_reason(pattern, facts, platform_ids),
        TIER_ALL: lambda: None,
    }
    allowed, blocked = [], {}
    for tier in _category_tiers(category):
        reason = checks[tier]()
        if reason is None:
            allowed.append(tier)
        else:
            blocked[tier] = reason
    allowed.sort(key=_TIE_ORDER.index)
    return TierResult(tuple(allowed), _narrowest(allowed, pattern.get('scope')), blocked)


def _narrowest(allowed: list, scope: str | None) -> str | None:
    if not allowed:
        return None
    local = SCOPE_TO_TIER.get(scope, TIER_SHOW)
    need = _REACH[local]
    reaching = [t for t in allowed if _REACH[t] >= need]
    if reaching:
        return min(reaching, key=lambda t: (_REACH[t], t != local, _TIE_ORDER.index(t)))
    return max(allowed, key=lambda t: (_REACH[t], t == local, -_TIE_ORDER.index(t)))


def tier_id(tier: str | None, pattern: dict, facts: FeedFacts | None) -> str | None:
    """The id that travels with a tier: the feed's source guid, network id or platform id; the all tier has none.

    Never the local slug or a URL. Without a feed the pattern's own stored ids stand in, as pattern_tiers allows.
    """
    if tier == TIER_SHOW:
        return facts.source_guid if facts else None
    if tier == TIER_NETWORK:
        return facts.network_id if facts else pattern.get('network_id')
    if tier == TIER_AD_PLATFORM:
        return facts.dai_platform if facts else pattern.get('dai_platform')
    return None
