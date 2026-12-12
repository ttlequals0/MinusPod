"""Pattern Cleanup on sponsorblock-source patterns: selection, naming an unnamed one, apply, undo, auto-apply."""
import os
import sys
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import pattern_cleanup  # noqa: E402
from pattern_cleanup import apply_suggestion, select_candidates, undo_suggestion  # noqa: E402
from tests.unit.new_pattern_helpers import queued as _queued, run_pass as _run  # noqa: E402
from tests.unit.test_pattern_cleanup_service import (  # noqa: E402,F401
    AD, AD2, ORIGINAL_ROUTE, _fake_llm, _pattern, _reply, _review, _suggest, no_sponsor_review,
)

SB = 'sponsorblock'


@pytest.fixture(autouse=True)
def review_can_run():
    with patch.object(pattern_cleanup, 'llm_disabled', return_value=False), \
            patch.object(pattern_cleanup, 'ensure_cleanup_supported', return_value=ORIGINAL_ROUTE):
        yield


def _unnamed(db, category='sponsor', **kwargs):
    return _pattern(db, text=kwargs.pop('text', AD), sponsor=None, source=SB, category=category, **kwargs)


def test_selection_includes_sponsorblock_named_and_unnamed_but_not_community(temp_db):
    named = _pattern(temp_db, source=SB, podcast_id='show-a')
    unnamed = _unnamed(temp_db)
    local = _pattern(temp_db, text=AD2, sponsor='Widgetco')
    community = _pattern(temp_db, text='other community text ' * 3, sponsor='Zed', source='community',
                         podcast_id=None)
    ids = {row['id'] for row in select_candidates(temp_db, force=True, batch_size=50)}
    assert {named['id'], unnamed['id'], local['id']} <= ids
    assert community['id'] not in ids


def test_unnamed_sponsor_prompt_asks_for_a_name_only_where_one_can_exist(temp_db):
    sponsor_like = _unnamed(temp_db)
    intro = _unnamed(temp_db, category='intro', text=AD2)
    named = _pattern(temp_db, source=SB, podcast_id='show-b')
    ask = 'No sponsor is on record'
    assert ask in pattern_cleanup._user_prompt(sponsor_like, None)
    assert ask in pattern_cleanup._user_prompt(dict(sponsor_like, category='self_promo'), None)
    assert ask not in pattern_cleanup._user_prompt(intro, None)
    assert ask not in pattern_cleanup._user_prompt(named, None)


def test_review_proposes_naming_a_sponsorless_pattern_from_its_text(temp_db):
    p = _unnamed(temp_db)
    verdict, _ = _review(p, _reply(action='rename', sponsor='Acme'))
    assert verdict['action'] == 'rename' and verdict['sponsor'] == 'Acme'
    absent, _ = _review(p, _reply(action='rename', sponsor='Globex'))
    assert absent is None


def test_naming_applies_keeps_source_and_scope_and_undoes(temp_db):
    p = _unnamed(temp_db)
    sid = _suggest(temp_db, p, 'rename', {'sponsor': 'Acme'})
    apply_suggestion(temp_db, sid)
    named = temp_db.get_ad_pattern_by_id(p['id'])
    assert named['sponsor'] == 'Acme' and named['source'] == SB and named['scope'] == 'podcast'
    undo_suggestion(temp_db, sid)
    restored = temp_db.get_ad_pattern_by_id(p['id'])
    assert restored['sponsor_id'] is None and restored['source'] == SB and restored['scope'] == 'podcast'


def test_split_apply_and_undo_keep_the_source(temp_db):
    p = _pattern(temp_db, text=AD + ' ' + AD2, sponsor='Acme', source=SB)
    sid = _suggest(temp_db, p, 'split', {'pieces': [
        {'text': AD, 'sponsor': 'Acme'}, {'text': AD2, 'sponsor': 'Widgetco'}]})
    result = apply_suggestion(temp_db, sid)
    children = [temp_db.get_ad_pattern_by_id(i) for i in result['applied']['new_pattern_ids']]
    assert [c['source'] for c in children] == [SB, SB]
    undo_suggestion(temp_db, sid)
    assert temp_db.get_ad_pattern_by_id(p['id'])['source'] == SB


def test_trim_apply_and_undo_keep_the_source(temp_db):
    p = _pattern(temp_db, text='okay so we begin. ' + AD, sponsor='Acme', source=SB)
    sid = _suggest(temp_db, p, 'trim', {'text': AD})
    apply_suggestion(temp_db, sid)
    assert temp_db.get_ad_pattern_by_id(p['id'])['source'] == SB
    undo_suggestion(temp_db, sid)
    assert temp_db.get_ad_pattern_by_id(p['id'])['source'] == SB


def test_auto_review_applies_a_naming_that_matches_a_registry_sponsor(on, live_route):
    on.create_known_sponsor(name='Acme')
    p = _queued(on, text=AD, sponsor=None, source=SB, category='sponsor')
    on.update_ad_pattern(p['id'], category='sponsor')
    fake, _ = _fake_llm(_reply(action='rename', sponsor='Acme'))
    _run(on, [p['id']], fake)
    row = on.get_ad_pattern_by_id(p['id'])
    assert row['sponsor'] == 'Acme' and row['source'] == SB and row['cleanup_queued'] is None
    approved = on.get_cleanup_suggestions(status='approved')
    assert approved[0]['kind'] == 'rename' and approved[0]['applied']['auto'] is True
    undo_suggestion(on, approved[0]['id'])
    assert on.get_ad_pattern_by_id(p['id'])['sponsor_id'] is None


def test_auto_review_leaves_a_new_sponsor_name_for_a_person(on, live_route):
    p = _queued(on, text=AD2, sponsor=None, source=SB)
    on.update_ad_pattern(p['id'], category='sponsor')
    fake, _ = _fake_llm(_reply(action='rename', sponsor='Widgetco'))
    _run(on, [p['id']], fake)
    row = on.get_ad_pattern_by_id(p['id'])
    assert row['sponsor_id'] is None and row['cleanup_queued'] is None
    pending = on.get_cleanup_suggestions(status='pending')
    assert [s['kind'] for s in pending] == ['rename']


def test_cleanup_never_queues_a_sponsorblock_pattern_for_adsieve(on, live_route):
    from community_export import check_readiness
    p = _queued(on, text=AD, sponsor=None, source=SB)
    on.update_ad_pattern(p['id'], category='sponsor')
    on.create_known_sponsor(name='Acme')
    _run(on, [p['id']], _fake_llm(_reply(action='rename', sponsor='Acme'))[0])
    assert on.list_outbox() == []
    result = check_readiness([p['id']], on, unused_days=90)
    assert [r['code'] for r in result.rejected] == ['sponsorblock_source'] and not result.ready
