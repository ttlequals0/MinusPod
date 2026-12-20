"""Integration tests for GET /api/v1/detections."""
import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='detections-api-test-'))

from api import get_database


def _csrf(app_client):
    with app_client.session_transaction() as sess:
        sess['authenticated'] = True
    app_client.get('/api/v1/auth/status')
    cookie = app_client.get_cookie('minuspod_csrf')
    return {'X-CSRF-Token': cookie.value} if cookie else {}


@pytest.fixture
def seeded_detections(app_client):
    db = get_database()
    slug = 'detections-feed'
    db.create_podcast(slug, 'https://example.com/feed.xml',
                      title='Detections Test Feed')
    markers = [
        {'start': 10.0, 'end': 40.0, 'confidence': 0.9, 'sponsor': 'Acme',
         'reason': 'sponsor read'},
        {'start': 100.0, 'end': 130.0, 'confidence': 0.4, 'was_cut': False,
         'validation': {'decision': 'REJECT'}},
        {'start': 200.0, 'end': 230.0, 'confidence': 0.6,
         'held_for_review': True, 'was_cut': False},
    ]
    db.upsert_episode(slug, 'det-ep-1',
                      original_url='https://example.com/e1.mp3',
                      title='Episode One', status='processed',
                      original_duration=3600.0)
    db.save_episode_details(slug, 'det-ep-1', ad_markers=markers)
    yield {'slug': slug, 'db': db}
    db.delete_podcast(slug)


def test_default_returns_needs_review_only(app_client, seeded_detections):
    _csrf(app_client)
    body = app_client.get('/api/v1/detections').get_json()
    starts = sorted(d['start'] for d in body['detections'])
    assert starts == [200.0]
    assert body['total'] == 1
    assert body['page'] == 1
    assert body['totalPages'] == 1
    for d in body['detections']:
        assert d['processedUrl'] == f"/api/v1/feeds/{d['feedSlug']}/episodes/{d['episodeId']}/processed.mp3"
        assert 'processedVersion' not in d
    assert body['counts'] == {
        'total': 3, 'needsReview': 1, 'pending': 1, 'rejected': 1,
        'accepted': 1, 'confirmed': 0, 'dismissed': 0,
        'pendingByHoldReason': {},
    }


def test_unresolved_rejected_is_not_needs_review(app_client, seeded_detections):
    _csrf(app_client)
    review = app_client.get('/api/v1/detections?status=needs_review').get_json()
    assert [d['start'] for d in review['detections']] == [200.0]
    assert review['counts']['needsReview'] == 1
    rejected = app_client.get('/api/v1/detections?status=rejected').get_json()
    assert [d['start'] for d in rejected['detections']] == [100.0]


def test_status_all_includes_accepted(app_client, seeded_detections):
    _csrf(app_client)
    body = app_client.get('/api/v1/detections?status=all').get_json()
    assert body['total'] == 3


def test_feed_filter_and_search(app_client, seeded_detections):
    _csrf(app_client)
    slug = seeded_detections['slug']
    body = app_client.get(
        f'/api/v1/detections?status=all&feed={slug}&q=acme').get_json()
    assert body['total'] == 1
    assert body['detections'][0]['sponsor'] == 'Acme'


def test_sort_confidence_asc(app_client, seeded_detections):
    _csrf(app_client)
    body = app_client.get(
        '/api/v1/detections?status=all&sort=confidence&order=asc').get_json()
    confidences = [d['confidence'] for d in body['detections']]
    assert confidences == sorted(confidences)


def test_pagination_limits(app_client, seeded_detections):
    _csrf(app_client)
    body = app_client.get('/api/v1/detections?status=all&limit=2').get_json()
    assert len(body['detections']) == 2
    assert body['totalPages'] == 2
    page2 = app_client.get(
        '/api/v1/detections?status=all&limit=2&page=2').get_json()
    assert len(page2['detections']) == 1


@pytest.mark.parametrize('query', [
    'status=bogus', 'sort=bogus', 'order=sideways', 'reviewer=bogus',
    'holdReason=bogus',
])
def test_invalid_params_return_400(app_client, seeded_detections, query):
    _csrf(app_client)
    r = app_client.get(f'/api/v1/detections?{query}')
    assert r.status_code == 400


def test_reviewer_filter_narrows_rows_and_cut_summary(app_client, seeded_detections):
    _csrf(app_client)
    db = seeded_detections['db']
    slug = seeded_detections['slug']
    db.save_episode_details(slug, 'det-ep-1', ad_markers=[
        {'start': 10.0, 'end': 40.0, 'confidence': 0.9, 'sponsor': 'Acme',
         'reviewer_verdict': 'adjust', 'reviewer_original_start': 8.0,
         'reviewer_original_end': 41.0},
        {'start': 100.0, 'end': 130.0, 'confidence': 0.8, 'sponsor': 'Bolt',
         'reviewer_verdict': 'confirmed'},
    ])
    body = app_client.get(
        '/api/v1/detections?status=all&reviewer=adjusted').get_json()
    assert body['total'] == 1
    assert body['cutSummary']['count'] == 1
    d = body['detections'][0]
    assert d['reviewerVerdict'] == 'adjust'
    assert d['reviewerOriginalStart'] == 8.0
    assert d['reviewerOriginalEnd'] == 41.0
    body = app_client.get(
        '/api/v1/detections?status=all&reviewer=unadjusted').get_json()
    assert [d['start'] for d in body['detections']] == [100.0]
    assert body['detections'][0]['reviewerOriginalStart'] is None


def test_hold_reason_filter_and_counts(app_client, seeded_detections):
    _csrf(app_client)
    db = seeded_detections['db']
    slug = seeded_detections['slug']
    db.save_episode_details(slug, 'det-ep-1', ad_markers=[
        {'start': 10.0, 'end': 40.0, 'held_for_review': True, 'was_cut': False,
         'hold_reason': 'max_duration'},
        {'start': 100.0, 'end': 130.0, 'held_for_review': True, 'was_cut': False,
         'hold_reason': 'verification_miss'},
        {'start': 200.0, 'end': 230.0, 'held_for_review': True, 'was_cut': False,
         'hold_reason': 'verification_miss'},
        {'start': 300.0, 'end': 330.0, 'held_for_review': True, 'was_cut': True,
         'hold_reason': 'max_duration'},
        {'start': 400.0, 'end': 430.0, 'held_for_review': True, 'was_cut': False,
         'hold_reason': 'max_duration', 'action_applied': 'keep'},
    ])
    body = app_client.get(
        '/api/v1/detections?holdReason=verification_miss').get_json()
    assert [d['start'] for d in body['detections']] == [200.0, 100.0]
    assert all(d['holdReason'] == 'verification_miss' for d in body['detections'])
    assert body['counts']['pendingByHoldReason'] == {
        'max_duration': 1, 'verification_miss': 2,
    }
    body = app_client.get(
        '/api/v1/detections?holdReason=max_duration').get_json()
    assert [d['start'] for d in body['detections']] == [10.0]
    # Counts follow the status filter so each chip matches the rows it would show.
    for query, expected in (
            ('status=pending', {'max_duration': 2, 'verification_miss': 2}),
            ('status=all', {'max_duration': 2, 'verification_miss': 2}),
            ('status=accepted', {}),
            ('q=nomatch', {'max_duration': 1, 'verification_miss': 2})):
        counts = app_client.get(f'/api/v1/detections?{query}').get_json()['counts']
        assert counts['pendingByHoldReason'] == expected
    body = app_client.get(
        '/api/v1/detections?status=pending&holdReason=max_duration').get_json()
    assert body['total'] == body['counts']['pendingByHoldReason']['max_duration']
    other = 'example-other'
    db.create_podcast(other, 'https://example.com/other.xml', title='Other Feed')
    try:
        db.upsert_episode(other, 'det-ep-2', original_url='https://example.com/e2.mp3',
                          title='Episode Two', status='processed')
        db.save_episode_details(other, 'det-ep-2', ad_markers=[
            {'start': 5.0, 'end': 35.0, 'held_for_review': True, 'was_cut': False,
             'hold_reason': 'max_duration'}])
        counts = app_client.get('/api/v1/detections').get_json()['counts']
        assert counts['pendingByHoldReason'] == {'max_duration': 2, 'verification_miss': 2}
        counts = app_client.get(f'/api/v1/detections?feed={slug}').get_json()['counts']
        assert counts['pendingByHoldReason'] == {'max_duration': 1, 'verification_miss': 2}
        counts = app_client.get(f'/api/v1/detections?feed={other}').get_json()['counts']
        assert counts['pendingByHoldReason'] == {'max_duration': 1}
    finally:
        db.delete_podcast(other)


def test_resolved_detection_leaves_needs_review(app_client, seeded_detections):
    _csrf(app_client)
    db = seeded_detections['db']
    podcast_id = db.get_podcast_by_slug(seeded_detections['slug'])['id']
    db.create_pattern_correction(
        correction_type='false_positive', pattern_id=None,
        episode_id='det-ep-1', original_bounds={'start': 100.0, 'end': 130.0},
        podcast_id=podcast_id)
    body = app_client.get('/api/v1/detections').get_json()
    starts = [d['start'] for d in body['detections']]
    assert starts == [200.0]
    resolved = app_client.get('/api/v1/detections?status=rejected').get_json()
    assert resolved['detections'][0]['resolution'] == 'dismissed'


@pytest.fixture
def seeded_categories(app_client):
    """Two cut detections with categories plus one uncategorised, so the
    category filter and the cut summary have something to separate."""
    db = get_database()
    slug = 'category-feed'
    db.create_podcast(slug, 'https://example.com/cat.xml', title='Category Feed')
    markers = [
        {'start': 10.0, 'end': 40.0, 'confidence': 0.9, 'sponsor': 'Acme',
         'category': 'sponsor', 'action_applied': 'remove'},
        {'start': 60.0, 'end': 100.0, 'confidence': 0.8, 'sponsor': 'Acme',
         'category': 'cross_promo', 'action_applied': 'remove'},
        {'start': 150.0, 'end': 170.0, 'confidence': 0.7},
        {'start': 300.0, 'end': 330.0, 'confidence': 0.4, 'was_cut': False,
         'category': 'sponsor', 'validation': {'decision': 'REJECT'}},
    ]
    db.upsert_episode(slug, 'cat-ep-1',
                      original_url='https://example.com/c1.mp3',
                      title='Episode One', status='processed')
    db.save_episode_details(slug, 'cat-ep-1', ad_markers=markers)
    yield {'slug': slug, 'db': db}
    db.delete_podcast(slug)


def test_rows_carry_category_and_action(app_client, seeded_categories):
    _csrf(app_client)
    body = app_client.get('/api/v1/detections?status=all').get_json()
    by_start = {d['start']: d for d in body['detections']}
    assert by_start[10.0]['category'] == 'sponsor'
    assert by_start[10.0]['actionApplied'] == 'remove'
    assert by_start[150.0]['category'] is None


def test_category_filter_narrows_rows(app_client, seeded_categories):
    _csrf(app_client)
    body = app_client.get(
        '/api/v1/detections?status=all&category=cross_promo').get_json()
    assert [d['start'] for d in body['detections']] == [60.0]


def test_category_none_matches_uncategorised(app_client, seeded_categories):
    _csrf(app_client)
    body = app_client.get('/api/v1/detections?status=all&category=none').get_json()
    assert [d['start'] for d in body['detections']] == [150.0]


def test_invalid_category_is_rejected(app_client, seeded_categories):
    _csrf(app_client)
    resp = app_client.get('/api/v1/detections?category=banana')
    assert resp.status_code == 400


def test_cut_summary_counts_only_cut_detections(app_client, seeded_categories):
    _csrf(app_client)
    body = app_client.get('/api/v1/detections?status=all').get_json()
    cut = body['cutSummary']
    # The REJECT marker was not cut and must not appear in any total.
    assert cut['count'] == 3
    assert cut['durationSeconds'] == 90.0
    assert cut['byCategory']['sponsor'] == 1
    assert cut['byCategory']['cross_promo'] == 1
    assert cut['byCategory']['none'] == 1
    assert cut['distinctSponsors'] == 1
    assert cut['distinctPodcasts'] == 1


def test_cut_summary_survives_the_category_filter(app_client, seeded_categories):
    """Filtering to one category must not collapse the breakdown, or the header
    could never show the mix it exists to show."""
    _csrf(app_client)
    body = app_client.get(
        '/api/v1/detections?status=all&category=sponsor').get_json()
    # Both sponsor markers, cut and rejected: category is orthogonal to status.
    assert sorted(d['start'] for d in body['detections']) == [10.0, 300.0]
    assert body['cutSummary']['byCategory']['cross_promo'] == 1
    assert body['cutSummary']['count'] == 3


def test_detections_carry_the_episode_duration(app_client, seeded_detections):
    """The waveform editor slices its window against this; without it the
    editor assumes a short default and opens on the wrong part of the
    episode at max zoom."""
    _csrf(app_client)
    body = app_client.get('/api/v1/detections?status=all').get_json()
    assert body['detections']
    assert all(d['episodeDuration'] == 3600.0 for d in body['detections'])


def test_action_applied_refreshes_against_the_feed_s_current_override(app_client):
    """A marker stamped 'mark' on an earlier run reports actionApplied
    'keep' once the feed's current sponsor action is Keep, without a
    recut; a held marker is not touched by the same switch."""
    _csrf(app_client)
    db = get_database()
    slug = 'detections-refresh-feed'
    db.create_podcast(slug, 'https://example.com/refresh.xml',
                      title='Detections Refresh Feed')
    try:
        db.update_podcast(slug, segment_category_actions='{"sponsor": "keep"}')
        db.upsert_episode(slug, 'det-refresh-1',
                          original_url='https://example.com/r1.mp3',
                          title='Refresh Episode', status='processed')
        db.save_episode_details(slug, 'det-refresh-1', ad_markers=[
            {'start': 10.0, 'end': 40.0, 'confidence': 0.9, 'was_cut': False,
             'action_applied': 'mark', 'category': 'sponsor'},
            {'start': 100.0, 'end': 130.0, 'confidence': 0.5, 'was_cut': False,
             'held_for_review': True, 'category': 'sponsor'},
        ])
        body = app_client.get(f'/api/v1/detections?status=all&feed={slug}').get_json()
        by_start = {d['start']: d['actionApplied'] for d in body['detections']}
        assert by_start == {10.0: 'keep', 100.0: None}
    finally:
        db.delete_podcast(slug)


def test_processed_url_never_carries_the_feed_key(app_client, seeded_detections):
    from main_app import db as app_db
    key = 'd' * 64
    app_db.set_setting('feed_auth_enabled', 'true', is_default=False)
    app_db.set_setting('feed_auth_key', key, is_default=False)
    try:
        _csrf(app_client)
        body = app_client.get('/api/v1/detections?status=all').get_json()
        assert body['detections']
        for d in body['detections']:
            assert key not in d['processedUrl'] and '?key=' not in d['processedUrl']
    finally:
        app_db.set_setting('feed_auth_enabled', 'false', is_default=False)
        app_db.set_setting('feed_auth_key', '', is_default=False)
