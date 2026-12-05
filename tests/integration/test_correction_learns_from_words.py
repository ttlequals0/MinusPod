"""Confirm and adjust learn a new pattern only from the word-timed original segments, like the pipeline."""
import pytest

from tests.integration.fingerprint_helpers import (  # noqa: E402
    EPISODE, SLUG, post_correction, seed_timed_transcript,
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


@pytest.mark.parametrize('kind', ['confirm', 'adjust'])
def test_without_original_segments_nothing_is_learned_but_the_correction_is_recorded(
        app_client, brands, kind):
    _seed(brands, HOST_LED, [_marker(4.0, 34.0)], with_segments=False)
    body = {'type': kind, 'original_ad': {'start': 4.0, 'end': 34.0, 'sponsor': 'Acme Tools'}}
    if kind == 'adjust':
        body.update(adjusted_start=4.0, adjusted_end=33.0)
    response = post_correction(app_client, body)
    assert response.status_code == 200
    assert response.get_json()['pattern_id'] is None
    assert _own_patterns(brands) == []
    row = brands.get_connection().execute(
        "SELECT correction_type, pattern_id FROM pattern_corrections WHERE episode_id = ?",
        (EPISODE,)).fetchone()
    assert (row['correction_type'], row['pattern_id']) == (
        'confirm' if kind == 'confirm' else 'boundary_adjustment', None)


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


@pytest.mark.parametrize('start, end, learned', [(4.0, 34.0, True), (4.2, 33.8, False)])
def test_wordless_segments_learn_only_a_span_on_segment_edges(app_client, brands, start, end, learned):
    """Captions or a whisper API without word times: an edge segment cannot be clipped by word."""
    _seed(brands, _wordless(FRAMED), [_marker(4.0, 34.0)])
    body = {'type': 'confirm', 'original_ad': {'start': 4.0, 'end': 34.0, 'sponsor': 'Acme Tools'}}
    if (start, end) != (4.0, 34.0):
        body.update(adjusted_start=start, adjusted_end=end)
    assert post_correction(app_client, body).status_code == 200
    patterns = _own_patterns(brands)
    assert bool(patterns) is learned
    if learned:
        assert patterns[0]['text_template'] == AD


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


def test_confirm_never_calls_the_model_with_review_at_birth_on(app_client, brands, monkeypatch):
    """Review at birth is pipeline-only: a confirm learns as before, with no model call in the request."""
    import pattern_cleanup

    calls = []
    monkeypatch.setattr(pattern_cleanup, 'call_llm', lambda **kwargs: calls.append(kwargs) or (None, None))
    brands.set_setting('pattern_review_at_birth_enabled', 'true', is_default=False)
    try:
        _seed(brands, HOST_LED, [_marker(4.0, 34.0)])
        response = _confirm(app_client, 4.0, 34.0)
    finally:
        brands.clear_setting('pattern_review_at_birth_enabled')
    assert response.status_code == 200
    pattern, = _own_patterns(brands)
    assert pattern['text_template'].startswith('Acme Tools keeps')
    assert calls == []
