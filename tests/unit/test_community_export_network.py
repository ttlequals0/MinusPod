"""Export readiness against the cached AdSieve sponsor list: no new-sponsor warning for a listed name, a spelling suggestion otherwise."""
import pytest

import community_network
from community_export import check_readiness
from tests.unit.test_community_export import _FakeDB, _pattern, _sponsor

TEXT = ('Go to {n} dot com slash show to start your free trial. Save ten percent on your first order '
        'with code SHOW. {n} gives you the tools to launch any idea.')


def run(monkeypatch, name, network, ids=(42,)):
    calls = []

    def spellings(db):
        calls.append(1)
        return network

    monkeypatch.setattr(community_network, 'spellings_by_key', spellings)
    patterns = {i: _pattern(id=i, text=TEXT.format(n=name)) for i in ids}
    db = _FakeDB(patterns, [_sponsor(name=name)])
    _ready, rejected, warnings, _omitted, _tiers = check_readiness(list(ids), db, unused_days=90)
    assert rejected == []
    return warnings, calls


def codes(warnings):
    return [w['code'] for entry in warnings for w in entry['warnings']]


def test_an_unlisted_unknown_sponsor_is_still_new(monkeypatch):
    warnings, _ = run(monkeypatch, 'Zorbex', {})
    assert warnings[0]['warnings'] == [{'code': 'new_sponsor', 'message': 'new sponsor, check the spelling'}]


def test_a_sponsor_on_the_network_list_is_not_new(monkeypatch):
    warnings, _ = run(monkeypatch, 'Zorbex', {'zorbex': 'Zorbex'})
    assert warnings == []


def test_a_listed_alias_is_not_new_and_suggests_the_network_spelling(monkeypatch):
    warnings, _ = run(monkeypatch, 'Zorbex', {'zorbex': 'Zorbex Labs'})
    assert warnings[0]['warnings'] == [{
        'code': 'sponsor_spelling', 'message': 'AdSieve lists this sponsor as Zorbex Labs',
        'suggestion': 'Zorbex Labs'}]


def test_a_different_case_suggests_the_network_spelling(monkeypatch):
    warnings, _ = run(monkeypatch, 'zorbex', {'zorbex': 'Zorbex'})
    assert warnings[0]['warnings'][0]['suggestion'] == 'Zorbex' and 'new_sponsor' not in codes(warnings)


def test_a_close_match_keeps_the_new_sponsor_warning_with_a_suggestion(monkeypatch):
    warnings, _ = run(monkeypatch, 'Zorbexx', {'zorbex': 'Zorbex'})
    assert warnings[0]['warnings'] == [{
        'code': 'new_sponsor', 'message': 'new sponsor, check the spelling (AdSieve lists Zorbex)',
        'suggestion': 'Zorbex'}]


@pytest.mark.parametrize('network', [{'zo': 'Zo'}, {'quasar': 'Quasar'}])
def test_a_short_or_unrelated_name_gives_no_suggestion(monkeypatch, network):
    warnings, _ = run(monkeypatch, 'Zorbex', network)
    assert warnings[0]['warnings'] == [{'code': 'new_sponsor', 'message': 'new sponsor, check the spelling'}]


def test_the_list_is_loaded_once_per_run(monkeypatch):
    _, calls = run(monkeypatch, 'Zorbex', {}, ids=(42, 43, 44))
    assert len(calls) == 1


def test_the_list_is_not_loaded_when_no_pattern_needs_it(monkeypatch):
    _, calls = run(monkeypatch, 'Squarespace', {})
    assert calls == []
