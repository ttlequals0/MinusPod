"""Text matcher index: English stop words by language, the sponsor-name gate, fixed local weights, the on-disk cache."""
import json
import random

import numpy as np
import pytest

import text_pattern_matcher as tpm
from text_pattern_matcher import AdPattern, TextPatternMatcher

AD_COPY = ("this episode is brought to you by acme mattress the best mattress for deep sleep "
           "visit acme dot com slash podcast for twenty percent off your first order")
FILLER = ("the hosts talk about the news of the week and answer listener questions about many "
          "different unrelated topics and stories ")
SEGMENTS = [{'start': 0.0, 'end': 120.0, 'text': FILLER + AD_COPY + ' ' + FILLER}]
FULL_TEXT = SEGMENTS[0]['text'] + ' '
SEGMENT_MAP = [(0, len(FULL_TEXT), 0)]
STOPWORD_TEXT = 'of the and to in it is that of the and to in it is that of the and to in it is that'


def _row(pattern_id, text, **kwargs):
    row = {'id': pattern_id, 'text_template': text, 'intro_variants': '[]', 'outro_variants': '[]',
           'sponsor_id': None, 'sponsor': None, 'scope': 'global', 'source': 'local',
           'source_language': None, 'created_by': 'user'}
    row.update(kwargs)
    return row


def _ad_pattern(pattern_id=1, **kwargs):
    fields = dict(id=pattern_id, text_template=AD_COPY, intro_variants=[], outro_variants=[],
                  sponsor='Acme', scope='global')
    fields.update(kwargs)
    return AdPattern(**fields)


class TestEnglishStopWordsOnlyForEnglish:
    def test_vectorizer_mode_follows_the_language(self):
        assert tpm._new_vectorizer(True).stop_words == 'english'
        assert tpm._new_vectorizer(False).stop_words is None

    def test_each_language_gets_its_own_index(self, temp_db):
        matcher = TextPatternMatcher(db=temp_db)
        matcher._initialized = True
        matcher._load_patterns([
            _row(1, AD_COPY, source_language='en'),
            _row(2, AD_COPY + ' one', source_language=None),
            _row(3, AD_COPY + ' two', source_language='es'),
        ])
        assert set(matcher._indexes) == {(True, False), (False, False)}
        english, other = matcher._indexes[(True, False)], matcher._indexes[(False, False)]
        assert set(english.row_index) == {1, 2}
        assert set(other.row_index) == {3}
        assert 'the' not in english.vectorizer.vocabulary_
        assert 'the' in other.vectorizer.vocabulary_

    def test_region_tagged_english_counts_as_english(self, temp_db):
        matcher = TextPatternMatcher(db=temp_db)
        matcher._initialized = True
        matcher._load_patterns([_row(1, AD_COPY, source_language='en-GB')])
        assert set(matcher._indexes) == {(True, False)}

    def test_false_positive_matcher_keeps_stop_words_for_other_languages(self):
        matcher = TextPatternMatcher()
        assert matcher.matches_false_positive(STOPWORD_TEXT, [STOPWORD_TEXT]) == (False, 0.0)
        assert matcher.matches_false_positive(STOPWORD_TEXT, [STOPWORD_TEXT], language='en') == (False, 0.0)
        is_match, score = matcher.matches_false_positive(STOPWORD_TEXT, [STOPWORD_TEXT], language='es')
        assert is_match and score == pytest.approx(1.0)


class TestSponsorNameGate:
    @pytest.fixture
    def searched(self, monkeypatch):
        calls = []
        inner = TextPatternMatcher._fuzzy_find

        def spy(self, text, phrase, cutoff=0):
            calls.append(phrase)
            return inner(self, text, phrase, cutoff)
        monkeypatch.setattr(TextPatternMatcher, '_fuzzy_find', spy)
        return calls

    def _run(self, matcher, patterns, text=FULL_TEXT):
        segments = [{'start': 0.0, 'end': 120.0, 'text': text}]
        return matcher._find_phrase_matches(text, segments, [(0, len(text), 0)], patterns)

    INTRO = 'this episode is brought to you by acme mattress the best mattress'

    def test_sponsor_absent_from_transcript_skips_the_search(self, searched):
        pattern = _ad_pattern(sponsor='Zorbo', intro_variants=[self.INTRO])
        self._run(TextPatternMatcher(), [pattern])
        assert searched == []

    def test_sponsor_named_in_transcript_is_searched(self, searched):
        pattern = _ad_pattern(sponsor='Acme', intro_variants=[self.INTRO])
        self._run(TextPatternMatcher(), [pattern])
        assert searched

    def test_name_must_be_a_whole_word(self, searched):
        pattern = _ad_pattern(sponsor='Acm', intro_variants=[self.INTRO])
        self._run(TextPatternMatcher(), [pattern])
        assert searched == []

    @pytest.mark.parametrize('fields', [
        {'sponsor': None},
        {'sponsor': 'Zorbo', 'category': 'intro'},
        {'sponsor': 'Zorbo', 'category': 'outro'},
        {'sponsor': 'Zorbo', 'category': 'recap'},
        {'sponsor': 'Zorbo', 'category': 'interaction'},
    ])
    def test_patterns_without_a_sponsor_by_design_are_still_searched(self, searched, fields):
        pattern = _ad_pattern(intro_variants=[self.INTRO], **fields)
        self._run(TextPatternMatcher(), [pattern])
        assert searched

    def test_alias_in_transcript_opens_the_gate(self, temp_db, searched):
        with temp_db.transaction() as conn:
            conn.execute("INSERT INTO known_sponsors (name, aliases) VALUES ('Zorbo', ?)",
                         (json.dumps(['Acme Mattress']),))
        pattern = _ad_pattern(sponsor='Zorbo', intro_variants=[self.INTRO])
        self._run(TextPatternMatcher(db=temp_db), [pattern])
        assert searched

    def test_sponsor_inside_unspaced_script_opens_the_gate(self, searched):
        intro = '今回のエピソードはテスト株式会社の提供でお送りしますのでよろしくお願いします'
        text = intro + ' ' + intro
        pattern = _ad_pattern(sponsor='テスト株式会社', intro_variants=[intro], source_language='ja')
        self._run(TextPatternMatcher(), [pattern], text)
        assert searched


class TestLocalScoresIgnoreSyncedPatterns:
    def _scores(self, matcher, local):
        matches = matcher._find_content_matches(FULL_TEXT, SEGMENTS, SEGMENT_MAP, [local])
        return [(m.pattern_id, m.start, m.end, m.confidence) for m in matches]

    def _synced_rows(self, count):
        rng = random.Random(7)
        words = (AD_COPY + ' ' + FILLER).split() + [f'term{i}' for i in range(500)]
        return [_row(1000 + i, ' '.join(rng.choices(words, k=40)), source='community',
                     created_by='community', sponsor_id=i + 1, sponsor=f'Sponsor{i}')
                for i in range(count)]

    def test_adding_thousands_of_synced_patterns_leaves_a_local_score_unchanged(self, temp_db):
        local_row = _row(1, AD_COPY)
        local = _ad_pattern(1)
        matcher = TextPatternMatcher(db=temp_db)
        matcher._initialized = True
        matcher._load_patterns([local_row])
        before = self._scores(matcher, local)
        assert before and before[0][3] >= tpm.TFIDF_THRESHOLD

        matcher._load_patterns([local_row] + self._synced_rows(3000))
        assert len(matcher._patterns) == 3001
        assert self._scores(matcher, local) == before

    def test_synced_patterns_are_scored_in_their_own_space(self, temp_db):
        matcher = TextPatternMatcher(db=temp_db)
        matcher._initialized = True
        matcher._load_patterns([_row(1, AD_COPY), _row(2, AD_COPY, source='community', created_by='community')])
        assert set(matcher._indexes) == {(True, False), (True, True)}
        assert set(matcher._indexes[(True, True)].row_index) == {2}

    def test_protected_community_row_counts_as_local(self, temp_db):
        matcher = TextPatternMatcher(db=temp_db)
        matcher._initialized = True
        matcher._load_patterns([_row(1, AD_COPY, source='community', protected_from_sync=1)])
        assert set(matcher._indexes) == {(True, False)}


class TestPersistedIndex:
    @pytest.fixture
    def catalog(self, temp_db):
        ids = [temp_db.create_ad_pattern(scope='global', text_template=AD_COPY + f' variant {i}',
                                         sponsor_id=temp_db.create_known_sponsor(f'Acme{i}'))
               for i in range(3)]
        ids.append(temp_db.create_ad_pattern(
            scope='global', text_template=AD_COPY + ' community read', source='community',
            created_by='community', source_language='es'))
        return ids

    @staticmethod
    def _cache_file(db):
        return db.data_dir / '.cache' / 'text-matcher' / 'tfidf-index.npz'

    @staticmethod
    def _no_fit(monkeypatch):
        def refuse(*args, **kwargs):
            raise AssertionError('refit')
        monkeypatch.setattr(tpm, '_fit_index', refuse)

    def _start(self, db):
        matcher = TextPatternMatcher(db=db)
        matcher._ensure_initialized()
        return matcher

    def _transform(self, matcher):
        return {key: (index.vectorizer.transform([FULL_TEXT]).toarray(), index.vectors.toarray(), dict(index.row_index),
                      sorted(index.buckets))
                for key, index in matcher._indexes.items()}

    def test_unchanged_catalog_loads_the_saved_index_without_refitting(self, temp_db, catalog, monkeypatch):
        first = self._start(temp_db)
        assert self._cache_file(temp_db).exists()
        self._no_fit(monkeypatch)
        second = self._start(temp_db)
        saved, loaded = self._transform(first), self._transform(second)
        assert saved.keys() == loaded.keys()
        for key in saved:
            for a, b in zip(saved[key], loaded[key], strict=True):
                assert np.array_equal(a, b) if isinstance(a, np.ndarray) else a == b

    def test_loaded_index_scores_like_the_fitted_one(self, temp_db, catalog, monkeypatch):
        fitted = self._start(temp_db)
        local = next(p for p in fitted._patterns if p.id == catalog[0])
        before = fitted._find_content_matches(FULL_TEXT, SEGMENTS, SEGMENT_MAP, [local])
        self._no_fit(monkeypatch)
        loaded = self._start(temp_db)
        assert [(m.pattern_id, m.confidence) for m in loaded._find_content_matches(
            FULL_TEXT, SEGMENTS, SEGMENT_MAP, [local])] == [(m.pattern_id, m.confidence) for m in before]

    def test_cache_holds_no_pickled_objects(self, temp_db, catalog):
        self._start(temp_db)
        with np.load(self._cache_file(temp_db), allow_pickle=False) as archive:
            assert all(archive[name].dtype != object for name in archive.files)

    def test_a_changed_catalog_refits_and_replaces_the_file(self, temp_db, catalog, monkeypatch):
        self._start(temp_db)
        temp_db.create_ad_pattern(scope='global', text_template='a brand new local read about nothing')
        fits = []
        inner = tpm._fit_index
        monkeypatch.setattr(tpm, '_fit_index', lambda key, members: fits.append(key) or inner(key, members))
        self._start(temp_db)
        assert fits
        fits.clear()
        self._start(temp_db)
        assert not fits

    def test_same_version_but_different_content_refits(self, temp_db, catalog, monkeypatch):
        self._start(temp_db)
        with temp_db.transaction() as conn:
            conn.execute('UPDATE ad_patterns SET text_template = ? WHERE id = ?', ('edited behind the version', catalog[0]))
        fits = []
        inner = tpm._fit_index
        monkeypatch.setattr(tpm, '_fit_index', lambda key, members: fits.append(key) or inner(key, members))
        matcher = self._start(temp_db)
        assert fits
        assert 'edited' in matcher._indexes[(True, False)].vectorizer.vocabulary_

    @pytest.mark.parametrize('damage', ['garbage', 'truncated', 'empty', 'wrong_format'])
    def test_an_unreadable_file_falls_back_to_a_refit(self, temp_db, catalog, damage):
        path = self._cache_file(temp_db)
        self._start(temp_db)
        data = path.read_bytes()
        if damage == 'garbage':
            path.write_bytes(b'not an archive')
        elif damage == 'truncated':
            path.write_bytes(data[:len(data) // 2])
        elif damage == 'empty':
            path.write_bytes(b'')
        else:
            with np.load(path, allow_pickle=False) as archive:
                arrays = {name: archive[name] for name in archive.files}
            meta = json.loads(arrays['meta'].tobytes())
            meta['format'] = 99
            arrays['meta'] = np.frombuffer(json.dumps(meta).encode(), dtype=np.uint8)
            np.savez(path, **arrays)
        matcher = self._start(temp_db)
        assert set(matcher._indexes) == {(True, False), (False, True)}
        assert matcher._indexes[(True, False)].vectorizer.transform([FULL_TEXT]).nnz

    def test_a_pickled_file_is_never_loaded(self, temp_db, catalog):
        path = self._cache_file(temp_db)
        self._start(temp_db)
        np.savez(path, meta=np.array([{'format': 1}], dtype=object))
        matcher = self._start(temp_db)
        assert matcher._indexes

    def test_unwritable_cache_location_does_not_break_loading(self, temp_db, catalog):
        (temp_db.data_dir / '.cache').write_text('a file where the directory should be')
        assert self._start(temp_db)._indexes


class TestEnglishScoringUnchanged:
    def test_all_local_english_catalog_scores_like_the_single_fit(self, temp_db):
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.metrics.pairwise import cosine_similarity

        templates = [AD_COPY, AD_COPY.replace('mattress', 'pillow') + ' use code sleep',
                     'this show is sponsored by globex hosting get your domain today']
        matcher = TextPatternMatcher(db=temp_db)
        matcher._initialized = True
        matcher._load_patterns([_row(i + 1, t, source_language='en') for i, t in enumerate(templates)])
        assert set(matcher._indexes) == {(True, False)}
        index = matcher._indexes[(True, False)]

        old = TfidfVectorizer(ngram_range=(1, 3), min_df=1, stop_words='english', lowercase=True)
        old.fit(templates + [' '.join(tpm.BASE_AD_VOCABULARY)])
        old_vectors = old.transform(templates)
        assert index.vectorizer.vocabulary_ == old.vocabulary_

        windows = [FILLER + AD_COPY[:120], AD_COPY, FILLER]
        for window in windows:
            new_scores = cosine_similarity(index.vectorizer.transform([window]), index.vectors)
            old_scores = cosine_similarity(old.transform([window]), old_vectors)
            assert np.array_equal(new_scores, old_scores)


class _SponsorDb:
    def __init__(self, *rows):
        self._rows = list(rows)

    def get_known_sponsors(self, active_only=True):
        return self._rows


class TestSponsorGateSpelling:
    def _named(self, sponsor, transcript, aliases=None):
        matcher = TextPatternMatcher(db=_SponsorDb({'name': sponsor, 'aliases': aliases}))
        pattern = _ad_pattern(sponsor=sponsor, category='sponsor')
        return sponsor in matcher._named_sponsors(transcript, transcript.lower(), [pattern])

    def test_two_words_in_transcript_one_word_in_table(self):
        assert self._named('ZipRecruiter', 'today brought to you by Zip Recruiter the hiring site')

    def test_one_word_in_transcript_two_words_in_table(self):
        assert self._named('Mint Mobile', 'today brought to you by MintMobile the phone plan')

    def test_two_words_both_sides(self):
        assert self._named('Mint Mobile', 'today brought to you by Mint mobile the phone plan')

    def test_different_case(self):
        assert self._named('ZipRecruiter', 'THIS IS ZIPRECRUITER SPEAKING')

    def test_hyphenated_transcript_spelling(self):
        assert self._named('ZipRecruiter', 'brought to you by zip-recruiter today')

    def test_alias_split_across_words(self):
        assert self._named('Acme Corp', 'sponsored by Acme Mattress', aliases=['acmemattress'])

    def test_short_name_is_not_found_inside_a_longer_word(self):
        assert not self._named('Zocdoc', 'we saw a zocdocument about it')
        assert not self._named('Mint', 'the peppermint tea and a hint of lemon')

    def test_joined_words_must_be_whole_words(self):
        assert not self._named('ZipRecruiter', 'the zipper recruiters association met')
        assert not self._named('Mint Mobile', 'a hint mobile phone plan')


class TestIndexCacheLock:
    @pytest.fixture
    def catalog(self, temp_db):
        for i in range(3):
            temp_db.create_ad_pattern(scope='global', text_template=AD_COPY + f' variant {i}')

    @staticmethod
    def _cache_dir(db):
        return db.data_dir / '.cache' / 'text-matcher'

    def test_concurrent_loaders_fit_once_and_the_rest_read(self, temp_db, catalog, monkeypatch):
        import threading
        fits = []
        inner = tpm._fit_index
        monkeypatch.setattr(tpm, '_fit_index', lambda key, members: fits.append(key) or inner(key, members))
        matchers = [TextPatternMatcher(db=temp_db) for _ in range(4)]
        threads = [threading.Thread(target=m._ensure_initialized) for m in matchers]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert len(fits) == 1
        assert all(m._indexes for m in matchers)

    def test_a_lock_that_stays_held_fits_without_the_cache(self, temp_db, catalog, monkeypatch):
        import fcntl
        import os
        monkeypatch.setattr(tpm, 'INDEX_CACHE_LOCK_WAIT_S', 0.2)
        self._cache_dir(temp_db).mkdir(parents=True)
        fd = os.open(self._cache_dir(temp_db) / 'tfidf-index.lock', os.O_CREAT | os.O_RDWR)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            matcher = TextPatternMatcher(db=temp_db)
            matcher._ensure_initialized()
        finally:
            os.close(fd)
        assert matcher._indexes
        assert not (self._cache_dir(temp_db) / 'tfidf-index.npz').exists()
