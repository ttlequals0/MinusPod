"""Pattern Cleanup reviews sponsor names: selection, validation, approve, reject and undo."""
import json
import logging
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import pattern_cleanup
import sponsor_cleanup
from api.pattern_cleanup import _sponsor_suggestion_view
from cleanup_shared import MAX_REASONS, SuggestionNotFoundError, SuggestionStaleError, SuggestionStateError
from community_export import check_readiness
from community_text_rules import MAX_ALIASES
from llm_route import LiveRoute, Route
from pattern_cleanup import run_cleanup
from sponsor_service import SponsorService
from sponsor_normalize import find_known_sponsor, get_or_create_known_sponsor
from text_pattern_matcher import TextPatternMatcher
from utils.community_tags import sponsor_seed

TEXT = ('This episode is brought to you by {name}. Visit {name} dot com slash show '
        'for twenty percent off your first order today.')
AD_COPY = ('this episode is brought to you by akme core the best widgets for deep sleep '
           'visit akme core dot com slash podcast for twenty percent off your first order')
SEGMENTS = [{'start': 0.0, 'end': 60.0, 'text': AD_COPY + ' ' + AD_COPY}]

LIVE = LiveRoute(route=None, provider='anthropic', credential_slot='primary',
                 model='test-model', timeout=30.0, max_retries=0)
ORIGINAL_ROUTE = Route(phase='pattern_cleanup', provider_key='anthropic',
                       model_id='test-model', base_url=None, slot='primary',
                       credential_slot='primary', account_id=None)


def add_sponsor(db, name, aliases=(), tags=(), origin=None, patterns=1, text=None, **pattern_fields):
    sid = db.create_known_sponsor(name=name, aliases=list(aliases), origin=origin)
    if tags:
        conn = db.get_connection()
        conn.execute('UPDATE known_sponsors SET tags = ? WHERE id = ?', (json.dumps(list(tags)), sid))
        conn.commit()
    ids = [db.create_ad_pattern(
        scope='global', text_template=(text or TEXT.format(name=name)) + f' take {i}', sponsor_id=sid,
        created_by='auto', source='local', source_language='en', **pattern_fields) for i in range(patterns)]
    return sid, ids


def sponsor(db, sid):
    return sponsor_cleanup.get_sponsor(db, sid)


def propose(db, sid, **raw):
    row = sponsor(db, sid)
    verdict = sponsor_cleanup.validate_review(db, row, {'confidence': 0.9, 'reasons': ['r'], **raw})
    assert verdict and verdict['kind'], verdict
    return sponsor_cleanup.store_proposal(db, None, row, verdict)


def dump(db):
    """Every row of known_sponsors and of each table with a foreign key to it."""
    conn = db.get_connection()
    tables = {'known_sponsors'}
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall():
        if any(fk['table'] == 'known_sponsors' for fk in conn.execute(f'PRAGMA foreign_key_list({name})')):
            tables.add(name)
    assert tables == {'known_sponsors', 'ad_patterns', 'pattern_corrections', 'sponsor_cleanup_suggestions'}
    # The suggestion table is the audit trail; its status changes by design.
    tables.discard('sponsor_cleanup_suggestions')
    return {t: [dict(r) for r in conn.execute(f'SELECT * FROM {t} ORDER BY id')] for t in sorted(tables)}  # noqa: S608


def correction(db, pattern_id, sponsor_id):
    conn = db.get_connection()
    cur = conn.execute(
        "INSERT INTO pattern_corrections (pattern_id, episode_id, correction_type, sponsor_id) "
        "VALUES (?, 'ep1', 'confirm', ?)", (pattern_id, sponsor_id))
    conn.commit()
    return cur.lastrowid


def refused(result):
    return result is None


# related names with no containment

G6_A = ('This episode is brought to you by Acme Corp, which used to be called Akme Holdings. '
        'Visit acmecorp dot com slash show and mention Akme Holdings for twenty percent off your first order today.')
G6_B = ('This episode is brought to you by Akme Holdings, now called Acme Corp. '
        'Visit akmeholdings dot com slash show and mention Acme Corp for twenty percent off your first order today.')


def _readiness(db, ids):
    ready, rejected, *_ = check_readiness(ids, db, unused_days=90)
    return len(ready), [r for rej in rejected for r in rej['reasons']]


def test_an_approved_merge_stops_the_foreign_sponsor_rejection_and_undo_restores_it(temp_db):
    acme, (pa,) = add_sponsor(temp_db, 'Acme Corp', text=G6_A)
    akme, (pb,) = add_sponsor(temp_db, 'Akme Holdings', text=G6_B)
    ready, reasons = _readiness(temp_db, [pa, pb])
    assert ready == 0 and all('foreign sponsor names appear in text' in r for r in reasons) and len(reasons) == 2

    suggestion = propose(temp_db, akme, action='merge', into='Acme Corp')
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    assert _readiness(temp_db, [pa, pb]) == (2, [])

    sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    assert _readiness(temp_db, [pa, pb])[0] == 0


# --- selection ---

def test_selection_covers_learned_local_sponsors_with_learned_patterns_only(temp_db):
    learned, _ = add_sponsor(temp_db, 'Akme Core')
    add_sponsor(temp_db, 'Synced Co', origin='sync')
    add_sponsor(temp_db, 'Operator Co', patterns=0)
    temp_db.create_ad_pattern(scope='global', text_template='x' * 60, sponsor_id=temp_db.create_known_sponsor('Hand Co'),
                              created_by='user', source='local')
    off, (off_pattern,) = add_sponsor(temp_db, 'Off Co')
    temp_db.update_ad_pattern(off_pattern, is_active=0)
    retired, _ = add_sponsor(temp_db, 'Retired Co')
    temp_db.update_known_sponsor(retired, is_active=0)
    seed = sponsor_seed()[0]['name']
    seed_row = temp_db.get_known_sponsor_by_name(seed) or {'id': temp_db.create_known_sponsor(seed)}
    temp_db.create_ad_pattern(scope='global', text_template='y' * 60, sponsor_id=seed_row['id'],
                              created_by='auto', source='local')
    assert [s['id'] for s in sponsor_cleanup.select_sponsors(temp_db, batch_size=50)] == [learned]


def test_a_reviewed_sponsor_is_skipped_until_name_aliases_or_patterns_change(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    row = sponsor(temp_db, sid)
    temp_db.stamp_sponsor_cleanup_reviewed(sid, sponsor_cleanup.review_hash(row))
    pick = lambda: [s['id'] for s in sponsor_cleanup.select_sponsors(temp_db, batch_size=10)]  # noqa: E731
    assert pick() == []
    temp_db.update_known_sponsor(sid, aliases=['akmecore.com'])
    assert pick() == [sid]
    temp_db.stamp_sponsor_cleanup_reviewed(sid, sponsor_cleanup.review_hash(sponsor(temp_db, sid)))
    assert pick() == []
    temp_db.create_ad_pattern(scope='global', text_template=TEXT.format(name='Akme Core') + ' more', sponsor_id=sid,
                              created_by='auto', source='local')
    assert pick() == [sid]
    temp_db.stamp_sponsor_cleanup_reviewed(sid, sponsor_cleanup.review_hash(sponsor(temp_db, sid)))
    temp_db.update_known_sponsor(sid, name='Akme Core Inc')
    assert pick() == [sid]


def test_never_reviewed_first_then_oldest_and_batch_size_limits(temp_db):
    old, _ = add_sponsor(temp_db, 'Old Co')
    fresh, _ = add_sponsor(temp_db, 'Fresh Co')
    conn = temp_db.get_connection()
    conn.execute("UPDATE known_sponsors SET cleanup_name_reviewed_at = '2020-01-01T00:00:00Z', "
                 "cleanup_name_reviewed_hash = 'stale' WHERE id = ?", (old,))
    conn.commit()
    assert [s['id'] for s in sponsor_cleanup.select_sponsors(temp_db, batch_size=1)] == [fresh]
    assert [s['id'] for s in sponsor_cleanup.select_sponsors(temp_db, batch_size=5)] == [fresh, old]


def test_unusable_sponsor_is_parked_until_forced(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    temp_db.stamp_sponsor_cleanup_reviewed(sid, 'invalid')
    assert sponsor_cleanup.select_sponsors(temp_db, batch_size=5) == []
    temp_db.reset_cleanup_force_state()
    assert [s['id'] for s in sponsor_cleanup.select_sponsors(temp_db, batch_size=5)] == [sid]


def test_force_reset_clears_sponsor_stamps_and_pending_sponsor_suggestions(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    suggestion = propose(temp_db, sid, action='rename', name='Acme Corp')
    temp_db.stamp_sponsor_cleanup_reviewed(sid, sponsor_cleanup.review_hash(sponsor(temp_db, sid)))
    temp_db.reset_cleanup_force_state()
    assert temp_db.get_sponsor_cleanup_suggestion(suggestion) is None
    assert sponsor(temp_db, sid)['cleanup_name_reviewed_hash'] is None


def test_seed_and_sync_sponsors_are_protected():
    assert sponsor_cleanup.is_protected({'name': sponsor_seed()[0]['name'].upper(), 'origin': None})
    assert sponsor_cleanup.is_protected({'name': 'Anything', 'origin': 'sync'})
    assert not sponsor_cleanup.is_protected({'name': 'Akme Core', 'origin': None})


# --- validation of model output ---

def _valid(db, sid, **raw):
    return sponsor_cleanup.validate_review(db, sponsor(db, sid), {'confidence': 0.9, 'reasons': ['r'], **raw})


def test_valid_outputs_become_proposals(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    add_sponsor(temp_db, 'Acme Corp')
    rename = _valid(temp_db, sid, action='rename', name='Acme Core')
    assert (rename['kind'], rename['payload']) == ('sponsor_rename', {'name': 'Acme Core'})
    merge = _valid(temp_db, sid, action='merge', into='acme corp')
    assert merge['kind'] == 'sponsor_merge' and merge['payload']['into'] == 'Acme Corp'
    assert _valid(temp_db, sid, action='not_sponsor')['kind'] == 'sponsor_not_sponsor'
    keep = _valid(temp_db, sid, action='keep')
    assert keep['kind'] is None


@pytest.mark.parametrize('raw', [
    {}, {'action': None}, {'action': 5}, {'action': ['rename']}, {'action': 'delete'},
    {'action': 'DROP TABLE known_sponsors'}, {'action': 'hard_delete'}, {'action': 'merge_all'},
    {'action': 'keep', 'confidence': 'high'}, {'action': 'keep', 'confidence': True},
    {'action': 'keep', 'confidence': float('nan')}, {'action': 'keep', 'confidence': float('inf')},
    {'action': 'keep', 'confidence': 1.5}, {'action': 'keep', 'confidence': -0.1},
    {'action': 'keep', 'confidence': 10 ** 400},
    {'action': 'rename', 'confidence': 0.2, 'name': 'Acme Core'},
    {'action': 'rename'}, {'action': 'rename', 'name': None}, {'action': 'rename', 'name': 5},
    {'action': 'rename', 'name': ['Acme']}, {'action': 'rename', 'name': ''}, {'action': 'rename', 'name': '   '},
    {'action': 'rename', 'name': ' Acme Core'}, {'action': 'rename', 'name': 'x' * 61},
    {'action': 'rename', 'name': 'one two three four five six seven'},
    {'action': 'rename', 'name': '<b>Acme</b>'}, {'action': 'rename', 'name': 'Acme\x00Core'},
    {'action': 'rename', 'name': 'Acme​Core'}, {'action': 'rename', 'name': 'Acme‮Core'},
    {'action': 'rename', 'name': 'Acme; DROP TABLE x'}, {'action': 'rename', 'name': 'Libsyn'},
    {'action': 'rename', 'name': 'Akme Core'}, {'action': 'rename', 'name': 'akme core'},
    {'action': 'rename', 'name': 'Akme  Core'},
    {'action': 'rename', 'name': 'Acme Corp'},
    {'action': 'rename', 'name': 'Retired Co'},
    {'action': 'merge'}, {'action': 'merge', 'into': None}, {'action': 'merge', 'into': 5},
    {'action': 'merge', 'into': ['Acme Corp']}, {'action': 'merge', 'into': ''},
    {'action': 'merge', 'into': 'No Such Sponsor'}, {'action': 'merge', 'into': 'Akme Core'},
    {'action': 'merge', 'into': 'AKME CORE'}, {'action': 'merge', 'into': ' akme core '},
    {'action': 'merge', 'into': 'Retired Co'}, {'action': 'merge', 'into': 'Synced Co Unknown'},
    {'action': 'merge', 'into': 'Acme Corp\x00'},
])
def test_hostile_model_output_is_refused(temp_db, raw):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    add_sponsor(temp_db, 'Acme Corp', aliases=['acmecorp.com'])
    retired, _ = add_sponsor(temp_db, 'Retired Co')
    temp_db.update_known_sponsor(retired, is_active=0)
    raw = {'confidence': 0.9, **raw}
    assert refused(sponsor_cleanup.validate_review(temp_db, sponsor(temp_db, sid), raw))


def test_low_confidence_is_logged_at_info_with_the_reason(temp_db, caplog):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    caplog.set_level(logging.INFO, logger='podcast.pattern_cleanup')
    assert _valid(temp_db, sid, confidence=0.1, action='rename', name='Acme Core') is None
    record, = [r for r in caplog.records if 'review rejected' in r.getMessage()]
    assert record.levelno == logging.INFO
    assert 'below the minimum' in record.getMessage()


def test_refused_answers_are_logged_at_warning_with_the_reason(temp_db, caplog):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    caplog.set_level(logging.INFO, logger='podcast.pattern_cleanup')
    assert _valid(temp_db, sid, action='explode') is None
    assert _valid(temp_db, sid, action='merge', into='Nobody Known') is None
    messages = [(r.levelno, r.getMessage()) for r in caplog.records if 'review rejected' in r.getMessage()]
    assert [level for level, _ in messages] == [logging.WARNING, logging.WARNING]
    assert "unknown action 'explode'" in messages[0][1]
    assert 'the merge check failed' in messages[1][1]


def test_rename_colliding_with_an_active_sponsor_is_refused_not_turned_into_a_merge(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    add_sponsor(temp_db, "Acme Core's")
    assert refused(_valid(temp_db, sid, action='rename', name="Acme Core's"))
    assert refused(_valid(temp_db, sid, action='rename', name='Acme Core'))


def test_protected_sponsors_cannot_be_the_subject_of_any_proposal(temp_db):
    seed = sponsor_seed()[0]['name']
    seed_row = temp_db.get_known_sponsor_by_name(seed) or {'id': temp_db.create_known_sponsor(seed)}
    synced, _ = add_sponsor(temp_db, 'Synced Co', origin='sync')
    add_sponsor(temp_db, 'Acme Corp')
    for sid in (seed_row['id'], synced):
        assert refused(_valid(temp_db, sid, action='rename', name='Brand New Name'))
        assert refused(_valid(temp_db, sid, action='merge', into='Acme Corp'))
        assert refused(_valid(temp_db, sid, action='not_sponsor'))


def test_a_protected_sponsor_may_be_the_target_of_a_merge(temp_db):
    seed = sponsor_seed()[0]['name']
    seed_row = temp_db.get_known_sponsor_by_name(seed) or {'id': temp_db.create_known_sponsor(seed)}
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    assert _valid(temp_db, sid, action='merge', into=seed)['payload']['into_id'] == seed_row['id']
    synced, _ = add_sponsor(temp_db, 'Synced Co', origin='sync')
    assert _valid(temp_db, sid, action='merge', into='Synced Co')['payload']['into_id'] == synced


def test_alias_overflow_refuses_rename_and_merge(temp_db):
    full, _ = add_sponsor(temp_db, 'Akme Core', aliases=[f'akme{i}.com' for i in range(MAX_ALIASES)])
    add_sponsor(temp_db, 'Acme Corp')
    assert refused(_valid(temp_db, full, action='rename', name='Acme Core'))
    other, _ = add_sponsor(temp_db, 'Globex Corp')
    target_full, _ = add_sponsor(temp_db, 'Initech', aliases=[f'in{i}.com' for i in range(MAX_ALIASES)])
    assert refused(_valid(temp_db, other, action='merge', into='Initech'))
    assert target_full


def test_no_chain_or_cycle_of_merges_in_one_run(temp_db):
    a, _ = add_sponsor(temp_db, 'Akme Core')
    b, _ = add_sponsor(temp_db, 'Acme Corp')
    c, _ = add_sponsor(temp_db, 'Globex Corp')
    claimed = set()
    first = sponsor_cleanup.validate_review(
        temp_db, sponsor(temp_db, a), {'confidence': 0.9, 'action': 'merge', 'into': 'Acme Corp'}, claimed)
    assert first['kind'] == 'sponsor_merge' and claimed == {a, b}
    for sid, into in ((b, 'Akme Core'), (c, 'Acme Corp'), (c, 'Akme Core')):
        assert refused(sponsor_cleanup.validate_review(
            temp_db, sponsor(temp_db, sid), {'confidence': 0.9, 'action': 'merge', 'into': into}, claimed))
    assert refused(sponsor_cleanup.validate_review(
        temp_db, sponsor(temp_db, b), {'confidence': 0.9, 'action': 'rename', 'name': 'Acme Corporation'}, claimed))
    assert sponsor_cleanup.validate_review(
        temp_db, sponsor(temp_db, c), {'confidence': 0.9, 'action': 'rename', 'name': 'Globex Inc'}, claimed)['kind']


def test_reasons_are_trimmed_and_non_lists_ignored(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    verdict = _valid(temp_db, sid, action='not_sponsor', reasons=[f'reason {i} ' + 'x' * 400 for i in range(20)])
    assert len(verdict['reasons']) == MAX_REASONS and all(len(r) <= 200 for r in verdict['reasons'])
    assert _valid(temp_db, sid, action='not_sponsor', reasons='because')['reasons'] == []


# --- rename ---

def test_rename_approve_and_undo(temp_db):
    sid, (pid,) = add_sponsor(temp_db, 'Akme Core', aliases=['akmecore.com'], tags=['business'])
    before = dump(temp_db)
    suggestion = propose(temp_db, sid, action='rename', name='Acme Corp')
    assert dump(temp_db) == before

    result = sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    assert result['status'] == 'approved'
    row = temp_db.get_known_sponsor_by_id(sid)
    assert row['name'] == 'Acme Corp' and json.loads(row['aliases']) == ['Akme Core', 'akmecore.com']
    assert temp_db.get_ad_pattern_by_id(pid)['sponsor'] == 'Acme Corp'
    assert _readiness(temp_db, [pid]) == (1, [])

    undone = sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    assert undone['status'] == 'undone'
    assert dump(temp_db) == before


def test_rename_keeps_other_aliases_and_does_not_duplicate_the_new_name(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core', aliases=['Acme Corp', 'akmecore.com'])
    suggestion = propose(temp_db, sid, action='rename', name='Acme Corp')
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    assert json.loads(temp_db.get_known_sponsor_by_id(sid)['aliases']) == ['Akme Core', 'akmecore.com']


def test_rename_approval_is_refused_when_the_name_was_taken_meanwhile(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    suggestion = propose(temp_db, sid, action='rename', name='Acme Corp')
    temp_db.create_known_sponsor('acme corp')
    before = dump(temp_db)
    with pytest.raises(SuggestionStaleError):
        sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    assert dump(temp_db) == before
    assert temp_db.get_sponsor_cleanup_suggestion(suggestion) is None


def test_rename_undo_is_refused_after_a_later_edit(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    suggestion = propose(temp_db, sid, action='rename', name='Acme Corp')
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    temp_db.update_known_sponsor(sid, name='Acme Corporation')
    with pytest.raises(SuggestionStateError):
        sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    assert temp_db.get_known_sponsor_by_id(sid)['name'] == 'Acme Corporation'


def test_rename_undo_is_refused_when_another_sponsor_took_the_old_name(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    suggestion = propose(temp_db, sid, action='rename', name='Acme Core')
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    temp_db.create_known_sponsor(name='Akme Core')
    before = dump(temp_db)
    with pytest.raises(SuggestionStateError, match='another sponsor now uses the name'):
        sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    assert dump(temp_db) == before


def test_rename_undo_is_refused_for_a_case_variant_and_for_another_sponsors_alias(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    suggestion = propose(temp_db, sid, action='rename', name='Acme Core')
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    other = temp_db.create_known_sponsor(name='AKME CORE')
    with pytest.raises(SuggestionStateError):
        sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    temp_db.hard_delete_known_sponsor(other)
    temp_db.create_known_sponsor(name='Globex Corp', aliases=['akme core'])
    with pytest.raises(SuggestionStateError):
        sponsor_cleanup.undo_suggestion(temp_db, suggestion)


def test_merge_undo_says_what_to_do_when_the_loser_was_turned_back_on(temp_db):
    winner, loser, *_ = _merge_fixture(temp_db)
    suggestion = propose(temp_db, loser, action='merge', into='Acme Corp')
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    temp_db.update_known_sponsor(loser, is_active=1)
    with pytest.raises(SuggestionStateError, match='retire it again'):
        sponsor_cleanup.undo_suggestion(temp_db, suggestion)


# --- merge ---

def _merge_fixture(db):
    winner, (wp,) = add_sponsor(db, 'Acme Corp', aliases=['acme.com'], tags=['tech'], text=G6_A)
    loser, (lp1, lp2) = add_sponsor(db, 'Akme Holdings', aliases=['akmeholdings.com'], tags=['finance', 'tech'],
                                    patterns=2)
    db.update_ad_pattern(lp2, is_active=0)
    c1, c2 = correction(db, lp1, loser), correction(db, lp2, loser)
    return winner, loser, (wp,), (lp1, lp2), (c1, c2)


def test_merge_approve_and_undo_restore_every_table_exactly(temp_db):
    winner, loser, (wp,), (lp1, lp2), (c1, c2) = _merge_fixture(temp_db)
    before = dump(temp_db)
    suggestion = propose(temp_db, loser, action='merge', into='Acme Corp')
    assert dump(temp_db) == before

    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    conn = temp_db.get_connection()
    assert {r['sponsor_id'] for r in conn.execute('SELECT sponsor_id FROM ad_patterns WHERE id IN (?, ?, ?)',
                                                  (wp, lp1, lp2))} == {winner}
    assert {r['sponsor_id'] for r in conn.execute('SELECT sponsor_id FROM pattern_corrections')} == {winner}
    won = temp_db.get_known_sponsor_by_id(winner)
    assert json.loads(won['aliases']) == ['acme.com', 'Akme Holdings', 'akmeholdings.com']
    assert json.loads(won['tags']) == ['tech']
    lost = temp_db.get_known_sponsor_by_id(loser)
    assert lost['is_active'] == 0 and lost['name'] == 'Akme Holdings'
    assert json.loads(lost['aliases']) == ['akmeholdings.com']
    assert json.loads(lost['tags']) == ['finance', 'tech']

    sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    assert dump(temp_db) == before


def test_a_merged_name_learns_onto_the_winner_and_resolves_to_the_loser_again_after_undo(temp_db):
    winner, loser, *_ = _merge_fixture(temp_db)
    suggestion = propose(temp_db, loser, action='merge', into='Acme Corp')
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    assert find_known_sponsor(temp_db, 'Akme Holdings') == winner
    assert get_or_create_known_sponsor(temp_db, 'akme holdings') == winner
    assert find_known_sponsor(temp_db, 'AKMEHOLDINGS.COM') == winner
    pattern_id = temp_db.create_ad_pattern(scope='global', text_template=TEXT.format(name='Akme Holdings') + ' new',
                                           sponsor_id=get_or_create_known_sponsor(temp_db, 'Akme Holdings'),
                                           created_by='auto', source='local', source_language='en')
    assert temp_db.get_ad_pattern_by_id(pattern_id)['sponsor_id'] == winner
    sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    assert find_known_sponsor(temp_db, 'Akme Holdings') == loser


def test_a_name_retired_as_not_a_sponsor_is_reused_not_recreated(temp_db):
    sid, _ = add_sponsor(temp_db, 'Security Hour')
    sponsor_cleanup.apply_suggestion(temp_db, propose(temp_db, sid, action='not_sponsor'))
    count = len(temp_db.get_known_sponsors(active_only=False))
    assert get_or_create_known_sponsor(temp_db, 'security hour') == sid
    assert len(temp_db.get_known_sponsors(active_only=False)) == count
    assert temp_db.get_known_sponsor_by_id(sid)['is_active'] == 0


def test_a_renamed_sponsors_old_name_resolves_to_it(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    sponsor_cleanup.apply_suggestion(temp_db, propose(temp_db, sid, action='rename', name='Acme Core'))
    assert find_known_sponsor(temp_db, 'Akme Core') == sid


def test_merge_leaves_unrelated_rows_and_other_sponsors_patterns_alone(temp_db):
    winner, loser, *_ = _merge_fixture(temp_db)
    other, (op,) = add_sponsor(temp_db, 'Globex Corp')
    correction(temp_db, op, other)
    before = dump(temp_db)
    suggestion = propose(temp_db, loser, action='merge', into='Acme Corp')
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    after = dump(temp_db)
    assert next(r for r in after['ad_patterns'] if r['id'] == op) == next(r for r in before['ad_patterns'] if r['id'] == op)
    assert next(r for r in after['known_sponsors'] if r['id'] == other) == next(
        r for r in before['known_sponsors'] if r['id'] == other)


def test_merge_undo_is_refused_when_a_moved_pattern_was_repointed(temp_db):
    winner, loser, _, (lp1, _), _ = _merge_fixture(temp_db)
    suggestion = propose(temp_db, loser, action='merge', into='Acme Corp')
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    third, _ = add_sponsor(temp_db, 'Globex Corp')
    temp_db.update_ad_pattern(lp1, sponsor_id=third)
    with pytest.raises(SuggestionStateError):
        sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    assert temp_db.get_known_sponsor_by_id(loser)['is_active'] == 0


def test_merge_undo_keeps_a_later_alias_edit_on_the_winner(temp_db):
    winner, loser, *_ = _merge_fixture(temp_db)
    suggestion = propose(temp_db, loser, action='merge', into='Acme Corp')
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    aliases = json.loads(temp_db.get_known_sponsor_by_id(winner)['aliases']) + ['acmecorp.net']
    temp_db.update_known_sponsor(winner, aliases=aliases)
    sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    assert json.loads(temp_db.get_known_sponsor_by_id(winner)['aliases']) == ['acme.com', 'acmecorp.net']


def test_merge_approval_is_stale_when_the_target_was_retired_or_changed(temp_db):
    winner, loser, *_ = _merge_fixture(temp_db)
    suggestion = propose(temp_db, loser, action='merge', into='Acme Corp')
    temp_db.update_known_sponsor(winner, is_active=0)
    before = dump(temp_db)
    with pytest.raises(SuggestionStaleError):
        sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    assert dump(temp_db) == before

    temp_db.update_known_sponsor(winner, is_active=1)
    again = propose(temp_db, loser, action='merge', into='Acme Corp')
    temp_db.update_known_sponsor(winner, name='Acme Corporation')
    with pytest.raises(SuggestionStaleError):
        sponsor_cleanup.apply_suggestion(temp_db, again)


def test_merge_approval_is_stale_when_the_subject_changed(temp_db):
    winner, loser, *_ = _merge_fixture(temp_db)
    suggestion = propose(temp_db, loser, action='merge', into='Acme Corp')
    temp_db.update_known_sponsor(loser, aliases=['akmeholdings.com', 'akme.example'])
    with pytest.raises(SuggestionStaleError):
        sponsor_cleanup.apply_suggestion(temp_db, suggestion)


def test_approving_one_proposal_clears_the_others_on_the_same_sponsors(temp_db):
    winner, loser, *_ = _merge_fixture(temp_db)
    merge = propose(temp_db, loser, action='merge', into='Acme Corp')
    winner_rename = propose(temp_db, winner, action='rename', name='Acme Corporation')
    sponsor_cleanup.apply_suggestion(temp_db, merge)
    assert temp_db.get_sponsor_cleanup_suggestion(winner_rename) is None


# --- not a sponsor ---

def test_not_a_sponsor_retires_the_row_keeps_its_patterns_and_undo_restores(temp_db):
    sid, (p1, p2) = add_sponsor(temp_db, 'Security Hour', patterns=2)
    before = dump(temp_db)
    suggestion = propose(temp_db, sid, action='not_sponsor')
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    assert temp_db.get_known_sponsor_by_id(sid)['is_active'] == 0
    assert all(temp_db.get_ad_pattern_by_id(p)['is_active'] == 1 and temp_db.get_ad_pattern_by_id(p)['sponsor_id'] == sid
               for p in (p1, p2))
    svc = SponsorService(temp_db)
    assert 'Security Hour' not in [s['name'] for s in svc.get_sponsors()]
    assert 'Security Hour' not in svc.get_claude_sponsor_list()
    sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    assert dump(temp_db) == before


def test_not_a_sponsor_undo_is_refused_when_the_row_was_reactivated(temp_db):
    sid, _ = add_sponsor(temp_db, 'Security Hour')
    suggestion = propose(temp_db, sid, action='not_sponsor')
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    temp_db.update_known_sponsor(sid, is_active=1)
    with pytest.raises(SuggestionStateError):
        sponsor_cleanup.undo_suggestion(temp_db, suggestion)


def test_merge_payload_and_applied_result_carry_no_tag_keys(temp_db):
    winner, loser, *_ = _merge_fixture(temp_db)
    suggestion = propose(temp_db, loser, action='merge', into='Acme Corp')
    stored = temp_db.get_sponsor_cleanup_suggestion(suggestion)
    assert 'gained_tags' not in stored['payload']
    assert all('tags' not in snap for snap in stored['before'].values())
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    assert 'added_tags' not in temp_db.get_sponsor_cleanup_suggestion(suggestion)['applied']


def test_merge_leaves_the_stored_tags_column_of_both_sponsors_untouched(temp_db):
    winner, loser, *_ = _merge_fixture(temp_db)
    stored = lambda sid: temp_db.get_known_sponsor_by_id(sid)['tags']  # noqa: E731
    raw = (stored(winner), stored(loser))
    suggestion = propose(temp_db, loser, action='merge', into='Acme Corp')
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    assert (stored(winner), stored(loser)) == raw
    sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    assert (stored(winner), stored(loser)) == raw


def test_an_old_stored_merge_suggestion_still_applies_undoes_and_lists_without_tag_keys(temp_db):
    winner, loser, *_ = _merge_fixture(temp_db)
    before = dump(temp_db)
    suggestion = propose(temp_db, loser, action='merge', into='Acme Corp')
    conn = temp_db.get_connection()
    row = temp_db.get_sponsor_cleanup_suggestion(suggestion)
    payload = {**row['payload'], 'gained_tags': ['finance']}
    snapshots = {k: {**v, 'tags': json.loads(temp_db.get_known_sponsor_by_id(v['id'])['tags'])}
                 for k, v in row['before'].items()}
    conn.execute('UPDATE sponsor_cleanup_suggestions SET payload = ?, before = ? WHERE id = ?',
                 (json.dumps(payload), json.dumps(snapshots), suggestion))
    conn.commit()

    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    approved = temp_db.get_sponsor_cleanup_suggestion(suggestion)
    old_applied = {**approved['applied'], 'added_tags': ['finance']}
    conn.execute('UPDATE sponsor_cleanup_suggestions SET applied = ? WHERE id = ?', (json.dumps(old_applied), suggestion))
    conn.commit()

    listed = _sponsor_suggestion_view(temp_db.get_sponsor_cleanup_suggestion(suggestion))
    assert 'gainedTags' not in listed['payload'] and 'addedTags' not in listed['applied']
    assert all('tags' not in snap for snap in listed['before'].values())

    sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    assert dump(temp_db) == before


# --- reject and state ---

def test_reject_changes_nothing_and_stamps_the_review(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    before = dump(temp_db)
    suggestion = propose(temp_db, sid, action='rename', name='Acme Corp')
    result = sponsor_cleanup.reject_suggestion(temp_db, suggestion)
    assert result['status'] == 'rejected'
    after = dump(temp_db)
    assert after['ad_patterns'] == before['ad_patterns']
    assert [r['name'] for r in after['known_sponsors']] == [r['name'] for r in before['known_sponsors']]
    assert sponsor_cleanup.select_sponsors(temp_db, batch_size=5) == []


def test_states_are_enforced(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    suggestion = propose(temp_db, sid, action='rename', name='Acme Corp')
    with pytest.raises(SuggestionStateError):
        sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    sponsor_cleanup.apply_suggestion(temp_db, suggestion)
    for fn in (sponsor_cleanup.apply_suggestion, sponsor_cleanup.reject_suggestion):
        with pytest.raises(SuggestionStateError):
            fn(temp_db, suggestion)
    sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    with pytest.raises(SuggestionStateError):
        sponsor_cleanup.undo_suggestion(temp_db, suggestion)
    with pytest.raises(SuggestionNotFoundError):
        sponsor_cleanup.apply_suggestion(temp_db, 987654)


def test_one_pending_proposal_per_sponsor_and_kind(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    first = propose(temp_db, sid, action='rename', name='Acme Corp')
    second = propose(temp_db, sid, action='rename', name='Acme Core')
    assert temp_db.get_sponsor_cleanup_suggestion(first) is None
    assert temp_db.get_sponsor_cleanup_suggestion(second)['payload'] == {'name': 'Acme Core'}


def test_deleting_the_sponsor_removes_its_suggestions(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    suggestion = propose(temp_db, sid, action='not_sponsor')
    temp_db.hard_delete_known_sponsor(sid)
    assert temp_db.get_sponsor_cleanup_suggestion(suggestion) is None


# --- caches and live matchers ---

def _names(svc):
    return {s['name'] for s in svc.get_sponsors()}


def test_a_live_sponsor_service_sees_rename_merge_and_undo(temp_db):
    svc = SponsorService(temp_db)
    winner, loser, *_ = _merge_fixture(temp_db)
    assert {'Acme Corp', 'Akme Holdings'} <= _names(svc)

    rename = propose(temp_db, winner, action='rename', name='Acme Corporation')
    sponsor_cleanup.apply_suggestion(temp_db, rename)
    assert 'Acme Corporation' in _names(svc) and 'Acme Corp' not in _names(svc)
    assert 'Acme Corporation' in svc.compiled_brand_patterns()
    sponsor_cleanup.undo_suggestion(temp_db, rename)
    assert 'Acme Corp' in _names(svc) and 'Acme Corporation' not in _names(svc)

    merge = propose(temp_db, loser, action='merge', into='Acme Corp')
    sponsor_cleanup.apply_suggestion(temp_db, merge)
    assert 'Akme Holdings' not in _names(svc) and 'Akme Holdings' not in svc.compiled_brand_patterns()
    sponsor_cleanup.undo_suggestion(temp_db, merge)
    assert 'Akme Holdings' in _names(svc) and 'Akme Holdings' in svc.compiled_brand_patterns()


def _matched_sponsors(matcher):
    return {m.sponsor for m in matcher.find_matches(SEGMENTS)}


def test_a_live_text_matcher_sees_rename_merge_and_undo_without_restart(temp_db):
    sid, _ = add_sponsor(temp_db, 'Akme Core', text=AD_COPY)
    target, _ = add_sponsor(temp_db, 'Acme Corp', patterns=0)
    matcher = TextPatternMatcher(db=temp_db)
    assert _matched_sponsors(matcher) == {'Akme Core'}
    version = temp_db.get_pattern_catalog_version()

    rename = propose(temp_db, sid, action='rename', name='Acme Core')
    sponsor_cleanup.apply_suggestion(temp_db, rename)
    assert _matched_sponsors(matcher) == {'Acme Core'}
    assert temp_db.get_pattern_catalog_version() > version
    version = temp_db.get_pattern_catalog_version()
    sponsor_cleanup.undo_suggestion(temp_db, rename)
    assert _matched_sponsors(matcher) == {'Akme Core'}
    assert temp_db.get_pattern_catalog_version() > version

    merge = propose(temp_db, sid, action='merge', into='Acme Corp')
    sponsor_cleanup.apply_suggestion(temp_db, merge)
    assert _matched_sponsors(matcher) == {'Acme Corp'}
    sponsor_cleanup.undo_suggestion(temp_db, merge)
    assert _matched_sponsors(matcher) == {'Akme Core'}
    assert target


# --- the review prompt ---

def test_prompt_holds_only_the_name_aliases_nearest_seed_names_and_pattern_text(temp_db):
    seed = next(s['name'] for s in sponsor_seed() if len(s['name']) > 8 and ' ' not in s['name'])
    misheard = seed[:-1] + 'q'
    sid, ids = add_sponsor(temp_db, misheard, aliases=['misheard.example'], patterns=5,
                           podcast_id=None, created_from_episode_id='ep-secret-1')
    temp_db.get_connection().execute("UPDATE ad_patterns SET podcast_id = 'feed-slug-secret' WHERE sponsor_id = ?", (sid,))
    temp_db.get_connection().commit()
    prompt = sponsor_cleanup.build_prompt(temp_db, sponsor(temp_db, sid))
    assert misheard in prompt and 'misheard.example' in prompt and seed in prompt
    assert prompt.count('Pattern text sample') == sponsor_cleanup.MAX_SAMPLES == 3
    assert 'feed-slug-secret' not in prompt and 'ep-secret-1' not in prompt and 'http' not in prompt
    assert len(prompt) < 4000
    assert ids


def test_nearest_seed_names_are_few_and_close(temp_db):
    near = sponsor_cleanup.nearest_seed_names('Squarespaces')
    assert near and len(near) <= sponsor_cleanup.MAX_NEAREST and 'Squarespace' in near
    assert sponsor_cleanup.nearest_seed_names('Zzzzqqxx Unrelated') == []


# --- runs ---

@pytest.fixture
def live_route():
    with patch.object(pattern_cleanup, 'resolve_route', return_value=ORIGINAL_ROUTE), \
            patch.object(pattern_cleanup, '_live_route', return_value=LIVE):
        yield


def _sponsor_prompt(kwargs):
    return kwargs['prompt'].startswith('Sponsor name:')


def _fake(sponsor_replies, pattern_reply=None):
    calls = []

    def fake(**kwargs):
        calls.append(kwargs)
        if _sponsor_prompt(kwargs):
            name = kwargs['prompt'].split('\n', 1)[0][len('Sponsor name: '):]
            reply = sponsor_replies.get(name, {'action': 'keep'})
            if isinstance(reply, Exception):
                return None, reply
            return SimpleNamespace(content=json.dumps({'confidence': 0.9, 'reasons': ['r'], **reply})), None
        return SimpleNamespace(content=json.dumps(
            pattern_reply or {'action': 'keep', 'confidence': 0.9, 'reasons': ['ok']})), None
    return fake, calls


def _sponsor_calls(calls):
    return [c for c in calls if _sponsor_prompt(c)]


def test_a_run_stores_sponsor_proposals_and_does_not_review_them_again(temp_db, live_route):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    fake, calls = _fake({'Akme Core': {'action': 'rename', 'name': 'Acme Core'}})
    with patch.object(pattern_cleanup, 'call_llm', fake):
        summary = run_cleanup(temp_db, trigger='manual')
    assert summary['status'] == 'completed' and summary['errors'] == 0
    assert len(_sponsor_calls(calls)) == 1
    pending = temp_db.get_sponsor_cleanup_suggestions(status='pending')
    assert [(s['sponsor_id'], s['kind'], s['payload']) for s in pending] == [
        (sid, 'sponsor_rename', {'name': 'Acme Core'})]
    assert pending[0]['run_id'] == summary['runId']
    assert summary['suggested'] >= 1
    assert temp_db.get_known_sponsor_by_id(sid)['name'] == 'Akme Core'

    fake2, calls2 = _fake({})
    with patch.object(pattern_cleanup, 'call_llm', fake2):
        run_cleanup(temp_db)
    assert _sponsor_calls(calls2) == []


def test_a_keep_verdict_stamps_the_sponsor_without_a_proposal(temp_db, live_route):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    fake, calls = _fake({})
    with patch.object(pattern_cleanup, 'call_llm', fake):
        run_cleanup(temp_db)
    assert temp_db.get_sponsor_cleanup_suggestions() == []
    assert sponsor(temp_db, sid)['cleanup_name_reviewed_hash'] == sponsor_cleanup.review_hash(sponsor(temp_db, sid))


def test_hostile_run_output_stores_nothing_and_parks_after_three_tries(temp_db, live_route):
    sid, _ = add_sponsor(temp_db, 'Akme Core')
    fake, calls = _fake({'Akme Core': {'action': 'merge', 'into': 'Akme Core'}})
    with patch.object(pattern_cleanup, 'call_llm', fake):
        for _ in range(4):
            run_cleanup(temp_db)
    assert temp_db.get_sponsor_cleanup_suggestions() == []
    assert len(_sponsor_calls(calls)) == 3
    assert sponsor(temp_db, sid)['cleanup_name_reviewed_hash'] == 'invalid'


def test_the_run_batch_size_caps_patterns_and_sponsors_together(temp_db, live_route):
    temp_db.set_setting('pattern_cleanup_batch_size', '5')
    for i in range(4):
        add_sponsor(temp_db, f'Akme Co {i}', patterns=3)
    fake, calls = _fake({})
    with patch.object(pattern_cleanup, 'call_llm', fake):
        summary = run_cleanup(temp_db)
    assert len(calls) == 5 and summary['reviewed'] == 5
    assert len(_sponsor_calls(calls)) == 1


def test_sponsors_do_not_starve_when_patterns_are_plentiful_and_patterns_fill_unused_slots(temp_db, live_route):
    temp_db.set_setting('pattern_cleanup_batch_size', '10')
    add_sponsor(temp_db, 'Akme Core', patterns=1)
    fake, calls = _fake({})
    with patch.object(pattern_cleanup, 'call_llm', fake):
        run_cleanup(temp_db)
    assert len(_sponsor_calls(calls)) == 1 and len(calls) == 2


def test_a_chain_in_one_run_stores_only_the_first_merge(temp_db, live_route):
    add_sponsor(temp_db, 'Akme Core')
    add_sponsor(temp_db, 'Acme Corp')
    fake, _ = _fake({'Akme Core': {'action': 'merge', 'into': 'Acme Corp'},
                     'Acme Corp': {'action': 'merge', 'into': 'Akme Core'}})
    with patch.object(pattern_cleanup, 'call_llm', fake):
        run_cleanup(temp_db)
    merges = temp_db.get_sponsor_cleanup_suggestions(kind='sponsor_merge')
    assert len(merges) == 1


def test_a_failed_sponsor_call_is_counted_and_the_run_continues(temp_db, live_route, caplog):
    add_sponsor(temp_db, 'Akme Core')
    add_sponsor(temp_db, 'Globex Corp')
    fake, calls = _fake({'Akme Core': RuntimeError('boom')})
    with caplog.at_level(logging.WARNING), patch.object(pattern_cleanup, 'call_llm', fake):
        summary = run_cleanup(temp_db)
    assert summary['status'] == 'completed' and summary['errors'] == 1
    assert len(_sponsor_calls(calls)) == 2


def test_the_prompt_sent_in_a_run_has_the_sponsor_and_a_text_sample(temp_db, live_route):
    add_sponsor(temp_db, 'Akme Core', aliases=['akmecore.com'], patterns=2)
    fake, calls = _fake({})
    with patch.object(pattern_cleanup, 'call_llm', fake):
        run_cleanup(temp_db)
    prompt = _sponsor_calls(calls)[0]['prompt']
    assert prompt.startswith('Sponsor name: Akme Core\n') and 'Aliases: akmecore.com' in prompt.splitlines()
    assert _sponsor_calls(calls)[0]['phase_key'] == 'pattern_cleanup'
    assert _sponsor_calls(calls)[0]['slug'] is None and _sponsor_calls(calls)[0]['episode_id'] is None


# --- upgrade ---

def test_upgrade_adds_the_columns_and_table_and_keeps_every_row(temp_db):
    sid, (pid,) = add_sponsor(temp_db, 'Akme Core', aliases=['akmecore.com'], tags=['business'])
    correction(temp_db, pid, sid)
    conn = temp_db.get_connection()
    before = dump(temp_db)
    conn.execute('DROP TABLE sponsor_cleanup_suggestions')
    conn.execute('ALTER TABLE known_sponsors DROP COLUMN cleanup_name_reviewed_at')
    conn.execute('ALTER TABLE known_sponsors DROP COLUMN cleanup_name_reviewed_hash')
    conn.commit()

    temp_db._init_schema_inner()

    columns = {r['name'] for r in conn.execute('PRAGMA table_info(known_sponsors)')}
    assert {'cleanup_name_reviewed_at', 'cleanup_name_reviewed_hash'} <= columns
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'sponsor_cleanup_suggestions'").fetchone()
    after = dump(temp_db)
    assert after['ad_patterns'] == before['ad_patterns'] and after['pattern_corrections'] == before['pattern_corrections']
    assert [{k: v for k, v in r.items() if not k.startswith('cleanup_name')} for r in after['known_sponsors']] == [
        {k: v for k, v in r.items() if not k.startswith('cleanup_name')} for r in before['known_sponsors']]


def test_select_sponsors_returns_nothing_for_a_non_positive_batch(temp_db):
    add_sponsor(temp_db, 'Akme Core')
    assert sponsor_cleanup.select_sponsors(temp_db, batch_size=0) == []
    assert sponsor_cleanup.select_sponsors(temp_db, batch_size=-1) == []


@pytest.mark.parametrize('batch, slots', [(1, 0), (2, 1), (5, 1), (25, 5), (200, 40)])
def test_a_run_never_reviews_more_than_the_batch_size(temp_db, live_route, batch, slots):
    assert pattern_cleanup.sponsor_review_slots(batch) == slots
    temp_db.set_setting('pattern_cleanup_batch_size', str(batch))
    for i in range(4):
        add_sponsor(temp_db, f'Akme Co {i}', patterns=3)
    fake, calls = _fake({})
    with patch.object(pattern_cleanup, 'call_llm', fake):
        summary = run_cleanup(temp_db)
    assert len(calls) == summary['reviewed'] <= batch
    assert len(_sponsor_calls(calls)) == min(slots, 4)
    assert len(calls) - len(_sponsor_calls(calls)) == min(batch - len(_sponsor_calls(calls)), 12)
