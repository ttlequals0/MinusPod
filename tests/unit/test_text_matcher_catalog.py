"""Text matcher guards: labelled-ad coverage on the corpus, short reads in show talk,
false positive pairs, and rereading the pattern catalog only after it changes."""
import json
import sqlite3
import threading

import pytest

from text_pattern_matcher import TextPatternMatcher
from utils.pattern_catalog import _SCOPE, pattern_catalog_scope
from tests.unit.seed_corpus_support import (
    CORPUS, SEED_DIR, corpus_episodes, coverage, load_seed_patterns, load_segments, truth_spans)

AD_COPY = ("this episode is brought to you by acme mattress the best mattress for deep sleep "
           "visit acme dot com slash podcast for twenty percent off your first order")
FILLER = ("the hosts talk about the news of the week and answer listener questions about "
          "many different unrelated topics and stories ")

# Coverage of the seed catalog on each corpus transcript, in seconds (labelled ad covered,
# non-ad covered), measured with the matcher at commit f7af4ef0e.
TODAY_COVERAGE = {
    'ep-ai-cloud-essentials-e8dc897fbd6b': (0.0, 0.0),
    'ep-andy-and-ari-e774e8022fab': (119.7, 0.0),
    'ep-crime-junkie-8ce498f299d7': (0.0, 0.0),
    'ep-daily-gist-chicago-70a82fe93a5c': (0.0, 0.0),
    'ep-daily-tech-news-show-b576979e1fe8': (295.24, 58.35),
    'ep-daily-tech-news-show-c1904b8605f7': (379.02, 12.75),
    'ep-drink-champs-30c9a2d49f13': (450.86, 212.356),
    'ep-glt1412515089-373d5ba5007b': (102.34, 17.28),
    'ep-it-s-a-thing-e339179dfad6': (0.0, 0.0),
    'ep-on-air-with-dan-and-alex2-574e4f303730': (29.6, 0.0),
    'ep-oxide-and-friends-ce789ff5b62e': (0.0, 0.0),
    'ep-security-now-audio-2850b24903b2': (96.58, 21.79),
    'ep-the-brilliant-idiots-0bb9bf634c8e': (23.14, 66.86),
    'ep-the-tim-dillon-show-f62bd5fa1cfe': (61.73, 28.53),
    'ep-tosh-show-5f6894439bb6': (74.7, 15.72),
}

# Non-ad seconds covered when one seed under 250 characters is read once in the middle of
# 200 show-talk segments, with the whole seed catalog loaded; measured at commit f7af4ef0e.
SHORT_READ_NON_AD_S = {
    '7-eleven-ae53b762': 53.66,
    'arizona-state-university-fdec9424': 53.66,
    'audi-72616542': 0.0,
    'pura-576bbf9a': 73.28,
    'resorts-world-61b7f12f': 53.66,
    'simplybusiness-com-ad0a0b70': 53.66,
    'thumbtack-677bee24': 34.233,
    'tiktok-56c150bb': 0.0,
    'tiktok-96b18e49': 73.28,
    'tnawrestling-com-8f59460b': 53.66,
    'vrbo-1ce50633': 0.0,
    'vrbo-81b71066': 0.0,
}


@pytest.fixture
def seed_matcher(temp_db):
    assert load_seed_patterns(temp_db) >= 197
    return TextPatternMatcher(db=temp_db)


def test_seed_catalog_loses_no_labelled_ad_and_adds_no_non_ad_time_on_the_corpus(seed_matcher):
    episodes = corpus_episodes()
    assert {e.name for e in episodes} == set(TODAY_COVERAGE)
    for episode in episodes:
        ad, non_ad = coverage(seed_matcher.find_matches(load_segments(episode)), truth_spans(episode))
        today_ad, today_non_ad = TODAY_COVERAGE[episode.name]
        assert ad >= today_ad, episode.name
        assert non_ad <= today_non_ad, episode.name


def _show_talk():
    episode = CORPUS / 'ep-oxide-and-friends-ce789ff5b62e'
    ads = truth_spans(episode)
    segments = json.loads((episode / 'segments.json').read_text(encoding='utf-8'))
    talk = [s for s in segments if not any(a - 5 <= s['start'] <= b + 5 for a, b in ads)][200:400]
    out, t = [], 0.0
    for s in talk:
        out.append({'start': t, 'end': t + s['end'] - s['start'], 'text': s['text']})
        t = out[-1]['end']
    return out


def test_a_short_read_in_show_talk_covers_no_more_show_talk(seed_matcher):
    talk = _show_talk()
    mid = len(talk) // 2
    checked = 0
    for path in sorted(SEED_DIR.glob('*.json')):
        if path.name == 'index.json':
            continue
        text = json.loads(path.read_text(encoding='utf-8'))['text_template']
        if len(text) >= 250:
            continue
        start, length = talk[mid]['start'], len(text) / 15.0
        segments = (talk[:mid] + [{'start': start, 'end': start + length, 'text': text}]
                    + [{**s, 'start': s['start'] + length, 'end': s['end'] + length} for s in talk[mid:]])
        _, non_ad = coverage(seed_matcher.find_matches(segments), [(start, start + length)])
        assert non_ad <= SHORT_READ_NON_AD_S[path.stem], path.stem
        checked += 1
    assert checked == len(SHORT_READ_NON_AD_S)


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
