"""A new pattern waits out its review: it does not match, and its automatic trim or split is placed from word times."""
from tests.app_bootstrap import bootstrap
bootstrap('new_pattern_review_safety_test_')

import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import pattern_audio  # noqa: E402
import pattern_cleanup  # noqa: E402
from audio_fingerprinter import AudioFingerprinter, FingerprintStoreResult  # noqa: E402
from pattern_cleanup import NEW_PATTERNS_TRIGGER, auto_review_can_run, undo_suggestion  # noqa: E402
from pattern_service import PatternService  # noqa: E402
from tests.segment_helpers import timed_segment  # noqa: E402
from tests.unit.new_pattern_helpers import queued, run_pass  # noqa: E402,F401
from tests.unit.test_pattern_cleanup_service import (  # noqa: E402,F401
    ORIGINAL_ROUTE, _fake_llm, _reply, no_sponsor_review,
)
from text_pattern_matcher import TextPatternMatcher  # noqa: E402

SLUG, EPISODE = 'example-podcast', 'a1b2c3d4e5f6'
LEAD = ('thanks for listening everyone we have a great show today so stick around for the interview right '
        'after this short break')
READ_A = ('This episode is brought to you by Acme. Acme makes the best widgets around, visit acme dot com '
          'slash show for twenty percent off your first order today.')
READ_B = ('This episode is also sponsored by Widgetco. Widgetco has amazing deals this week, check out '
          'widgetco dot com right now for big savings.')
TEXT = f'{LEAD} {READ_A}'
SPLIT_TEXT = f'{READ_A} {READ_B}'
INTRO = 'this episode is brought to you by acme today'
MATCH_TEXT = INTRO + ' visit acme dot com for the current offer and use code podcast to save on your order'
LEARN_SEGMENTS = [{'start': 100.0, 'end': 130.0, 'text': (
    'This episode is brought to you by Acme. Acme makes the best widgets around, visit acme.com slash show '
    'for twenty percent off your first order today and use code podcast.')}]
MATCH_SEGMENTS = [{'start': 0.0, 'end': 30.0, 'text': MATCH_TEXT}]


def _matchable(db, **kwargs):
    pattern = db.create_ad_pattern(scope='global', text_template=MATCH_TEXT, intro_variants=[INTRO],
                                   duration=30.0, **kwargs)
    return pattern


def _matched(matcher):
    return {m.pattern_id for m in matcher.find_matches(MATCH_SEGMENTS)}


def test_a_queued_pattern_matches_by_text_and_by_audio_only_after_it_leaves_the_queue(temp_db):
    queued = _matchable(temp_db, cleanup_queued=1)
    temp_db.create_audio_fingerprint(queued, b'fp', 10.0)
    matcher = TextPatternMatcher(db=temp_db)
    assert _matched(matcher) == set()
    assert temp_db.get_active_fingerprints_with_scope() == []
    assert queued not in {p['id'] for p in temp_db.get_ad_patterns(for_matching=True)}
    temp_db.dequeue_cleanup_auto([queued])
    assert _matched(matcher) == {queued}
    assert [r['pattern_id'] for r in temp_db.get_active_fingerprints_with_scope()] == [queued]


def test_a_queued_pattern_stays_a_known_sponsor_for_the_learning_gates_but_is_not_promotable(temp_db):
    sponsor = temp_db.create_known_sponsor(name='Acme')
    queued = temp_db.create_ad_pattern(scope='podcast', podcast_id=SLUG, text_template=MATCH_TEXT,
                                       sponsor_id=sponsor, cleanup_queued=int(time.time()))
    assert 'acme' in temp_db.get_active_pattern_sponsors()
    service = PatternService(db=temp_db)
    assert service.check_for_promotion(queued) is None
    assert [p['id'] for p in temp_db.get_ad_patterns(scope='podcast', settled=True)] == []


def test_a_backlog_learns_the_pattern_once_and_counts_it_while_it_waits(temp_db):
    segments = LEARN_SEGMENTS
    temp_db.set_setting('pattern_cleanup_enabled', 'true')
    temp_db.set_setting('pattern_cleanup_auto_apply_new', 'true')
    temp_db.create_podcast(SLUG, 'https://example.com/feed.xml', 'Example')
    matcher = TextPatternMatcher(db=temp_db)
    first = matcher.create_patterns_from_ad(segments, 100.0, 130.0, sponsor='Acme', podcast_id=SLUG,
                                            episode_id='a1', queue_cleanup=True)
    second = matcher.create_patterns_from_ad(segments, 100.0, 130.0, sponsor='Acme', podcast_id=SLUG,
                                             episode_id='a2', queue_cleanup=True)
    third = matcher.create_patterns_from_ad(segments, 100.0, 130.0, sponsor='Acme', podcast_id=SLUG,
                                            episode_id='a3', queue_cleanup=True)
    pid = first[0]['id']
    assert [p['id'] for p in second] == [pid] == [p['id'] for p in third]
    row = temp_db.get_ad_pattern_by_id(pid)
    assert row['cleanup_queued'] is not None and row['confirmation_count'] == 2
    assert pid not in {p['id'] for p in temp_db.get_ad_patterns(for_matching=True)}
    assert len(temp_db.get_ad_patterns(podcast_id=SLUG)) == 1


def test_with_the_feature_off_nothing_is_queued_and_matching_is_unchanged(temp_db):
    segments = LEARN_SEGMENTS
    temp_db.create_podcast(SLUG, 'https://example.com/feed.xml', 'Example')
    pieces = TextPatternMatcher(db=temp_db).create_patterns_from_ad(
        segments, 100.0, 130.0, sponsor='Acme', podcast_id=SLUG, episode_id='a1',
        queue_cleanup=auto_review_can_run(temp_db))
    row = temp_db.get_ad_pattern_by_id(pieces[0]['id'])
    assert row['cleanup_queued'] is None and row['cleanup_hard_times'] is None
    assert row['id'] in {p['id'] for p in temp_db.get_ad_patterns(for_matching=True)}


def _queued_pattern(db, text=TEXT, **fields):
    fields.setdefault('avg_duration', 40.0)
    return queued(db, text=text, podcast_id=SLUG, episode_id=EPISODE, **fields)['id']


def _review(db, pid, reply):
    return run_pass(db, [pid], _fake_llm(reply)[0])


def _matchable_ids(db):
    return {p['id'] for p in db.get_ad_patterns(for_matching=True)}


@pytest.fixture
def world(on, tmp_path, stub_fingerprinting, live_route):
    """A feed episode whose word-timed original segments and retained original exist."""
    on.create_podcast(SLUG, 'https://example.com/feed.xml', 'Example')
    on.upsert_episode(slug=SLUG, episode_id=EPISODE, original_url='https://example.com/a.mp3',
                      title='Episode', original_duration=300.0, status='processed')
    audio = tmp_path / 'original.mp3'
    audio.write_bytes(b'ID3')
    on.save_original_segments(SLUG, EPISODE, [timed_segment((LEAD, 0.0, 10.0)), timed_segment((READ_A, 10.0, 40.0))])
    with patch.object(pattern_audio, 'resolve_retained_original', lambda *a, **k: (Path(audio), None)), \
            patch.object(pattern_audio, 'Storage', MagicMock()):
        yield SimpleNamespace(db=on, calls=stub_fingerprinting, audio=audio)


def _set_segments(db, segments):
    """Replace the episode's stored original segments, which save_original_segments writes only once."""
    db.get_connection().execute(
        "UPDATE episode_details SET original_segments_json = ? WHERE episode_id = ("
        "SELECT e.id FROM episodes e JOIN podcasts p ON e.podcast_id = p.id WHERE p.slug = ? AND e.episode_id = ?)",
        (json.dumps(segments), SLUG, EPISODE))
    db.get_connection().commit()


def _with_fingerprint(db, pid, start=0.0, end=40.0):
    db.create_audio_fingerprint(pid, b'old-blob', end - start, SLUG, EPISODE, start, end)


def test_a_kept_verdict_makes_the_pattern_matchable(world):
    pid = _queued_pattern(world.db)
    assert pid not in _matchable_ids(world.db)
    _review(world.db, pid, _reply())
    assert world.db.get_ad_pattern_by_id(pid)['cleanup_queued'] is None and pid in _matchable_ids(world.db)


def test_a_trim_makes_the_trimmed_pattern_matchable(world):
    pid = _queued_pattern(world.db)
    _review(world.db, pid, _reply(action='trim', text=READ_A))
    row = world.db.get_ad_pattern_by_id(pid)
    assert row['text_template'] == READ_A and row['cleanup_queued'] is None and pid in _matchable_ids(world.db)


def test_a_split_disables_the_parent_and_the_children_are_never_queued(world):
    pid = _queued_pattern(world.db, text=SPLIT_TEXT)
    _set_segments(world.db, [timed_segment((READ_A, 0.0, 25.0), (READ_B, 25.0, 50.0))])
    pieces = [{'text': READ_A, 'sponsor': 'Acme'}, {'text': READ_B, 'sponsor': 'Widgetco'}]
    _review(world.db, pid, _reply(action='split', pieces=pieces))
    approved = world.db.get_cleanup_suggestions(status='approved')[0]
    children = approved['applied']['new_pattern_ids']
    assert world.db.get_ad_pattern_by_id(pid)['is_active'] == 0
    assert all(world.db.get_ad_pattern_by_id(c)['cleanup_queued'] is None for c in children)
    assert set(children) <= _matchable_ids(world.db) and pid not in _matchable_ids(world.db)


def test_a_pattern_parked_after_unusable_answers_matches_again(world):
    pid = _queued_pattern(world.db)
    for _ in range(3):
        _review(world.db, pid, _reply(confidence=0.1))
    assert world.db.get_ad_pattern_by_id(pid)['cleanup_reviewed_hash'] == pattern_cleanup.INVALID_MARKER
    assert world.db.get_ad_pattern_by_id(pid)['cleanup_queued'] is None and pid in _matchable_ids(world.db)


def test_switching_the_feature_off_releases_the_queue_on_the_next_tick(world):
    pid = _queued_pattern(world.db)
    world.db.set_setting('pattern_cleanup_auto_apply_new', 'false')
    assert pid not in _matchable_ids(world.db)
    pattern_cleanup.new_pattern_cleanup_tick(world.db)
    assert pid in _matchable_ids(world.db)


def test_a_failed_model_call_keeps_the_pattern_queued_and_out_of_matching(world):
    pid = _queued_pattern(world.db)
    _review(world.db, pid, RuntimeError('provider down'))
    assert world.db.get_ad_pattern_by_id(pid)['cleanup_queued'] is not None and pid not in _matchable_ids(world.db)


def test_the_dequeue_bumps_the_catalog_so_the_next_episode_matches_it(temp_db):
    pid = _matchable(temp_db, cleanup_queued=1)
    matcher = TextPatternMatcher(db=temp_db)
    generation, version = temp_db._pattern_generation, temp_db.get_pattern_catalog_version()
    assert _matched(matcher) == set()
    temp_db.dequeue_cleanup_auto([pid])
    assert temp_db._pattern_generation > generation and temp_db.get_pattern_catalog_version() > version
    assert _matched(matcher) == {pid}


def test_an_automatic_trim_fingerprints_the_words_it_keeps(world):
    pid = _queued_pattern(world.db)
    _with_fingerprint(world.db, pid)
    kept = ' '.join(READ_A.split()[4:])
    _review(world.db, pid, _reply(action='trim', text=kept))
    row = world.db.get_ad_pattern_by_id(pid)
    words = READ_A.split()
    step = 30.0 / len(words)
    expected_start = 10.0 + 4 * step
    fingerprint = world.db.get_audio_fingerprint(pid, with_blob=False)
    assert row['text_template'] == kept and row['cleanup_queued'] is None
    assert fingerprint['enabled'] == 1 and fingerprint['source_start'] == pytest.approx(expected_start)
    assert fingerprint['source_end'] == pytest.approx(40.0)
    assert world.calls[-1][1] == pytest.approx(expected_start)
    assert row['avg_duration'] == pytest.approx(40.0 - expected_start)
    applied = world.db.get_cleanup_suggestions(status='approved')[0]['applied']
    assert applied['auto'] is True and applied['audio_disabled'] is False


def test_an_automatic_split_gives_each_child_its_own_non_overlapping_words(world):
    pid = _queued_pattern(world.db, text=SPLIT_TEXT)
    _set_segments(world.db, [timed_segment((READ_A, 0.0, 25.0), (READ_B, 25.0, 50.0))])
    _with_fingerprint(world.db, pid, 0.0, 50.0)
    pieces = [{'text': READ_A, 'sponsor': 'Acme'}, {'text': READ_B, 'sponsor': 'Widgetco'}]
    _review(world.db, pid, _reply(action='split', pieces=pieces))
    children = world.db.get_cleanup_suggestions(status='approved')[0]['applied']['new_pattern_ids']
    spans = [world.db.get_audio_fingerprint(c, with_blob=False) for c in children]
    assert [round(s['source_start'], 2) for s in spans] == [0.0, 25.0]
    assert spans[0]['source_end'] <= spans[1]['source_start'] + 0.01
    assert [round(world.db.get_ad_pattern_by_id(c)['avg_duration'], 2) for c in children] == [25.0, 25.0]
    assert world.db.get_ad_pattern_by_id(pid)['is_active'] == 0


def test_a_fingerprint_that_cannot_be_rebuilt_is_switched_off_not_left_to_match(world):
    pid = _queued_pattern(world.db)
    _with_fingerprint(world.db, pid)
    failed = FingerprintStoreResult(False, 'fingerprint_failed')
    with patch.object(AudioFingerprinter, 'store_fingerprint', return_value=failed):
        _review(world.db, pid, _reply(action='trim', text=READ_A))
    assert world.db.get_ad_pattern_by_id(pid)['text_template'] == READ_A
    assert world.db.get_audio_fingerprint(pid, with_blob=False)['enabled'] == 0
    assert pid not in {r['pattern_id'] for r in world.db.get_active_fingerprints_with_scope()}
    applied = world.db.get_cleanup_suggestions(status='approved')[0]
    undo_suggestion(world.db, applied['id'])
    assert world.db.get_audio_fingerprint(pid, with_blob=False)['enabled'] == 1


def test_a_trim_with_no_retained_original_switches_the_old_fingerprint_off(world):
    pid = _queued_pattern(world.db)
    _with_fingerprint(world.db, pid)
    with patch.object(pattern_audio, 'resolve_retained_original', lambda *a, **k: (None, 'original_not_retained')):
        _review(world.db, pid, _reply(action='trim', text=READ_A))
    assert world.db.get_ad_pattern_by_id(pid)['text_template'] == READ_A
    assert world.db.get_audio_fingerprint(pid, with_blob=False)['enabled'] == 0


def test_an_apply_deferred_by_an_episode_leaves_the_old_fingerprint_unmatchable(world):
    pid = _queued_pattern(world.db)
    _with_fingerprint(world.db, pid)
    busy = iter([0, 1])
    with patch.object(pattern_cleanup, '_busy_slots', side_effect=lambda: next(busy)):
        _review(world.db, pid, _reply(action='trim', text=READ_A))
    assert world.db.get_ad_pattern_by_id(pid)['text_template'] == TEXT
    assert world.db.get_audio_fingerprint(pid, with_blob=False)['enabled'] == 1
    assert pid not in {r['pattern_id'] for r in world.db.get_active_fingerprints_with_scope()}


def _pending_kinds(db):
    return [s['kind'] for s in db.get_cleanup_suggestions(status='pending')]


def _store_trim(db, pid, text):
    """A trim a new-patterns run stored, bypassing the model."""
    run_id = db.create_cleanup_run(forced=False, trigger=NEW_PATTERNS_TRIGGER)
    before = pattern_cleanup._before_snapshot(db.get_ad_pattern_by_id(pid))
    db.upsert_cleanup_suggestion(run_id, pid, 'trim', 0.9, ['r'], {'text': text}, before)
    row = db.get_ad_pattern_by_id(pid)
    db.stamp_pattern_cleanup_reviewed(pid, pattern_cleanup.row_review_hash(row))


def _settle(db, pid):
    return pattern_cleanup._settle_new_pattern(db, db.get_ad_pattern_by_id(pid), pattern_cleanup._sponsor_gate(db))


def test_an_edge_that_splits_a_word_is_left_for_a_person(world):
    pid = _queued_pattern(world.db)
    _with_fingerprint(world.db, pid)
    _store_trim(world.db, pid, READ_A[2:])
    assert _settle(world.db, pid) == 0
    assert world.db.get_ad_pattern_by_id(pid)['text_template'] == TEXT
    assert _pending_kinds(world.db) == ['trim']
    assert world.db.get_ad_pattern_by_id(pid)['cleanup_queued'] is None


def test_without_the_source_episodes_word_timed_segments_nothing_is_guessed(world):
    pid = _queued_pattern(world.db)
    _with_fingerprint(world.db, pid)
    _set_segments(world.db, [{'start': 0.0, 'end': 40.0, 'text': TEXT}])
    _store_trim(world.db, pid, READ_A)
    assert _settle(world.db, pid) == 0
    assert world.db.get_ad_pattern_by_id(pid)['text_template'] == TEXT and _pending_kinds(world.db) == ['trim']


def test_a_piece_may_not_cross_a_divider_recorded_when_the_pattern_was_learned(world):
    pid = _queued_pattern(world.db, hard_times=json.dumps([25.0]))
    _with_fingerprint(world.db, pid)
    _store_trim(world.db, pid, READ_A)
    assert _settle(world.db, pid) == 0 and _pending_kinds(world.db) == ['trim']
    assert world.db.get_ad_pattern_by_id(pid)['text_template'] == TEXT


def test_a_trim_wholly_after_a_recorded_divider_is_applied(world):
    pid = _queued_pattern(world.db, hard_times=json.dumps([12.0]))
    _with_fingerprint(world.db, pid)
    kept = ' '.join(READ_A.split()[8:])
    _store_trim(world.db, pid, kept)
    assert _settle(world.db, pid) == 1
    assert world.db.get_ad_pattern_by_id(pid)['text_template'] == kept


def test_a_recorded_divider_cannot_be_checked_without_the_source_so_the_trim_waits(world):
    pid = _queued_pattern(world.db, hard_times=json.dumps([25.0]))
    _store_trim(world.db, pid, READ_A)
    assert _settle(world.db, pid) == 0 and _pending_kinds(world.db) == ['trim']


def _split_world(world, pieces):
    pid = _queued_pattern(world.db, text=SPLIT_TEXT)
    _set_segments(world.db, [timed_segment((READ_A, 0.0, 25.0), (READ_B, 25.0, 50.0))])
    _with_fingerprint(world.db, pid, 0.0, 50.0)
    return pid, _reply(action='split', pieces=pieces)


def test_a_split_that_changes_a_pieces_category_stays_pending(world):
    pid, reply = _split_world(world, [{'text': READ_A, 'sponsor': 'Acme', 'category': 'cross_promo'},
                                      {'text': READ_B, 'sponsor': 'Widgetco'}])
    _review(world.db, pid, reply)
    assert 'split' in _pending_kinds(world.db)
    assert world.db.get_ad_pattern_by_id(pid)['is_active'] == 1


def test_a_split_child_keeps_the_recorded_category(world):
    pid, reply = _split_world(world, [{'text': READ_A, 'sponsor': 'Acme'},
                                      {'text': READ_B, 'sponsor': 'Widgetco'}])
    world.db.update_ad_pattern(pid, category='cross_promo')
    _review(world.db, pid, reply)
    children = world.db.get_cleanup_suggestions(status='approved')[0]['applied']['new_pattern_ids']
    assert [world.db.get_ad_pattern_by_id(c)['category'] for c in children] == ['cross_promo', 'cross_promo']


def test_a_split_piece_whose_new_sponsor_fails_the_learning_gates_stays_pending(world):
    # 'Wdg' is an unknown single word under six characters: gate B declines it for learning too.
    pid, reply = _split_world(world, [{'text': READ_A, 'sponsor': 'Acme'},
                                      {'text': READ_B.replace('Widgetco', 'Wdg'), 'sponsor': 'Wdg'}])
    _set_segments(world.db, [timed_segment((READ_A, 0.0, 25.0),
                                                                  (READ_B.replace('Widgetco', 'Wdg'), 25.0, 50.0))])
    world.db.update_ad_pattern(pid, text_template=f"{READ_A} {READ_B.replace('Widgetco', 'Wdg')}")
    _review(world.db, pid, reply)
    assert world.db.get_ad_pattern_by_id(pid)['is_active'] == 1
    assert world.db.get_cleanup_suggestions(status='approved') == []


def test_a_split_piece_naming_a_known_sponsor_passes_the_gates(world):
    world.db.create_known_sponsor(name='Widgetco')
    pid, reply = _split_world(world, [{'text': READ_A, 'sponsor': 'Acme'},
                                      {'text': READ_B, 'sponsor': 'Widgetco'}])
    _review(world.db, pid, reply)
    assert world.db.get_ad_pattern_by_id(pid)['is_active'] == 0


def _merged_marker():
    return {'start': 10.0, 'end': 40.0, 'sponsor': 'Acme', 'category': 'sponsor',
            'merged_member_spans': [{'start': 10.0, 'end': 25.0, 'sponsor': 'Acme'},
                                    {'start': 25.0, 'end': 40.0, 'sponsor': 'Acme'}]}


def test_learning_stores_the_member_boundary_of_a_one_sponsor_span_only_for_a_queued_pattern(on):
    on.create_podcast(SLUG, 'https://example.com/feed.xml', 'Example')
    first = ('This episode is brought to you by Acme. Acme makes the best widgets around, visit acme dot com '
             'slash show for twenty percent off your first order today.')
    second = 'Acme widgets ship fast and last for years so try Acme today and save on your first order.'
    segments = [timed_segment((first, 10.0, 25.0)), timed_segment((second, 25.0, 40.0))]
    pieces = TextPatternMatcher(db=on).create_patterns_from_ad(
        segments, 10.0, 40.0, sponsor='Acme', podcast_id=SLUG, episode_id=EPISODE, ad=_merged_marker(),
        queue_cleanup=True)
    assert len(pieces) == 1
    row = on.get_ad_pattern_by_id(pieces[0]['id'])
    assert json.loads(row['cleanup_hard_times']) == [25.0] and row['cleanup_queued'] is not None
    on.set_setting('pattern_cleanup_auto_apply_new', 'false')
    other = TextPatternMatcher(db=on).create_patterns_from_ad(
        segments, 10.0, 40.0, sponsor='Acme', podcast_id='other-feed', episode_id=EPISODE, ad=_merged_marker(),
        queue_cleanup=auto_review_can_run(on))
    assert on.get_ad_pattern_by_id(other[0]['id'])['cleanup_hard_times'] is None


def test_a_span_with_two_sponsors_is_split_at_its_boundary_so_no_pattern_holds_it(on):
    on.create_podcast(SLUG, 'https://example.com/feed.xml', 'Example')
    segments = [timed_segment((READ_A, 10.0, 25.0)), timed_segment((READ_B, 25.0, 40.0))]
    marker = {'start': 10.0, 'end': 40.0, 'sponsor': 'Acme', 'category': 'sponsor',
              'merged_member_spans': [{'start': 10.0, 'end': 25.0, 'sponsor': 'Acme'},
                                      {'start': 25.0, 'end': 40.0, 'sponsor': 'Widgetco'}]}
    pieces = TextPatternMatcher(db=on).create_patterns_from_ad(
        segments, 10.0, 40.0, sponsor='Acme', podcast_id=SLUG, episode_id=EPISODE, ad=marker, queue_cleanup=True)
    for piece in pieces:
        stored = on.get_ad_pattern_by_id(piece['id'])
        assert not (stored['cleanup_hard_times'] and json.loads(stored['cleanup_hard_times']))


def test_the_pattern_view_and_the_readiness_check_carry_the_queue_state(on):
    pid = _queued_pattern(on)
    row = on.get_ad_pattern_by_id(pid)
    assert row['cleanup_queued'] is not None
    from community_export import check_readiness
    result = check_readiness([pid], on, overrides={}, unused_days=90, tier_choices={}, band=False)
    assert [(o['id'], o['reason']) for o in result.omitted] == [(pid, 'queued')]
    on.dequeue_cleanup_auto([pid])
    assert not [o for o in check_readiness([pid], on, overrides={}, unused_days=90, tier_choices={},
                                           band=False).omitted if o['reason'] == 'queued']


def test_a_crash_between_the_commit_and_the_audio_step_leaves_no_stale_fingerprint_matching(world):
    pid = _queued_pattern(world.db)
    _with_fingerprint(world.db, pid)
    with patch.object(pattern_cleanup, 'rebuild_pattern_audio', side_effect=RuntimeError('crash')):
        _review(world.db, pid, _reply(action='trim', text=READ_A))
    row = world.db.get_ad_pattern_by_id(pid)
    assert row['text_template'] == READ_A and row['cleanup_queued'] is None
    assert world.db.get_audio_fingerprint(pid, with_blob=False)['enabled'] == 0
    assert pid not in {r['pattern_id'] for r in world.db.get_active_fingerprints_with_scope()}
    approved = world.db.get_cleanup_suggestions(status='approved')[0]
    undo_suggestion(world.db, approved['id'])
    assert world.db.get_audio_fingerprint(pid, with_blob=False)['enabled'] == 1


def test_a_trim_switches_the_fingerprint_off_in_its_own_transaction(world):
    pid = _queued_pattern(world.db)
    _with_fingerprint(world.db, pid)
    seen = {}

    def crash(*args, **kwargs):
        seen['enabled'] = world.db.get_audio_fingerprint(pid, with_blob=False)['enabled']
        raise RuntimeError('crash')
    with patch.object(pattern_cleanup, 'rebuild_pattern_audio', side_effect=crash):
        _review(world.db, pid, _reply(action='trim', text=READ_A))
    applied = world.db.get_cleanup_suggestions(status='approved')[0]['applied']
    assert seen['enabled'] == 0
    assert applied['audio_disabled'] is True and applied['audio_disabled_digest']


@pytest.mark.parametrize('stored', [None, 'not json', '["x"]', '[true]', '{"a": 1}'])
def test_unknown_or_unreadable_dividers_make_the_automatic_apply_wait(world, stored):
    pid = _queued_pattern(world.db, hard_times=stored)
    _with_fingerprint(world.db, pid)
    _store_trim(world.db, pid, READ_A)
    assert _settle(world.db, pid) == 0 and _pending_kinds(world.db) == ['trim']
    assert world.db.get_ad_pattern_by_id(pid)['text_template'] == TEXT


def test_an_empty_divider_list_lets_the_apply_go_ahead(world):
    pid = _queued_pattern(world.db, hard_times='[]')
    _with_fingerprint(world.db, pid)
    _store_trim(world.db, pid, READ_A)
    assert _settle(world.db, pid) == 1


def test_every_hard_divider_inside_the_span_is_recorded_even_when_two_sit_close_together():
    from split_planning import hard_divider_times
    members = [{'start': 10.0, 'end': 25.0}, {'start': 25.0, 'end': 40.0}]
    assert hard_divider_times(members, [28.0, 5.0, 40.0], 10.0, 40.0) == [25.0, 28.0]
    assert hard_divider_times([{'start': 10.0, 'end': 40.0}, {'start': 20.0, 'end': 30.0}], [], 10.0, 40.0) == []


def test_a_piece_crossing_only_the_second_of_two_close_dividers_waits(world):
    words = READ_A.split()
    step = 30.0 / len(words)

    def trim_from(time_s, **fields):
        pid = _queued_pattern(world.db, hard_times=json.dumps([25.0, 28.0]), **fields)
        _with_fingerprint(world.db, pid)
        _store_trim(world.db, pid, ' '.join(words[-int((40.0 - time_s) / step):]))
        return pid
    crossing = trim_from(25.5)
    assert _settle(world.db, crossing) == 0
    assert world.db.get_ad_pattern_by_id(crossing)['text_template'] == TEXT
    after_both = trim_from(28.5)
    assert _settle(world.db, after_both) == 1


def test_the_gate_reads_its_evidence_text_only_for_an_unknown_short_word():
    from sponsor_service import learning_sponsor_blocked
    read = MagicMock(return_value='visit zq.com today')
    assert learning_sponsor_blocked('Widgetco', [], set(), set(), evidence_text=read) is False
    read.assert_not_called()
    assert learning_sponsor_blocked('Zq', [], set(), set(), evidence_text=read) is False
    read.assert_called_once()


def test_dequeuing_something_not_queued_bumps_nothing(temp_db):
    pid = _matchable(temp_db)
    generation, version = temp_db._pattern_generation, temp_db.get_pattern_catalog_version()
    temp_db.dequeue_cleanup_auto([pid])
    assert temp_db._pattern_generation == generation and temp_db.get_pattern_catalog_version() == version


def test_the_audio_detail_says_a_queued_pattern_is_waiting_for_its_review(temp_db):
    from api.patterns_audio import build_audio_detail
    queued = _matchable(temp_db, cleanup_queued=int(time.time()))
    settled = _matchable(temp_db)
    storage = MagicMock()
    assert build_audio_detail(temp_db, storage, queued)['waitingForReview'] is True
    assert build_audio_detail(temp_db, storage, queued)['addSource'] is None
    assert build_audio_detail(temp_db, storage, settled)['waitingForReview'] is False


def test_a_child_duration_is_set_only_when_it_has_none(temp_db):
    first = temp_db.create_ad_pattern(scope='global', text_template=MATCH_TEXT)
    second = _matchable(temp_db)
    temp_db.update_ad_pattern(second, avg_duration=12.0)
    for pid in (first, second):
        temp_db.create_audio_fingerprint(pid, b'fp', 30.0, SLUG, EPISODE, 10.0, 40.0)
    stored = FingerprintStoreResult(True, None)
    pattern_cleanup._fit_child_durations(temp_db, [(first, stored), (second, stored)])
    assert temp_db.get_ad_pattern_by_id(first)['avg_duration'] == pytest.approx(30.0)
    assert temp_db.get_ad_pattern_by_id(second)['avg_duration'] == pytest.approx(12.0)
    with patch.object(temp_db, 'get_audio_fingerprint', side_effect=RuntimeError('boom')):
        pattern_cleanup._fit_child_durations(temp_db, [(first, stored)])


def test_the_audio_detail_of_a_pattern_deleted_after_the_route_check_does_not_raise(temp_db):
    from api.patterns_audio import build_audio_detail
    from config import is_queued
    assert is_queued(None) is False
    detail = build_audio_detail(temp_db, MagicMock(), 999999)
    assert detail['waitingForReview'] is False and detail['addSource'] is None
