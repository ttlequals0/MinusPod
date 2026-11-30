"""Pattern index: catalog-independent weights, per-language stop words, persisted rows, corpus guard."""
import multiprocessing
import os
import random
import sqlite3
import sys

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import pattern_index
from pattern_index import PatternIndex
from text_pattern_matcher import TextPatternMatcher
from tests.unit.seed_corpus_support import (
    corpus_episodes, coverage, load_seed_patterns, load_segments, truth_spans)

AD_COPY = ("this episode is brought to you by acme mattress the best mattress for deep sleep "
           "visit acme dot com slash podcast for twenty percent off your first order")
FILLER = ("the hosts talk about the news of the week and answer listener questions about "
          "many different unrelated topics and stories ")
# Every word is an English stop word, so the English index keeps nothing of it.
STOP_WORD_TEXT = "it is what it is and we are all in on it with you"


def _row(pattern_id, text, source='local', language=None):
    return {'id': pattern_id, 'text_template': text, 'intro_variants': '[]', 'outro_variants': '[]',
            'scope': 'global', 'source': source, 'source_language': language, 'sponsor': 'Acme'}


def _content_scores(matcher, pattern_id, text):
    segments = [{'start': 0.0, 'end': 600.0, 'text': text}]
    full_text, segment_map = matcher._concat_segments(segments)
    pattern = next(p for p in matcher._patterns if p.id == pattern_id)
    return [(m.start, m.end, m.confidence) for m in
            matcher._find_content_matches(full_text, segments, segment_map, [pattern])]


def _synthetic_rows(count, start_id):
    rng = random.Random(7)
    pool = (FILLER + AD_COPY).split() + [f'brand{i}' for i in range(500)]
    return [_row(start_id + i, ' '.join(rng.choice(pool) for _ in range(90)), source='community')
            for i in range(count)]


def test_local_score_is_unchanged_by_ten_thousand_synced_patterns(temp_db):
    matcher = TextPatternMatcher(db=temp_db)
    local = [_row(1, AD_COPY)]
    transcript = FILLER + AD_COPY + ' ' + FILLER
    assert matcher._load_patterns(local)
    before = _content_scores(matcher, 1, transcript)
    assert before

    assert matcher._load_patterns(local + _synthetic_rows(10_000, 2))
    assert _content_scores(matcher, 1, transcript) == before


def test_english_pattern_drops_english_stop_words_and_other_languages_keep_them():
    index = PatternIndex.build([(1, STOP_WORD_TEXT, 'en'), (2, STOP_WORD_TEXT, 'de'),
                                (3, STOP_WORD_TEXT, None)])
    assert index.counts[index.row[1]].nnz == 0
    assert index.counts[index.row[3]].nnz == 0
    assert index.counts[index.row[2]].nnz > 0
    assert index.score([STOP_WORD_TEXT], [2])[0, 0] == pytest.approx(1.0)
    assert index.score([STOP_WORD_TEXT], [1])[0, 0] == 0.0


def test_language_groups_follow_the_english_or_unknown_rule():
    assert pattern_index.language_group(None) == 'en'
    assert pattern_index.language_group('') == 'en'
    assert pattern_index.language_group('en-US') == 'en'
    assert pattern_index.language_group('EN_gb') == 'en'
    assert pattern_index.language_group('es') == 'other'


def test_false_positive_check_uses_catalog_independent_weights():
    matcher = TextPatternMatcher(db=None)
    candidate = AD_COPY + ' and a free pillow with every order this week'
    alone = matcher.matches_false_positive(candidate, [AD_COPY])[1]
    crowded = matcher.matches_false_positive(
        candidate, [AD_COPY, FILLER, AD_COPY + ' ' + FILLER, 'free order week pillow'])[1]
    assert alone > 0
    assert crowded == pytest.approx(alone)


def test_false_positive_check_follows_the_language_rule():
    matcher = TextPatternMatcher(db=None)
    text = STOP_WORD_TEXT + ' ' + STOP_WORD_TEXT
    assert matcher.matches_false_positive(text, [text]) == (False, 0.0)
    is_match, score = matcher.matches_false_positive(text, [text], language='de')
    assert is_match
    assert score == pytest.approx(1.0)


# Coverage today (fitted TF-IDF, English stop words) of the seed catalog on each corpus
# transcript, in seconds: (labelled ad covered, non-ad covered).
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


def test_seed_catalog_loses_no_labelled_ad_and_adds_no_non_ad_time_on_the_corpus(temp_db):
    assert load_seed_patterns(temp_db) >= 197
    matcher = TextPatternMatcher(db=temp_db)
    episodes = corpus_episodes()
    assert {e.name for e in episodes} == set(TODAY_COVERAGE)
    for episode in episodes:
        ad, non_ad = coverage(matcher.find_matches(load_segments(episode)), truth_spans(episode))
        today_ad, today_non_ad = TODAY_COVERAGE[episode.name]
        assert ad >= today_ad, episode.name
        assert non_ad <= today_non_ad, episode.name


ENTRIES = [(1, AD_COPY, 'en'), (2, FILLER, None), (3, STOP_WORD_TEXT, 'de')]


def _count_transforms(monkeypatch):
    texts = []
    real = pattern_index._transform

    def counting(group, batch):
        texts.extend(batch)
        return real(group, batch)
    monkeypatch.setattr(pattern_index, '_transform', counting)
    return texts


def _same_scores(a, b):
    windows = [AD_COPY, FILLER + AD_COPY, STOP_WORD_TEXT]
    return np.array_equal(a.score(windows, [1, 2, 3]), b.score(windows, [1, 2, 3]))


def test_a_worker_loads_the_stored_index_without_rebuilding_rows(tmp_path, monkeypatch):
    path = tmp_path / 'index.npz'
    first = PatternIndex.build(ENTRIES, path=path)
    assert path.exists()
    transformed = _count_transforms(monkeypatch)
    second = PatternIndex.build(ENTRIES, path=path)
    assert transformed == []
    assert _same_scores(first, second)


def test_changed_pattern_set_reuses_stored_rows_and_rewrites_the_file(tmp_path, monkeypatch):
    path = tmp_path / 'index.npz'
    PatternIndex.build(ENTRIES, path=path)
    transformed = _count_transforms(monkeypatch)
    changed = [*ENTRIES[:2], (4, 'globex meal kits delivered weekly', 'en')]
    index = PatternIndex.build(changed, path=path)
    assert transformed == ['globex meal kits delivered weekly']
    assert set(index.row) == {1, 2, 4}
    transformed.clear()
    reloaded = PatternIndex.build(changed, path=path)
    assert transformed == []
    assert np.array_equal(reloaded.score([AD_COPY], [1, 2, 4]), index.score([AD_COPY], [1, 2, 4]))


def test_index_built_by_other_library_versions_is_rebuilt(tmp_path, monkeypatch):
    path = tmp_path / 'index.npz'
    PatternIndex.build(ENTRIES, path=path)
    monkeypatch.setattr(pattern_index, 'FORMAT_META', {**pattern_index.FORMAT_META, 'sklearn': '0.0'})
    transformed = _count_transforms(monkeypatch)
    PatternIndex.build(ENTRIES, path=path)
    assert sorted(transformed) == sorted(text for _, text, _ in ENTRIES)
    transformed.clear()
    PatternIndex.build(ENTRIES, path=path)
    assert transformed == []


@pytest.mark.parametrize('damage', ['truncate', 'flip', 'garbage'])
def test_damaged_index_file_is_rebuilt_not_trusted(tmp_path, monkeypatch, damage):
    path = tmp_path / 'index.npz'
    expected = PatternIndex.build(ENTRIES)
    PatternIndex.build(ENTRIES, path=path)
    raw = path.read_bytes()
    if damage == 'truncate':
        path.write_bytes(raw[: len(raw) // 2])
    elif damage == 'flip':
        # Flip bytes inside the stored arrays but keep the archive readable.
        with np.load(path, allow_pickle=False) as stored:
            arrays = {name: stored[name].copy() for name in stored.files}
        arrays['data'][0] += 5
        with open(path, 'wb') as f:
            np.savez(f, **arrays)
    else:
        path.write_bytes(b'not an index')
    transformed = _count_transforms(monkeypatch)
    index = PatternIndex.build(ENTRIES, path=path)
    assert sorted(transformed) == sorted(text for _, text, _ in ENTRIES)
    assert _same_scores(index, expected)


def _start_worker(path, entries, rounds):
    for _ in range(rounds):
        PatternIndex.build(entries, path=path)


def test_workers_starting_together_leave_a_valid_file(tmp_path, monkeypatch):
    path = tmp_path / 'index.npz'
    sets = [ENTRIES, ENTRIES[:2], [*ENTRIES, (4, 'globex meal kits delivered weekly', 'en')]]
    ctx = multiprocessing.get_context('fork')
    workers = [ctx.Process(target=_start_worker, args=(path, sets[i % 3], 20)) for i in range(6)]
    for w in workers:
        w.start()
    for w in workers:
        w.join(60)
        assert w.exitcode == 0
    assert [p.name for p in tmp_path.iterdir()] == ['index.npz']
    stored = pattern_index._read(path)
    assert stored is not None
    keys, counts = stored
    assert counts.shape[0] == len(keys)
    transformed = _count_transforms(monkeypatch)
    PatternIndex.build(ENTRIES[:2], path=path)
    assert transformed == []


def test_matcher_persists_under_the_data_directory_and_reloads_without_rebuilding(temp_db, monkeypatch):
    temp_db.create_ad_pattern(scope='global', text_template=AD_COPY, duration=30.0)
    segments = [{'start': 0.0, 'end': 60.0, 'text': FILLER + AD_COPY + ' ' + FILLER}]
    first = TextPatternMatcher(db=temp_db).find_matches(segments)
    assert first
    assert (temp_db.data_dir / pattern_index.INDEX_FILE).exists()
    transformed = _count_transforms(monkeypatch)
    assert TextPatternMatcher(db=temp_db).find_matches(segments) == first
    assert AD_COPY not in transformed


def test_unchanged_catalog_is_not_reread_until_another_worker_writes(temp_db, monkeypatch):
    sponsor_id = temp_db.create_known_sponsor('Acme', tags=['science'])
    pattern_id = temp_db.create_ad_pattern(
        scope='global', source='community', sponsor_id=sponsor_id,
        text_template=AD_COPY, duration=30.0)
    matcher = TextPatternMatcher(db=temp_db)
    segments = [{'start': 0.0, 'end': 60.0, 'text': FILLER + AD_COPY + ' ' + FILLER}]
    assert matcher.find_matches(segments)
    reads = []
    original_get = temp_db.get_ad_patterns
    monkeypatch.setattr(temp_db, 'get_ad_patterns',
                        lambda *a, **k: reads.append(1) or original_get(*a, **k))

    assert matcher.find_matches(segments)
    temp_db.increment_pattern_match(pattern_id)
    assert matcher.find_matches(segments, podcast_tags={'science'})
    assert reads == []

    with sqlite3.connect(temp_db.db_path) as other_worker:
        other_worker.execute("UPDATE known_sponsors SET tags = '[\"finance\"]' WHERE id = ?",
                             (sponsor_id,))
    assert matcher.find_matches(segments, podcast_tags={'science'}) == []
    assert reads == [1]

    with sqlite3.connect(temp_db.db_path) as other_worker:
        other_worker.execute('DELETE FROM ad_patterns WHERE id = ?', (pattern_id,))
    assert matcher.find_matches(segments) == []
    assert reads == [1, 1]
