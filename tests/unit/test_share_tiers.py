"""Allowed sharing tiers and the narrowest fit, per category and per missing feed fact."""
import pytest

from utils.pattern_tiers import (
    FeedFacts, SCOPE_TO_TIER, TIER_TO_SCOPE, feed_facts, pattern_tiers)

NETWORKS = {'npr', 'wondery'}
PLATFORMS = {'acast', 'megaphone'}
FULL = FeedFacts('aaaaaaaa-1111-4222-8333-444444444444', 'derived', True, True)


def tiers(category, scope, facts=FULL, **pattern):
    result = pattern_tiers({'category': category, 'scope': scope, **pattern}, facts, NETWORKS, PLATFORMS)
    return list(result.allowed), result.narrowest


def test_wire_and_local_names_map_one_to_one():
    assert SCOPE_TO_TIER == {'global': 'all', 'network': 'network', 'platform': 'ad_platform', 'podcast': 'show'}
    assert {TIER_TO_SCOPE[t] for t in SCOPE_TO_TIER.values()} == set(SCOPE_TO_TIER)


@pytest.mark.parametrize('category', ['intro', 'outro', 'recap', 'interaction', 'self_promo'])
@pytest.mark.parametrize('scope', ['global', 'network', 'platform', 'podcast'])
def test_show_only_categories(category, scope):
    assert tiers(category, scope) == (['show'], 'show')


@pytest.mark.parametrize('category', ['sponsor', None, 'bogus'])
def test_sponsor_reads_can_use_every_tier(category):
    assert tiers(category, 'global')[0] == ['show', 'network', 'ad_platform', 'all']


def test_cross_promo_never_goes_to_all():
    assert tiers('cross_promo', 'global')[0] == ['show', 'network', 'ad_platform']


@pytest.mark.parametrize('scope, narrowest', [
    ('podcast', 'show'), ('network', 'network'), ('platform', 'ad_platform'), ('global', 'all')])
def test_narrowest_fit_follows_the_local_scope(scope, narrowest):
    assert tiers('sponsor', scope)[1] == narrowest


def test_narrowest_never_goes_below_what_is_allowed():
    no_guid = FeedFacts(None, None, True, True)
    assert tiers('sponsor', 'podcast', no_guid) == (['network', 'ad_platform', 'all'], 'network')
    assert tiers('sponsor', 'global', no_guid)[1] == 'all'
    only_platform = FeedFacts(None, None, False, True)
    assert tiers('sponsor', 'podcast', only_platform) == (['ad_platform', 'all'], 'ad_platform')
    nothing = FeedFacts(None, 'private', False, False)
    assert tiers('sponsor', 'podcast', nothing) == (['all'], 'all')


def test_feed_with_no_source_guid_has_no_show_tier():
    for status in (None, 'private', 'self'):
        result = pattern_tiers({'category': 'intro', 'scope': 'podcast'}, FeedFacts(None, status, True, True),
                               NETWORKS, PLATFORMS)
        assert result.allowed == () and result.narrowest is None and 'show' in result.blocked


def test_blocked_reasons_tell_the_operator_what_to_do():
    reasons = {s: pattern_tiers({'category': 'intro'}, FeedFacts(None, s, True, True),
                                NETWORKS, PLATFORMS).blocked['show'] for s in ('private', 'self', None)}
    assert 'feed is private' in reasons['private']
    assert 'served by this instance' in reasons['self']
    assert 'refresh the feed' in reasons[None]


def test_undetected_network_and_platform_remove_those_tiers():
    assert tiers('sponsor', 'global', FeedFacts('g', 'declared', False, True))[0] == ['show', 'ad_platform', 'all']
    assert tiers('sponsor', 'global', FeedFacts('g', 'declared', True, False))[0] == ['show', 'network', 'all']


@pytest.mark.parametrize('row, network_ok, platform_ok', [
    ({'network_id': 'npr', 'dai_platform': 'acast'}, True, True),
    ({'network_id': 'npr', 'network_id_override': 'My Network', 'dai_platform': 'acast'}, False, True),
    ({'network_id': 'typed-in', 'dai_platform': 'acast'}, False, True),
    ({'network_id': None, 'dai_platform': None}, False, False),
    ({'network_id': 'npr', 'dai_platform': 'unlisted'}, True, False),
])
def test_feed_facts_check_the_active_lists(row, network_ok, platform_ok):
    facts = feed_facts({'source_guid': 'g', **row}, NETWORKS, PLATFORMS)
    assert (facts.network_shareable, facts.platform_shareable) == (network_ok, platform_ok)


def test_retired_rows_count_as_undetected():
    active_networks, active_platforms = {'wondery'}, {'megaphone'}  # npr and acast retired
    facts = feed_facts({'network_id': 'npr', 'dai_platform': 'acast', 'source_guid': 'g'},
                       active_networks, active_platforms)
    assert (facts.network_shareable, facts.platform_shareable) == (False, False)


def test_pattern_with_no_feed_gets_only_what_its_own_data_justifies():
    def run(**p):
        r = pattern_tiers({'category': 'sponsor', **p}, None, NETWORKS, PLATFORMS)
        return list(r.allowed), r.narrowest
    assert run(scope='global') == (['all'], 'all')
    assert run(scope='network', network_id='npr') == (['network', 'all'], 'network')
    assert run(scope='network', network_id='typed-in') == (['all'], 'all')
    assert run(scope='platform', dai_platform='acast') == (['ad_platform', 'all'], 'ad_platform')
    assert run(scope='platform', dai_platform='unlisted') == (['all'], 'all')
    assert run(scope='podcast', network_id='npr') == (['all'], 'all')
    intro = pattern_tiers({'category': 'intro', 'scope': 'global'}, None, NETWORKS, PLATFORMS)
    assert intro.allowed == () and 'no show is known' in intro.blocked['show']
