"""Scope gate shared by the text and audio matchers."""
from types import SimpleNamespace

import pytest

from text_pattern_matcher import TextPatternMatcher, pattern_passes_scope


def _filter_result(scope, pat_net, net, pat_pod, pod, source):
    matcher = TextPatternMatcher.__new__(TextPatternMatcher)
    matcher._patterns = [SimpleNamespace(scope=scope, network_id=pat_net, podcast_id=pat_pod, dai_platform=None,
                                         source=source, sponsor_id=7)]
    return bool(matcher._filter_patterns_by_scope(pod, net))


def _gate_result(scope, pat_net, net, pat_pod, pod, source):
    return pattern_passes_scope(scope, pat_net, pat_pod, podcast_id=pod, network_id=net)


# (scope, pattern network, episode network, pattern podcast, episode podcast, source, expected)
FILTER_TABLE = [
    ('global', None, None, None, None, 'local', True),
    ('global', 'n1', 'n2', 'p1', 'p2', 'local', True),
    ('network', 'n1', 'n1', None, None, 'local', True),
    ('network', 'n1', 'n2', None, None, 'local', False),
    ('network', 'n1', None, None, None, 'local', False),
    ('network', None, None, None, None, 'local', False),
    ('network', None, 'n1', None, None, 'local', False),
    ('podcast', None, None, 'p1', 'p1', 'local', True),
    ('podcast', None, None, 'p1', 'p2', 'local', False),
    ('podcast', None, None, 'p1', None, 'local', False),
    ('podcast', None, None, None, None, 'local', False),
    ('podcast', None, None, None, 'p1', 'local', False),
    ('bogus', 'n1', 'n1', 'p1', 'p1', 'local', False),
    ('global', None, None, None, None, 'community', True),
    ('network', 'n1', 'n1', None, None, 'community', True),
    ('network', 'n1', 'n2', None, None, 'community', False),
    ('podcast', None, None, 'p1', 'p1', 'community', True),
    ('podcast', None, None, 'p1', 'p2', 'community', False),
]


@pytest.mark.parametrize('case', FILTER_TABLE)
def test_filter_table(case):
    assert _filter_result(*case[:-1]) is case[-1]


@pytest.mark.parametrize('case', FILTER_TABLE)
def test_gate_matches_table(case):
    assert _gate_result(*case[:-1]) is case[-1]


# One row per rule: (scope, pattern network, episode network, pattern podcast, episode podcast, source, expected)
RULE_TABLE = [
    pytest.param('global', 'n1', None, 'p1', None, 'local', True,
                 id='global ignores network and podcast ids'),
    pytest.param(None, None, None, None, None, 'local', False, id='missing scope'),
    pytest.param('', None, None, None, None, 'local', False, id='empty scope'),
    pytest.param('network', '', '', None, None, 'local', False,
                 id='empty network ids never match'),
    pytest.param('podcast', None, None, '', '', 'local', False,
                 id='empty podcast ids never match'),
    pytest.param('network', 'n1', 'n1', 'p1', 'p2', 'local', True,
                 id='network scope ignores the podcast'),
    pytest.param('podcast', 'n1', 'n2', 'p1', 'p1', 'local', True,
                 id='podcast scope ignores the network'),
    pytest.param('global', None, None, None, None, None, True, id='missing source passes'),
    pytest.param('global', None, None, None, None, 'imported', True, id='imported source passes'),
    pytest.param('network', 'n1', 'n2', None, None, 'community', False,
                 id='community patterns follow the same scope rules'),
]


@pytest.mark.parametrize('scope,pat_net,net,pat_pod,pod,source,expected', RULE_TABLE)
def test_gate_and_filter_follow_each_rule(scope, pat_net, net, pat_pod, pod, source, expected):
    case = (scope, pat_net, net, pat_pod, pod, source)
    assert _gate_result(*case) is expected
    assert _filter_result(*case) is expected


def test_global_matches_everywhere():
    assert pattern_passes_scope('global', None, None, podcast_id='p', network_id=None)


def test_network_requires_matching_network():
    assert not pattern_passes_scope('network', 'n1', None, podcast_id='p', network_id=None)
    assert pattern_passes_scope('network', 'n1', None, podcast_id='p', network_id='n1')


def test_podcast_scope():
    assert pattern_passes_scope('podcast', None, 'p', podcast_id='p', network_id=None)


def test_unknown_scope_is_dropped():
    assert not pattern_passes_scope('bogus', None, None, podcast_id='p', network_id='n')


def test_platform_scope_needs_the_feeds_platform():
    assert pattern_passes_scope('platform', None, None, podcast_id='p', network_id=None,
                                pattern_platform='acast', platform='acast')
    assert not pattern_passes_scope('platform', None, None, podcast_id='p', network_id=None,
                                    pattern_platform='acast', platform=None)
