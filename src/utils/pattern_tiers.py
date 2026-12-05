"""Which sharing tiers a pattern can use and the narrowest that fits; wire tier names map to local scopes here only."""
from dataclasses import dataclass

from database.podcasts import effective_dai_platform

TIER_ALL = 'all'
TIER_NETWORK = 'network'
TIER_AD_PLATFORM = 'ad_platform'
TIER_SHOW = 'show'
TIER_NAMES = (TIER_SHOW, TIER_NETWORK, TIER_AD_PLATFORM, TIER_ALL)
TIER_ID_FIELDS = {TIER_NETWORK: 'network_id', TIER_AD_PLATFORM: 'ad_platform_id', TIER_SHOW: 'show_guid'}


@dataclass(frozen=True)
class Tier:
    name: str
    scope: str
    reach: int  # how far it reaches: a show, one network or ad platform, everyone
    pattern_field: str | None = None  # pattern column holding its id when no feed is known
    facts_field: str | None = None  # FeedFacts field holding its id
    shareable_field: str | None = None  # FeedFacts flag saying the feed may use it
    no_feed_reason: str | None = None
    blocked_reason: str | None = None


# Narrowest first; the order is also the tie order between equally wide tiers.
TIERS = (
    Tier(TIER_SHOW, 'podcast', 1, facts_field='source_guid'),
    Tier(TIER_NETWORK, 'network', 2, 'network_id', 'network_id', 'network_shareable',
         'no network is known for this pattern, so it cannot be shared at network level',
         "this show's network was typed in or not detected, so the pattern cannot be shared at network level"),
    Tier(TIER_AD_PLATFORM, 'platform', 2, 'dai_platform', 'dai_platform', 'platform_shareable',
         'no ad platform is known for this pattern, so it cannot be shared at ad platform level',
         "this show's ad platform was not detected, so the pattern cannot be shared at ad platform level"),
    Tier(TIER_ALL, 'global', 3),
)
_BY_NAME = {t.name: t for t in TIERS}
_ORDER = {t.name: i for i, t in enumerate(TIERS)}
SCOPE_TO_TIER = {t.scope: t.name for t in TIERS}
TIER_TO_SCOPE = {tier: scope for scope, tier in SCOPE_TO_TIER.items()}

SHOW_ONLY_CATEGORIES = ('intro', 'outro', 'recap', 'interaction')
SELF_PROMO_TIERS = (TIER_SHOW,)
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
    platform = effective_dai_platform(podcast_row)
    return FeedFacts(
        source_guid=podcast_row.get('source_guid') or None,
        source_guid_status=podcast_row.get('source_guid_status'),
        network_shareable=not podcast_row.get('network_id_override') and bool(network) and network in network_ids,
        platform_shareable=bool(platform) and platform in platform_ids,
        network_id=network, dai_platform=platform)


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


def _blocked_reason(tier: Tier, pattern: dict, facts: FeedFacts | None, known_ids: dict) -> str | None:
    """Why the feed or pattern cannot use the tier, else None."""
    if tier.name == TIER_ALL:
        return None
    if tier.name == TIER_SHOW:
        return _show_reason(facts)
    if facts is None:
        own = pattern.get(tier.pattern_field)
        return None if pattern.get('scope') == tier.scope and own in known_ids[tier.name] else tier.no_feed_reason
    return None if getattr(facts, tier.shareable_field) else tier.blocked_reason


def pattern_tiers(pattern: dict, facts: FeedFacts | None, network_ids, platform_ids) -> TierResult:
    """The tiers a pattern may use and the narrowest reaching at least its local scope, else the widest allowed.

    `facts` is None when the pattern's feed is unknown: only its own network or platform id can then qualify.
    """
    known_ids = {TIER_NETWORK: network_ids, TIER_AD_PLATFORM: platform_ids}
    allowed, blocked = [], {}
    for name in _category_tiers(pattern.get('category')):
        reason = _blocked_reason(_BY_NAME[name], pattern, facts, known_ids)
        if reason is None:
            allowed.append(name)
        else:
            blocked[name] = reason
    allowed.sort(key=_ORDER.__getitem__)
    return TierResult(tuple(allowed), _narrowest(allowed, pattern.get('scope')), blocked)


def _narrowest(allowed: list, scope: str | None) -> str | None:
    if not allowed:
        return None
    local = SCOPE_TO_TIER.get(scope, TIER_SHOW)
    need = _BY_NAME[local].reach
    reaching = [t for t in allowed if _BY_NAME[t].reach >= need]
    if reaching:
        return min(reaching, key=lambda t: (_BY_NAME[t].reach, t != local, _ORDER[t]))
    return max(allowed, key=lambda t: (_BY_NAME[t].reach, t == local, -_ORDER[t]))


def tier_id(tier: str | None, pattern: dict, facts: FeedFacts | None) -> str | None:
    """The id that travels with a tier: the feed's source guid, network id or platform id; the all tier has none.

    Never the local slug or a URL. Without a feed the pattern's own stored ids stand in, as pattern_tiers allows.
    """
    spec = _BY_NAME.get(tier)
    if spec is None or spec.facts_field is None:
        return None
    if facts:
        return getattr(facts, spec.facts_field)
    return pattern.get(spec.pattern_field) if spec.pattern_field else None
