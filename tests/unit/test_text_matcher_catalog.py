"""Text matcher guards: labelled-ad coverage on the corpus, short reads in show talk,
false positive pairs, and rereading the pattern catalog only after it changes."""
import sqlite3
import threading

import pytest

from text_pattern_matcher import TextPatternMatcher
from utils.pattern_catalog import _SCOPE, pattern_catalog_scope
from tests.unit.seed_corpus_support import corpus_episodes, load_segments, truth_spans

AD_COPY = ("this episode is brought to you by acme mattress the best mattress for deep sleep "
           "visit acme dot com slash podcast for twenty percent off your first order")
FILLER = ("the hosts talk about the news of the week and answer listener questions about "
          "many different unrelated topics and stories ")

def test_no_two_labelled_ad_breaks_look_like_false_positives_of_each_other():
    matcher = TextPatternMatcher(db=None)
    for episode in corpus_episodes():
        segments = load_segments(episode)
        ads = [' '.join(s['text'] for s in segments if a <= s['start'] < b) for a, b in truth_spans(episode)]
        ads = [a for a in ads if len(a) >= 50]
        for i, text in enumerate(ads):
            for other in ads[i + 1:]:
                assert not matcher.matches_false_positive(text, [other])[0], episode.name


def _segments():
    return [{'start': 0.0, 'end': 60.0, 'text': FILLER + AD_COPY + ' ' + FILLER}]


def test_unchanged_catalog_is_not_reread_until_another_worker_writes(temp_db, monkeypatch):
    sponsor_id = temp_db.create_known_sponsor('Acme', tags=['science'])
    pattern_id = temp_db.create_ad_pattern(
        scope='global', source='community', sponsor_id=sponsor_id,
        text_template=AD_COPY, duration=30.0)
    matcher = TextPatternMatcher(db=temp_db)
    assert matcher.find_matches(_segments())
    reads = []
    original_get = temp_db.get_ad_patterns
    monkeypatch.setattr(temp_db, 'get_ad_patterns',
                        lambda *a, **k: reads.append(1) or original_get(*a, **k))

    assert matcher.find_matches(_segments())
    temp_db.increment_pattern_match(pattern_id)
    assert matcher.find_matches(_segments(), podcast_tags={'science'})
    assert reads == []

    with sqlite3.connect(temp_db.db_path) as other_worker:
        other_worker.execute("UPDATE known_sponsors SET tags = '[\"finance\"]' WHERE id = ?",
                             (sponsor_id,))
    assert matcher.find_matches(_segments(), podcast_tags={'science'}) == []
    assert reads == [1]

    with sqlite3.connect(temp_db.db_path) as other_worker:
        other_worker.execute('DELETE FROM ad_patterns WHERE id = ?', (pattern_id,))
    assert matcher.find_matches(_segments()) == []
    assert reads == [1, 1]


def _disable_from_another_connection(db, pattern_id):
    with sqlite3.connect(db.db_path) as other_worker:
        other_worker.execute('UPDATE ad_patterns SET is_active = 0 WHERE id = ?', (pattern_id,))


def _disable_from_another_matcher(db, pattern_id):
    # Another worker's matcher writes on its own thread, outside this run's catalog scope.
    other = TextPatternMatcher(db=db)
    worker = threading.Thread(target=lambda: other.db.update_ad_pattern(pattern_id, is_active=0))
    worker.start()
    worker.join(5)


@pytest.mark.parametrize('disable', [_disable_from_another_connection, _disable_from_another_matcher])
def test_pattern_disabled_during_a_run_is_not_matched_afterwards(temp_db, disable):
    pattern_id = temp_db.create_ad_pattern(scope='global', text_template=AD_COPY, duration=30.0)
    matcher = TextPatternMatcher(db=temp_db)
    with pattern_catalog_scope():
        assert matcher.find_matches(_segments())
        disable(temp_db, pattern_id)
        assert matcher.find_matches(_segments()) == []
    for _ in range(3):
        with pattern_catalog_scope():
            assert matcher.find_matches(_segments()) == []


def _other_commit(db, sql, args=()):
    with sqlite3.connect(db.db_path) as other_worker:
        other_worker.execute(sql, args)


def _match_count(matcher):
    return len(matcher.find_matches(_segments()))


@pytest.mark.parametrize('start_active, uncommitted', [(1, 0), (0, 1)])
def test_rolled_back_write_seen_by_the_matcher_is_not_kept(temp_db, start_active, uncommitted):
    pattern_id = temp_db.create_ad_pattern(scope='global', text_template=AD_COPY, duration=30.0)
    _other_commit(temp_db, 'UPDATE ad_patterns SET is_active = ? WHERE id = ?', (start_active, pattern_id))
    matcher = TextPatternMatcher(db=temp_db)
    assert _match_count(matcher) == start_active
    conn = temp_db.get_connection()
    conn.execute('UPDATE ad_patterns SET is_active = ? WHERE id = ?', (uncommitted, pattern_id))
    assert _match_count(matcher) == uncommitted
    conn.rollback()
    # An unrelated commit brings the counter back to the value seen during the transaction.
    _other_commit(temp_db, 'UPDATE ad_patterns SET avg_duration = 40 WHERE id = ?', (pattern_id,))
    assert [_match_count(matcher) for _ in range(3)] == [start_active] * 3


def test_rolled_back_write_inside_a_run_is_not_kept(temp_db):
    pattern_id = temp_db.create_ad_pattern(scope='global', text_template=AD_COPY, duration=30.0)
    matcher = TextPatternMatcher(db=temp_db)
    with pattern_catalog_scope():
        assert _match_count(matcher) == 1
        conn = temp_db.get_connection()
        conn.execute('UPDATE ad_patterns SET is_active = 0 WHERE id = ?', (pattern_id,))
        assert _match_count(matcher) == 0
        conn.rollback()
        _other_commit(temp_db, 'UPDATE ad_patterns SET avg_duration = 33 WHERE id = ?', (pattern_id,))
        assert _match_count(matcher) == 1
    with pattern_catalog_scope():
        assert _match_count(matcher) == 1
    assert [_match_count(matcher) for _ in range(3)] == [1, 1, 1]


def test_unreadable_version_never_reuses_cached_rows(temp_db, monkeypatch):
    pattern_id = temp_db.create_ad_pattern(scope='global', text_template=AD_COPY, duration=30.0)
    matcher = TextPatternMatcher(db=temp_db)
    assert _match_count(matcher) == 1

    def unavailable():
        raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(temp_db, 'get_pattern_catalog_version', unavailable)
    with pattern_catalog_scope():
        assert _match_count(matcher) == 1
        _other_commit(temp_db, 'UPDATE ad_patterns SET is_active = 0 WHERE id = ?', (pattern_id,))
        assert _match_count(matcher) == 0
    assert matcher._catalog_version is None


def test_a_run_keeps_only_the_newest_catalog_rows(temp_db):
    pattern_id = temp_db.create_ad_pattern(scope='global', text_template=AD_COPY, duration=30.0)
    matcher = TextPatternMatcher(db=temp_db)
    with pattern_catalog_scope():
        for duration in (31.0, 32.0, 33.0):
            _other_commit(temp_db, 'UPDATE ad_patterns SET avg_duration = ? WHERE id = ?', (duration, pattern_id))
            assert _match_count(matcher) == 1
        assert len(_SCOPE.get()) == 1
