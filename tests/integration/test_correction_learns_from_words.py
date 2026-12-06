"""Confirm and adjust learn a new pattern only from the word-timed original segments, like the pipeline."""
import pytest

from tests.integration.fingerprint_helpers import (  # noqa: E402
    EPISODE, SLUG, csrf, post_correction, seed_timed_transcript,
)
from tests.segment_helpers import timed_segment
from text_pattern_matcher import TextPatternMatcher
from utils.markers import note_fold, recorded_member_spans

AD = (
    "Acme Tools keeps your workshop running without the usual hassle. "
    "Every Acme Tools order ships quickly and arrives ready to use. "
    "Visit Acme Tools online for the current listener offer today."
)
SECOND_AD = (
    "Beta Corp files your small business taxes in a single afternoon. "
    "Beta Corp reads every form so you never have to open one. "
    "Try Beta Corp online and see the difference for yourself."
)
SOCKS_AD = (
    "Zorblax makes the softest socks you will ever put on your feet. "
    "Every pair of Zorblax socks is knitted slowly from merino wool. "
    "Ask for Zorblax at your local shop and feel the difference."
)
HOST_BEFORE = 'That wraps up our talk today.'
HOST_AFTER = 'Back to the show now everyone.'
SPONSORS = ('Acme Tools', 'Beta Corp', 'Zorblax')
PARITY_SLUG = 'parity-feed'


def _seed(db, segments, markers, with_segments=True):
    """Store the transcript (always), the word-timed segments (unless told not to) and the markers."""
    seed_timed_transcript(db, [(seg['start'], seg['end'], seg['text']) for seg in segments])
    if with_segments:
        db.save_original_segments(SLUG, EPISODE, segments)
    db.save_episode_details(SLUG, EPISODE, ad_markers=markers)


def _marker(start, end, sponsor='Acme Tools', **extra):
    return {'start': start, 'end': end, 'sponsor': sponsor, 'reason': f'{sponsor} read',
            'confidence': 0.95, 'category': 'sponsor', 'detection_stage': 'claude',
            'was_cut': True, **extra}


def _own_patterns(db):
    rows = db.get_connection().execute(
        "SELECT id FROM ad_patterns WHERE created_from_episode_id = ? AND podcast_id = ? ORDER BY id",
        (EPISODE, SLUG)).fetchall()
    return [db.get_ad_pattern_by_id(row['id']) for row in rows]


@pytest.fixture
def brands(fp_feed):
    """Acme Tools and Beta Corp registered; sponsor rows this test adds are removed after it."""
    existing = {name for name in SPONSORS if fp_feed.get_known_sponsor_by_name(name)}
    for name in SPONSORS[:2]:
        if name not in existing:
            fp_feed.create_known_sponsor(name)
    fp_feed.create_podcast(PARITY_SLUG, 'https://example.com/parity.xml', 'Parity Feed')
    yield fp_feed
    # The patterns go first: they reference the sponsor rows.
    fp_feed.delete_podcast(PARITY_SLUG)
    fp_feed.delete_podcast(SLUG)
    added = [name for name in SPONSORS if name not in existing]
    if added:
        conn = fp_feed.get_connection()
        conn.execute(f"DELETE FROM known_sponsors WHERE name IN ({','.join('?' * len(added))})",  # noqa: S608
                     added)
        conn.commit()


# Host words open the first segment, the read follows; the next segment is the show again.
HOST_LED = [
    timed_segment((HOST_BEFORE, 0.0, 4.0), (AD, 4.0, 34.0)),
    timed_segment((HOST_AFTER, 34.0, 40.0)),
]
# The same read in its own segment, framed by host segments.
FRAMED = [
    timed_segment((HOST_BEFORE, 0.0, 4.0)),
    timed_segment((AD, 4.0, 34.0)),
    timed_segment((HOST_AFTER, 34.0, 40.0)),
]


def _confirm(app_client, start, end, **extra):
    return post_correction(app_client, {
        'type': 'confirm', 'original_ad': {'start': start, 'end': end, 'sponsor': 'Acme Tools'},
        **extra})


def test_a_confirm_never_queues_its_pattern_for_automatic_cleanup(app_client, brands):
    brands.set_setting('pattern_cleanup_enabled', 'true')
    brands.set_setting('pattern_cleanup_auto_apply_new', 'true')
    try:
        _seed(brands, HOST_LED, [_marker(4.0, 34.0)])
        assert _confirm(app_client, 4.0, 34.0).status_code == 200
        pattern, = _own_patterns(brands)
        assert pattern['cleanup_queued'] is None
    finally:
        brands.clear_setting('pattern_cleanup_enabled')
        brands.clear_setting('pattern_cleanup_auto_apply_new')


def test_confirm_learns_the_intro_from_the_first_ad_word(app_client, brands):
    _seed(brands, HOST_LED, [_marker(4.0, 34.0)])
    response = _confirm(app_client, 4.0, 34.0)
    assert response.status_code == 200
    pattern, = _own_patterns(brands)
    assert response.get_json()['pattern_id'] == pattern['id']
    assert pattern['text_template'].startswith('Acme Tools keeps')
    assert HOST_BEFORE not in pattern['text_template']
    assert HOST_AFTER not in pattern['text_template']
    assert pattern['avg_duration'] == pytest.approx(30.0)


def test_trimmed_confirm_learns_the_trimmed_duration(app_client, brands):
    _seed(brands, FRAMED, [_marker(0.0, 40.0)])
    response = _confirm(app_client, 0.0, 40.0, adjusted_start=4.0, adjusted_end=34.0)
    assert response.status_code == 200
    pattern, = _own_patterns(brands)
    assert pattern['avg_duration'] == pytest.approx(30.0)
    assert pattern['text_template'].startswith('Acme Tools keeps')
    assert HOST_BEFORE not in pattern['text_template']


def test_adjust_learns_from_the_adjusted_words(app_client, brands):
    _seed(brands, FRAMED, [_marker(0.0, 40.0)])
    response = post_correction(app_client, {
        'type': 'adjust', 'original_ad': {'start': 0.0, 'end': 40.0, 'sponsor': 'Acme Tools'},
        'adjusted_start': 4.0, 'adjusted_end': 34.0})
    assert response.status_code == 200
    pattern, = _own_patterns(brands)
    assert response.get_json()['pattern_id'] == pattern['id']
    assert pattern['avg_duration'] == pytest.approx(30.0)
    assert pattern['text_template'].startswith('Acme Tools keeps')
    assert HOST_AFTER not in pattern['text_template']


def test_two_merged_reads_learn_like_the_pipeline_with_a_fingerprint_each(
        app_client, brands, fp_original, stub_fingerprinting):
    segments = [timed_segment((AD, 10.0, 40.0)), timed_segment((SECOND_AD, 40.0, 70.0))]
    marker = _marker(10.0, 70.0, merged_member_spans=[
        {'start': 10.0, 'end': 40.0, 'sponsor': 'Acme Tools'},
        {'start': 40.0, 'end': 70.0, 'sponsor': 'Beta Corp'}])
    expected = TextPatternMatcher(db=brands).create_patterns_from_ad(
        segments, 10.0, 70.0, sponsor='Acme Tools', podcast_id=PARITY_SLUG,
        episode_id=EPISODE, category='sponsor', ad=dict(marker))
    assert len(expected) == 2
    _seed(brands, segments, [marker])

    response = _confirm(app_client, 10.0, 70.0)

    assert response.status_code == 200
    patterns = _own_patterns(brands)
    assert [p['sponsor'] for p in patterns] == ['Acme Tools', 'Beta Corp']
    assert [p['avg_duration'] for p in patterns] == pytest.approx(
        [piece['end'] - piece['start'] for piece in expected])
    assert response.get_json()['pattern_id'] == patterns[0]['id']
    assert response.get_json()['fingerprintStored'] is True
    spans = [(row['source_start'], row['source_end'])
             for row in (brands.get_audio_fingerprint(p['id']) for p in patterns)]
    assert spans == [(piece['start'], piece['end']) for piece in expected]


def _no_segments_body(kind):
    body = {'type': kind, 'original_ad': {'start': 4.0, 'end': 34.0, 'sponsor': 'Acme Tools'}}
    if kind == 'adjust':
        body.update(adjusted_start=4.0, adjusted_end=34.0)
    return body


@pytest.mark.parametrize('kind', ['confirm', 'adjust'])
def test_without_original_segments_the_transcript_text_is_learned(app_client, brands, kind, caplog):
    caplog.set_level('INFO')
    _seed(brands, FRAMED, [_marker(4.0, 34.0)], with_segments=False)
    response = post_correction(app_client, _no_segments_body(kind))
    assert response.status_code == 200
    pattern, = _own_patterns(brands)
    assert response.get_json()['pattern_id'] == pattern['id']
    assert pattern['text_template'] == AD
    assert pattern['avg_duration'] == pytest.approx(30.0)
    assert 'so the stored transcript text is read for' in caplog.text


def test_thumbs_up_without_original_segments_learns_the_transcript_text(app_client, brands):
    _seed(brands, FRAMED, [_marker(4.0, 34.0)], with_segments=False)
    response = app_client.put(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/rating',
                              json={'rating': 'up'}, headers=csrf(app_client))
    assert response.status_code == 200
    pattern, = _own_patterns(brands)
    assert pattern['text_template'] == AD


def test_without_segments_a_disabled_near_duplicate_is_not_reactivated(app_client, brands):
    _seed(brands, FRAMED, [_marker(4.0, 34.0)], with_segments=False)
    assert post_correction(app_client, _no_segments_body('confirm')).status_code == 200
    pattern, = _own_patterns(brands)
    brands.update_ad_pattern(pattern['id'], is_active=0)
    assert post_correction(app_client, _no_segments_body('confirm')).status_code == 200
    assert len(_own_patterns(brands)) == 1


@pytest.mark.parametrize('kind', ['confirm', 'adjust'])
def test_without_segments_or_transcript_nothing_is_learned_but_the_correction_is_recorded(
        app_client, brands, kind, caplog):
    caplog.set_level('INFO')
    _seed(brands, HOST_LED, [_marker(4.0, 34.0)], with_segments=False)
    conn = brands.get_connection()
    conn.execute("UPDATE episode_details SET original_transcript_text = NULL, transcript_text = NULL")
    conn.commit()
    body = _no_segments_body(kind)
    response = post_correction(app_client, body)
    assert response.status_code == 200
    assert response.get_json()['pattern_id'] is None
    assert _own_patterns(brands) == []
    assert 'has no stored transcript' in caplog.text
    row = brands.get_connection().execute(
        "SELECT correction_type, pattern_id FROM pattern_corrections WHERE episode_id = ?",
        (EPISODE,)).fetchone()
    assert (row['correction_type'], row['pattern_id']) == (
        'confirm' if kind == 'confirm' else 'boundary_adjustment', None)


def test_an_untimestamped_transcript_is_declined_with_a_log(app_client, brands, caplog):
    caplog.set_level('INFO')
    _seed(brands, HOST_LED, [_marker(4.0, 34.0)], with_segments=False)
    conn = brands.get_connection()
    conn.execute("UPDATE episode_details SET original_transcript_text = ?", (AD,))
    conn.commit()
    assert post_correction(app_client, _no_segments_body('confirm')).status_code == 200
    assert _own_patterns(brands) == []
    assert 'no timestamped text in the span' in caplog.text


def _socks(app_client, db, **extra):
    _seed(db, [timed_segment((SOCKS_AD, 0.0, 30.0))], [_marker(0.0, 30.0, sponsor='Zorblax')])
    return post_correction(app_client, {
        'type': 'confirm', 'original_ad': {'start': 0.0, 'end': 30.0, 'sponsor': 'Zorblax'},
        **extra})


def test_an_unbacked_new_brand_is_not_learned(app_client, brands):
    assert _socks(app_client, brands).status_code == 200
    assert _own_patterns(brands) == []


def test_the_reviewer_typed_sponsor_vouches_for_the_brand(app_client, brands):
    response = _socks(app_client, brands, sponsor='Zorblax')
    assert response.status_code == 200
    pattern, = _own_patterns(brands)
    assert pattern['sponsor'] == 'Zorblax'
    assert response.get_json()['pattern_id'] == pattern['id']


def test_a_confirmed_self_promo_keeps_its_category(app_client, brands):
    _seed(brands, HOST_LED, [_marker(4.0, 34.0, category='self_promo')])
    assert _confirm(app_client, 4.0, 34.0).status_code == 200
    pattern, = _own_patterns(brands)
    assert pattern['category'] == 'self_promo'


def _wordless(segments):
    return [{key: value for key, value in seg.items() if key != 'words'} for seg in segments]


@pytest.mark.parametrize('start, end', [(4.0, 34.0), (4.2, 33.8)])
def test_wordless_segments_learn_from_segment_text(app_client, brands, start, end, caplog):
    """Captions or a whisper API without word times: an edge segment is learned whole."""
    caplog.set_level('INFO')
    _seed(brands, _wordless(FRAMED), [_marker(4.0, 34.0)])
    body = {'type': 'confirm', 'original_ad': {'start': 4.0, 'end': 34.0, 'sponsor': 'Acme Tools'}}
    if (start, end) != (4.0, 34.0):
        body.update(adjusted_start=start, adjusted_end=end)
    assert post_correction(app_client, body).status_code == 200
    pattern, = _own_patterns(brands)
    assert pattern['text_template'] == AD
    assert (start != 4.0) == ('from segment-level text' in caplog.text)


def test_adjust_on_wordless_segments_learns_from_segment_text(app_client, brands):
    _seed(brands, _wordless(FRAMED), [_marker(0.0, 40.0)])
    response = post_correction(app_client, {
        'type': 'adjust', 'original_ad': {'start': 0.0, 'end': 40.0, 'sponsor': 'Acme Tools'},
        'adjusted_start': 4.2, 'adjusted_end': 33.8})
    assert response.status_code == 200
    pattern, = _own_patterns(brands)
    assert response.get_json()['pattern_id'] == pattern['id']
    assert pattern['text_template'] == AD


def test_thumbs_up_on_wordless_segments_learns_from_segment_text(app_client, brands):
    _seed(brands, _wordless(FRAMED), [_marker(4.0, 34.0)])
    response = app_client.put(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/rating',
                              json={'rating': 'up'}, headers=csrf(app_client))
    assert response.status_code == 200
    assert response.get_json()['confirmedMarkers'] == 1
    pattern, = _own_patterns(brands)
    assert pattern['text_template'] == AD


def test_learn_from_detections_drops_a_wordless_edge_segment(brands):
    """Automatic learning never learns a segment that sticks out of the span: here it is the only one."""
    from ad_detector import AdDetector
    detector = AdDetector(api_key='test-key')
    detector.db = brands
    detector.text_pattern_matcher = TextPatternMatcher(db=brands)
    ad = {'sponsor': 'Acme Tools', 'start': 4.2, 'end': 33.8, 'was_cut': True,
          'detection_stage': 'claude', 'confidence': 0.95}
    detector.learn_from_detections([ad], _wordless(FRAMED), podcast_id=SLUG, episode_id=EPISODE)
    assert _own_patterns(brands) == []


FIRST_READ, REST_OF_READ = AD.split(' Every', 1)
REST_OF_READ = 'Every' + REST_OF_READ
# Segments without word times: the first starts before the ad (host words), the second lies inside it.
EDGE_FIRST = {'start': 0.0, 'end': 14.0, 'text': f'{HOST_BEFORE} {FIRST_READ}'}
EDGE_SECOND = {'start': 14.0, 'end': 34.0, 'text': REST_OF_READ}


def _learn_automatically(brands, segments, start=4.0, end=34.0):
    return TextPatternMatcher(db=brands).create_patterns_from_ad(
        segments, start, end, sponsor='Acme Tools', podcast_id=SLUG, episode_id=EPISODE)


def test_automatic_learning_drops_a_wordless_first_segment_and_starts_at_the_first_kept_one(brands):
    pieces = _learn_automatically(brands, [EDGE_FIRST, EDGE_SECOND])
    pattern, = _own_patterns(brands)
    assert pattern['text_template'] == REST_OF_READ and HOST_BEFORE not in pattern['text_template']
    assert [(p['start'], p['end']) for p in pieces] == [(14.0, 34.0)]
    assert pattern['avg_duration'] == pytest.approx(20.0)


def test_automatic_learning_drops_a_wordless_last_segment_and_ends_at_the_last_kept_one(brands):
    tail = {'start': 24.0, 'end': 44.0, 'text': f'{FIRST_READ} {HOST_AFTER}'}
    head = {'start': 4.0, 'end': 24.0, 'text': REST_OF_READ}
    pieces = _learn_automatically(brands, [head, tail], 4.0, 34.0)
    assert [(p['start'], p['end']) for p in pieces] == [(4.0, 24.0)]
    assert HOST_AFTER not in _own_patterns(brands)[0]['text_template']


def test_automatic_learning_with_only_wordless_edge_segments_learns_nothing(brands):
    assert _learn_automatically(brands, [{'start': 0.0, 'end': 40.0, 'text': f'{HOST_BEFORE} {AD} {HOST_AFTER}'}]) == []
    assert _own_patterns(brands) == []


def test_automatic_learning_on_word_timed_segments_keeps_its_span(brands):
    pieces = _learn_automatically(brands, HOST_LED, 4.0, 34.0)
    assert [(p['start'], p['end']) for p in pieces] == [(4.0, 34.0)]
    assert _own_patterns(brands)[0]['text_template'] == AD


def _captured_spans(monkeypatch):
    spans = []
    import api.patterns as patterns_api

    def capture(db, slug, episode_id, pattern_id, start, end, **kwargs):
        spans.append((start, end))
        from audio_fingerprinter import FingerprintStoreResult
        return FingerprintStoreResult(False, 'fingerprint_failed')
    monkeypatch.setattr(patterns_api, 'store_pattern_audio', capture)
    return spans


def _assert_learned_whole_within(brands, spans, start, end):
    pattern, = _own_patterns(brands)
    assert pattern['text_template'] == f'{HOST_BEFORE} {AD}'
    assert pattern['avg_duration'] == pytest.approx(end - start)
    assert spans == [(start, end)]


def test_a_confirm_learns_the_wordless_edge_text_but_keeps_the_confirmed_times(app_client, brands, monkeypatch):
    spans = _captured_spans(monkeypatch)
    _seed(brands, [EDGE_FIRST, EDGE_SECOND], [_marker(4.0, 34.0)])
    assert _confirm(app_client, 4.0, 34.0).status_code == 200
    _assert_learned_whole_within(brands, spans, 4.0, 34.0)


def test_an_adjust_learns_the_wordless_edge_text_but_keeps_the_adjusted_times(app_client, brands, monkeypatch):
    spans = _captured_spans(monkeypatch)
    _seed(brands, [EDGE_FIRST, EDGE_SECOND], [_marker(0.0, 40.0)])
    response = post_correction(app_client, {
        'type': 'adjust', 'original_ad': {'start': 0.0, 'end': 40.0, 'sponsor': 'Acme Tools'},
        'adjusted_start': 4.0, 'adjusted_end': 34.0})
    assert response.status_code == 200
    _assert_learned_whole_within(brands, spans, 4.0, 34.0)


def test_a_thumbs_up_learns_the_wordless_edge_text_but_keeps_the_marker_times(app_client, brands, monkeypatch):
    import api.episodes.rating as rating
    jobs = []
    monkeypatch.setattr(rating, '_start_fingerprint_job', lambda slug, episode_id, pieces: jobs.extend(pieces))
    _seed(brands, [EDGE_FIRST, EDGE_SECOND], [_marker(4.0, 34.0)])
    response = app_client.put(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/rating',
                              json={'rating': 'up'}, headers=csrf(app_client))
    assert response.status_code == 200
    _assert_learned_whole_within(brands, [(j['start'], j['end']) for j in jobs], 4.0, 34.0)


def test_a_span_mixing_timed_and_wordless_segments_clips_only_the_timed_edge(app_client, brands):
    """The timed edge is clipped by word; the wordless edge segment is kept whole."""
    first, last = AD.rsplit(' Visit', 1)
    segments = [
        timed_segment((HOST_BEFORE, 0.0, 4.0), (first, 4.0, 24.0)),
        {'start': 24.0, 'end': 40.0, 'text': f'Visit{last} {HOST_AFTER}'},
    ]
    _seed(brands, segments, [_marker(4.0, 34.0)])
    assert _confirm(app_client, 4.0, 34.0).status_code == 200
    pattern, = _own_patterns(brands)
    assert HOST_BEFORE not in pattern['text_template']
    assert pattern['text_template'].startswith('Acme Tools keeps')
    assert HOST_AFTER in pattern['text_template']


def test_adjusting_a_merged_marker_to_one_read_learns_that_read(app_client, brands):
    segments = [timed_segment((AD, 10.0, 40.0)), timed_segment((SECOND_AD, 40.0, 70.0))]
    _seed(brands, segments, [_marker(10.0, 70.0, merged_distinct_ads=True, merged_member_spans=[
        {'start': 10.0, 'end': 40.0, 'sponsor': 'Acme Tools'},
        {'start': 40.0, 'end': 70.0, 'sponsor': 'Beta Corp'}])])
    response = post_correction(app_client, {
        'type': 'adjust', 'original_ad': {'start': 10.0, 'end': 70.0, 'sponsor': 'Acme Tools'},
        'adjusted_start': 10.0, 'adjusted_end': 40.0})
    assert response.status_code == 200
    pattern, = _own_patterns(brands)
    assert pattern['sponsor'] == 'Acme Tools'
    assert response.get_json()['pattern_id'] == pattern['id']


def test_confirming_a_coalesced_merge_with_one_recorded_read_learns_nothing(app_client, brands):
    """Two touching reads folded with one left unlabeled: one recorded member, flag set.
    The whole-marker confirm must keep the flag and decline, as the pipeline does."""
    marker = _marker(10.0, 40.0, detection_stage='claude')
    note_fold(marker, {'start': 40.0, 'end': 70.0, 'confidence': 0.9, 'detection_stage': 'claude',
                       'reason': 'ad read'})
    marker['end'] = 70.0
    assert marker['merged_distinct_ads'] and len(recorded_member_spans(marker)) < 2
    _seed(brands, [timed_segment((AD, 10.0, 40.0)), timed_segment((SOCKS_AD, 40.0, 70.0))], [marker])
    response = _confirm(app_client, 10.0, 70.0)
    assert response.status_code == 200
    assert response.get_json()['pattern_id'] is None
    assert _own_patterns(brands) == []


def test_a_confirm_does_not_bring_back_a_disabled_pattern(app_client, brands):
    """The pattern is disabled; confirming its read again must not add an active copy."""
    _seed(brands, FRAMED, [_marker(4.0, 34.0)])
    assert _confirm(app_client, 4.0, 34.0).status_code == 200
    pattern, = _own_patterns(brands)
    brands.update_ad_pattern(pattern['id'], is_active=0)

    response = _confirm(app_client, 4.0, 34.0)

    assert response.status_code == 200
    assert response.get_json()['pattern_id'] is None
    again, = _own_patterns(brands)
    assert (again['id'], again['is_active']) == (pattern['id'], 0)


def test_without_segments_a_marker_of_merged_distinct_ads_is_not_learned_as_one_read(app_client, brands, caplog):
    caplog.set_level('INFO')
    _seed(brands, FRAMED, [_marker(4.0, 34.0, merged_distinct_ads=True, merged_member_spans=[
        {'start': 4.0, 'end': 19.0, 'sponsor': 'Acme Tools'},
        {'start': 19.0, 'end': 34.0, 'sponsor': 'Acme Tools'}])], with_segments=False)
    assert post_correction(app_client, _no_segments_body('confirm')).status_code == 200
    assert _own_patterns(brands) == []
    assert 'merged ads have no reliable divider' in caplog.text


def test_without_segments_a_marker_bundling_two_reads_is_not_learned_as_one_read(app_client, brands, caplog):
    caplog.set_level('INFO')
    _seed(brands, FRAMED, [_marker(4.0, 34.0, merged_member_spans=[
        {'start': 4.0, 'end': 19.0, 'sponsor': 'Acme Tools', 'category': 'sponsor'},
        {'start': 19.0, 'end': 34.0, 'sponsor': 'Beta Corp', 'category': 'sponsor'}])], with_segments=False)
    assert post_correction(app_client, _no_segments_body('confirm')).status_code == 200
    assert _own_patterns(brands) == []
    assert 'cannot be divided without timing' in caplog.text


def test_without_segments_a_plain_marker_is_still_learned_as_one_read(app_client, brands):
    _seed(brands, FRAMED, [_marker(4.0, 34.0)], with_segments=False)
    assert post_correction(app_client, _no_segments_body('confirm')).status_code == 200
    assert len(_own_patterns(brands)) == 1


def test_confirmed_split_pieces_stay_inside_the_span_with_a_wordless_edge_segment(brands):
    first = {'start': 0.0, 'end': 14.0, 'text': f'{HOST_BEFORE} {AD[:80]}'}
    middle = {'start': 14.0, 'end': 24.0, 'text': AD[80:]}
    last = {'start': 24.0, 'end': 54.0, 'text': f'{SECOND_AD} {HOST_AFTER}'}
    marker = {'start': 4.0, 'end': 44.0, 'sponsor': 'Acme Tools', 'merged_distinct_ads': True,
              'merged_member_spans': [{'start': 4.0, 'end': 24.0, 'sponsor': 'Acme Tools'},
                                      {'start': 24.0, 'end': 44.0, 'sponsor': 'Beta Corp'}]}
    pieces = TextPatternMatcher(db=brands).create_patterns_from_ad(
        [first, middle, last], 4.0, 44.0, sponsor='Acme Tools', podcast_id=SLUG, episode_id=EPISODE,
        ad=marker, user_confirmed=True)
    assert len(pieces) == 2
    assert all(4.0 <= piece['start'] < piece['end'] <= 44.0 for piece in pieces)
    assert pieces[-1]['end'] == 44.0


DEAD_PATTERN_ID = 987654


def _correction_pattern_ids(db):
    rows = db.get_connection().execute(
        "SELECT pattern_id FROM pattern_corrections WHERE episode_id = ?", (EPISODE,)).fetchall()
    return [row['pattern_id'] for row in rows]


def _assert_dead_id_dropped(brands, response, caplog):
    assert response.status_code == 200
    assert DEAD_PATTERN_ID not in _correction_pattern_ids(brands)
    assert f'pattern {DEAD_PATTERN_ID} no longer exists' in caplog.text
    assert 'FOREIGN KEY' not in caplog.text


# (type, segments, marker bounds, extra body, whether the span is learned as a new pattern)
DELETED_PATTERN_CASES = [
    pytest.param('confirm', HOST_LED, (4.0, 34.0), {}, True, id='confirm'),
    pytest.param('adjust', FRAMED, (0.0, 40.0), {'adjusted_start': 4.0, 'adjusted_end': 34.0}, True, id='adjust'),
    pytest.param('reject', HOST_LED, (4.0, 34.0), {}, False, id='reject'),
]


@pytest.mark.parametrize('kind, segments, bounds, extra, learns', DELETED_PATTERN_CASES)
def test_correction_of_a_deleted_pattern_marker_drops_the_dead_id(
        app_client, brands, fp_original, stub_fingerprinting, caplog, kind, segments, bounds, extra, learns):
    caplog.set_level('INFO')
    start, end = bounds
    _seed(brands, segments, [_marker(start, end, pattern_id=DEAD_PATTERN_ID)])
    response = post_correction(app_client, {
        'type': kind,
        'original_ad': {'start': start, 'end': end, 'sponsor': 'Acme Tools', 'pattern_id': DEAD_PATTERN_ID},
        **extra})
    _assert_dead_id_dropped(brands, response, caplog)
    assert len(_correction_pattern_ids(brands)) == 1
    if learns:
        pattern, = _own_patterns(brands)
        assert response.get_json()['pattern_id'] == pattern['id']
        assert brands.get_audio_fingerprint(pattern['id']) is not None
    else:
        assert _correction_pattern_ids(brands) == [None]
        assert not _own_patterns(brands)


def test_thumbs_up_on_a_deleted_pattern_marker_learns_from_the_span(app_client, brands, caplog):
    caplog.set_level('INFO')
    _seed(brands, HOST_LED, [_marker(4.0, 34.0, pattern_id=DEAD_PATTERN_ID)])
    response = app_client.put(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/rating',
                              json={'rating': 'up'}, headers=csrf(app_client))
    _assert_dead_id_dropped(brands, response, caplog)
    assert _own_patterns(brands)
