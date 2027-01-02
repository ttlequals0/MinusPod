"""Approving a held marker sets approved=True server-side (issue #509); it stays pending until a recut,
and tolerance matching (like the reject path) keeps the apply-bar count stable across reloads and float drift."""
import json
import logging
import os
import tempfile
from unittest.mock import MagicMock

os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='confirm_held_test_'))
os.environ.setdefault('SECRET_KEY', 'test-secret')

from ad_validator import user_trimmed_keep_ranges
from api.patterns import _handle_confirm_correction
import main_app.processing as processing
from main_app.pipeline import verify
from tests.unit.pass2_test_utils import _user_corrections


def _seed(temp_db, markers, slug='confirm-test', episode_id='abcdef012345'):
    temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Confirm Test')
    temp_db.upsert_episode(slug=slug, episode_id=episode_id,
                           original_url='https://example.com/ep.mp3',
                           title='Test Episode', original_duration=3600.0)
    held_count = sum(1 for m in markers
                     if m.get('held_for_review') and not m.get('was_cut'))
    temp_db.save_episode_details(slug, episode_id, ad_markers=markers,
                                 pending_review_count=held_count)
    return slug, episode_id


def _held(start, end):
    return {'start': start, 'end': end, 'confidence': 0.95,
            'reason': 'sponsor read', 'was_cut': False,
            'held_for_review': True, 'hold_reason': 'max_duration',
            'validation': {'decision': 'REVIEW', 'adjusted_confidence': 0.95}}


def _markers(temp_db, slug, episode_id):
    ep = temp_db.get_episode(slug, episode_id)
    return json.loads(ep['ad_markers_json']), ep.get('pending_review_count', 0)


def _confirm(temp_db, slug, eid, start, end):
    from main_app import app
    with app.test_request_context():
        _handle_confirm_correction(
            temp_db, MagicMock(), slug, eid,
            {'start': start, 'end': end}, {},
        )


def test_confirm_marks_matching_held_marker_approved(temp_db):
    markers = [_held(100.0, 200.0), _held(300.0, 400.0)]
    slug, eid = _seed(temp_db, markers)

    _confirm(temp_db, slug, eid, 100.0, 200.0)

    saved, count = _markers(temp_db, slug, eid)
    approved = [m for m in saved if m.get('approved')]
    assert len(approved) == 1
    assert approved[0]['start'] == 100.0
    # Still pending until a recut applies it.
    assert approved[0]['held_for_review'] is True
    assert approved[0]['was_cut'] is False
    assert count == 2, "approval does not resolve the marker; count unchanged"


def test_confirm_timing_log_names_the_remainder(temp_db, caplog):
    slug, eid = _seed(temp_db, [_held(100.0, 200.0)])
    with caplog.at_level(logging.DEBUG, logger='podcast.api'):
        _confirm(temp_db, slug, eid, 100.0, 200.0)
    line = next(r.getMessage() for r in caplog.records if 'Confirm correction:' in r.getMessage())
    assert 'store_audio=' in line and 'other=' in line and 'total=' in line


def test_confirm_matches_with_tolerance(temp_db):
    markers = [_held(100.0, 200.0)]
    slug, eid = _seed(temp_db, markers)

    _confirm(temp_db, slug, eid, 100.3, 199.8)

    saved, _ = _markers(temp_db, slug, eid)
    assert saved[0].get('approved') is True


def test_confirm_without_held_match_changes_nothing(temp_db):
    markers = [_held(100.0, 200.0)]
    slug, eid = _seed(temp_db, markers)

    _confirm(temp_db, slug, eid, 900.0, 950.0)

    saved, count = _markers(temp_db, slug, eid)
    assert 'approved' not in saved[0]
    assert count == 1


def _confirm_trimmed(temp_db, slug, eid, start, end, adj_start, adj_end):
    from main_app import app
    with app.test_request_context():
        _handle_confirm_correction(
            temp_db, MagicMock(), slug, eid,
            {'start': start, 'end': end},
            {'adjusted_start': adj_start, 'adjusted_end': adj_end},
        )


def test_confirm_trimmed_moves_marker_bounds_and_approves(temp_db):
    # Approving the reviewer's proposed trim: marker bounds move to the
    # trimmed span (recut then cuts only the ad portion), original bounds
    # kept for audit, marker approved but still pending until recut.
    markers = [_held(100.0, 200.0)]
    slug, eid = _seed(temp_db, markers)

    _confirm_trimmed(temp_db, slug, eid, 100.0, 200.0, 130.0, 200.0)

    saved, count = _markers(temp_db, slug, eid)
    m = saved[0]
    assert m['approved'] is True
    assert m['start'] == 130.0 and m['end'] == 200.0
    assert m['reviewer_original_start'] == 100.0
    assert m['reviewer_original_end'] == 200.0
    assert m['reviewer_moved'] is False
    assert m['held_for_review'] is True
    assert m['was_cut'] is False
    assert count == 1

    # The stored correction row carries the trimmed bounds for audit.
    row = temp_db.get_connection().execute(
        "SELECT corrected_bounds FROM pattern_corrections WHERE episode_id = ?",
        (eid,),
    ).fetchone()
    cb = json.loads(row['corrected_bounds'])
    assert cb == {'start': 130.0, 'end': 200.0}

    # And the validator-facing accessor exposes it as confirmed_span so a
    # later reprocess clamps a re-detected wider span to the approved trim.
    podcast_id = temp_db.get_podcast_by_slug(slug)['id']
    corrections = temp_db.get_confirmed_corrections(podcast_id, eid)
    assert corrections[0]['start'] == 100.0 and corrections[0]['end'] == 200.0
    assert corrections[0]['confirmed_span'] == {'start': 130.0, 'end': 200.0}


def test_confirm_trimmed_narrows_the_merge_records(temp_db):
    # The approved span is narrower than the one those records describe.
    marker = dict(_held(100.0, 200.0), merged_distinct_ads=True,
                  merged_protected_start=100.0, merged_protected_end=200.0,
                  merged_member_spans=[
                      {'start': 100.0, 'end': 120.0, 'stage': 'claude'},
                      {'start': 130.0, 'end': 200.0, 'stage': 'claude'}])
    slug, eid = _seed(temp_db, [marker])

    _confirm_trimmed(temp_db, slug, eid, 100.0, 200.0, 130.0, 200.0)

    saved, _ = _markers(temp_db, slug, eid)
    m = saved[0]
    assert (m['start'], m['end']) == (130.0, 200.0)
    assert m['merged_member_spans'] == [
        {'start': 130.0, 'end': 200.0, 'stage': 'claude'}]
    assert m['merged_protected_start'] == 130.0


def test_newer_boundary_adjustment_overrides_older_trimmed_confirm(temp_db):
    episode_id = 'correction-order-test'
    temp_db.create_podcast('correction-order', 'https://example.com/feed.xml', 'Test')
    podcast_id = temp_db.get_podcast_by_slug('correction-order')['id']
    temp_db.create_pattern_correction(
        correction_type='confirm', episode_id=episode_id,
        original_bounds={'start': 100.0, 'end': 200.0},
        corrected_bounds={'start': 120.0, 'end': 180.0},
        podcast_id=podcast_id,
    )
    temp_db.create_pattern_correction(
        correction_type='boundary_adjustment', episode_id=episode_id,
        original_bounds={'start': 120.0, 'end': 180.0},
        corrected_bounds={'start': 125.0, 'end': 175.0},
        podcast_id=podcast_id,
    )

    corrections = temp_db.get_confirmed_corrections(podcast_id, episode_id)

    assert corrections == [
        {
            'start': 120.0,
            'end': 180.0,
            'confirmed_span': {'start': 125.0, 'end': 175.0},
            'id': 2,
            'correction_type': 'boundary_adjustment',
        },
        {
            'start': 100.0,
            'end': 200.0,
            'confirmed_span': {'start': 120.0, 'end': 180.0},
            'id': 1,
            'correction_type': 'confirm',
        },
    ]


def test_confirm_without_trim_keeps_marker_bounds(temp_db):
    markers = [_held(100.0, 200.0)]
    slug, eid = _seed(temp_db, markers)

    _confirm(temp_db, slug, eid, 100.0, 200.0)

    saved, _ = _markers(temp_db, slug, eid)
    m = saved[0]
    assert m['approved'] is True
    assert m['start'] == 100.0 and m['end'] == 200.0
    assert 'reviewer_original_start' not in m
    assert m['reviewer_moved'] is False


def test_corrections_are_scoped_when_episode_ids_collide(temp_db):
    shared_id = 'shared-episode-id'
    for slug in ('scope-a', 'scope-b'):
        temp_db.create_podcast(
            slug, f'https://example.com/{slug}.xml', slug)
        temp_db.upsert_episode(
            slug, shared_id, original_url=f'https://example.com/{slug}.mp3')
    podcast_a = temp_db.get_podcast_by_slug('scope-a')['id']
    podcast_b = temp_db.get_podcast_by_slug('scope-b')['id']
    temp_db.create_pattern_correction(
        correction_type='false_positive', podcast_id=podcast_a,
        episode_id=shared_id, original_bounds={'start': 10, 'end': 20})
    temp_db.create_pattern_correction(
        correction_type='false_positive', podcast_id=podcast_b,
        episode_id=shared_id, original_bounds={'start': 30, 'end': 40})
    temp_db.create_pattern_correction(
        correction_type='confirm', podcast_id=podcast_a,
        episode_id=shared_id, original_bounds={'start': 50, 'end': 60})
    temp_db.create_pattern_correction(
        correction_type='confirm', podcast_id=podcast_b,
        episode_id=shared_id, original_bounds={'start': 70, 'end': 80})

    assert [(c['start'], c['end']) for c in temp_db.get_false_positive_corrections(
        podcast_a, shared_id)] == [(10, 20)]
    assert [(c['start'], c['end']) for c in temp_db.get_false_positive_corrections(
        podcast_b, shared_id)] == [(30, 40)]
    assert temp_db.get_confirmed_corrections(
        podcast_a, shared_id)[0]['start'] == 50
    assert temp_db.get_confirmed_corrections(
        podcast_b, shared_id)[0]['start'] == 70

    prior_a = temp_db.get_podcast_corrections_for_prior('scope-a', [shared_id])
    prior_b = temp_db.get_podcast_corrections_for_prior('scope-b', [shared_id])
    assert {row['start'] for row in prior_a} == {10, 50}
    assert {row['start'] for row in prior_b} == {30, 70}


def _confirm_raw(temp_db, slug, eid, original, data):
    from main_app import app
    with app.test_request_context():
        return _handle_confirm_correction(
            temp_db, MagicMock(), slug, eid, original, data,
        )


def _status(resp):
    # _handle_confirm_correction returns a Flask response (or (resp, code)).
    if isinstance(resp, tuple):
        return resp[1]
    return resp.status_code


class TestTrimmedConfirmValidation:
    def test_one_sided_trim_is_rejected(self, temp_db):
        markers = [_held(100.0, 200.0)]
        slug, eid = _seed(temp_db, markers)
        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 100.0, 'end': 200.0},
                            {'adjusted_start': 130.0})
        assert _status(resp) == 400
        saved, _ = _markers(temp_db, slug, eid)
        assert 'approved' not in saved[0]

    def test_inverted_trim_is_rejected(self, temp_db):
        markers = [_held(100.0, 200.0)]
        slug, eid = _seed(temp_db, markers)
        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 100.0, 'end': 200.0},
                            {'adjusted_start': 200.0, 'adjusted_end': 130.0})
        assert _status(resp) == 400

    def test_non_numeric_trim_is_rejected(self, temp_db):
        markers = [_held(100.0, 200.0)]
        slug, eid = _seed(temp_db, markers)
        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 100.0, 'end': 200.0},
                            {'adjusted_start': 'abc', 'adjusted_end': 200.0})
        assert _status(resp) == 400

    def test_out_of_span_trim_is_rejected(self, temp_db):
        markers = [_held(100.0, 200.0)]
        slug, eid = _seed(temp_db, markers)
        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 100.0, 'end': 200.0},
                            {'adjusted_start': 50.0, 'adjusted_end': 200.0})
        assert _status(resp) == 400

    def test_manual_trim_without_reviewer_proposal_still_narrowing_only(self, temp_db):
        # No reviewer_proposed_start/end on the held marker: this is a manual
        # trim, which may only narrow the detected span, not extend it.
        markers = [_held(100.0, 140.0)]
        slug, eid = _seed(temp_db, markers)
        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 100.0, 'end': 140.0},
                            {'adjusted_start': 88.0, 'adjusted_end': 131.0})
        assert _status(resp) == 400
        saved, _ = _markers(temp_db, slug, eid)
        assert 'approved' not in saved[0]

    def test_reviewer_proposed_span_extending_start_is_accepted(self, temp_db):
        # Held marker carries a reviewer-proposed span whose start is earlier
        # than the detected start. Confirming with the reviewer's own span
        # must be accepted (200) even though it extends past detected_start.
        marker = _held(100.0, 140.0)
        marker['hold_reason'] = 'reviewer_boundary_conflict'
        marker['reviewer_proposed_start'] = 88.0
        marker['reviewer_proposed_end'] = 131.0
        slug, eid = _seed(temp_db, [marker])

        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 100.0, 'end': 140.0},
                            {'adjusted_start': 88.0, 'adjusted_end': 131.0})

        assert _status(resp) == 200
        saved, _ = _markers(temp_db, slug, eid)
        m = saved[0]
        assert m['approved'] is True
        assert m['start'] == 88.0 and m['end'] == 131.0

        row = temp_db.get_connection().execute(
            "SELECT corrected_bounds FROM pattern_corrections WHERE episode_id = ?",
            (eid,),
        ).fetchone()
        assert json.loads(row['corrected_bounds']) == {'start': 88.0, 'end': 131.0}

    def test_bounds_outside_reviewer_envelope_are_rejected(self, temp_db):
        # Detected 100-140, reviewer proposal 88-131: the envelope is
        # 88-140. A trim reaching further than that, on either side, is
        # still rejected.
        marker = _held(100.0, 140.0)
        marker['hold_reason'] = 'reviewer_boundary_conflict'
        marker['reviewer_proposed_start'] = 88.0
        marker['reviewer_proposed_end'] = 131.0
        slug, eid = _seed(temp_db, [marker])

        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 100.0, 'end': 140.0},
                            {'adjusted_start': 50.0, 'adjusted_end': 131.0})

        assert _status(resp) == 400
        saved, _ = _markers(temp_db, slug, eid)
        assert 'approved' not in saved[0]

    def test_unclamped_reviewer_proposal_does_not_widen_envelope(self, temp_db):
        # A hold stamps the reviewer's raw proposal without passing the
        # clamp. One that does not overlap the detected span is not a trim
        # the reviewer could have applied, so it cannot widen the envelope.
        marker = _held(1000.0, 1100.0)
        marker['hold_reason'] = 'reviewer_boundary_conflict'
        marker['reviewer_proposed_start'] = 0.0
        marker['reviewer_proposed_end'] = 12.0
        slug, eid = _seed(temp_db, [marker])

        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 1000.0, 'end': 1100.0},
                            {'adjusted_start': 0.0, 'adjusted_end': 12.0})

        assert _status(resp) == 400
        saved, _ = _markers(temp_db, slug, eid)
        assert 'approved' not in saved[0]

    def test_proposal_past_the_reviewer_shift_cap_does_not_widen_envelope(self, temp_db):
        # Overlapping but 200s off the detected start: further than the
        # reviewer's own per-edge cap, so it is not a reviewed span.
        marker = _held(1000.0, 1100.0)
        marker['hold_reason'] = 'reviewer_boundary_conflict'
        marker['reviewer_proposed_start'] = 800.0
        marker['reviewer_proposed_end'] = 1100.0
        slug, eid = _seed(temp_db, [marker])

        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 1000.0, 'end': 1100.0},
                            {'adjusted_start': 800.0, 'adjusted_end': 1100.0})

        assert _status(resp) == 400

    def test_proposal_reaching_into_a_cut_neighbour_confirms_up_to_it(self, temp_db):
        # The reviewer's end runs past the shift cap into the cut rest of the read.
        marker = _held(1000.0, 1100.0)
        marker['hold_reason'] = 'reviewer_contradiction'
        marker['reviewer_proposed_start'] = 997.8
        marker['reviewer_proposed_end'] = 1160.056
        cut = {'start': 1100.0, 'end': 1300.0, 'confidence': 0.95, 'was_cut': True}
        slug, eid = _seed(temp_db, [marker, cut])

        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 1000.0, 'end': 1100.0},
                            {'adjusted_start': 997.8, 'adjusted_end': 1160.056})
        assert _status(resp) == 400

        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 1000.0, 'end': 1100.0},
                            {'adjusted_start': 997.8, 'adjusted_end': 1100.0})
        assert _status(resp) == 200
        saved, _ = _markers(temp_db, slug, eid)
        assert (saved[0]['start'], saved[0]['end']) == (997.8, 1100.0)
        assert saved[0]['approved'] is True

    def test_an_over_cap_edge_does_not_drop_the_other_edge(self, temp_db):
        marker = _held(1000.0, 1100.0)
        marker['hold_reason'] = 'reviewer_boundary_conflict'
        marker['reviewer_proposed_start'] = 990.0
        marker['reviewer_proposed_end'] = 1200.0
        slug, eid = _seed(temp_db, [marker])

        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 1000.0, 'end': 1100.0},
                            {'adjusted_start': 990.0, 'adjusted_end': 1100.0})

        assert _status(resp) == 200

    def test_confirm_over_the_confirmed_duration_cap_is_rejected(self, temp_db):
        markers = [_held(100.0, 1200.0)]
        slug, eid = _seed(temp_db, markers)

        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 100.0, 'end': 1200.0}, {})

        assert _status(resp) == 400
        saved, _ = _markers(temp_db, slug, eid)
        assert 'approved' not in saved[0]

    def test_trim_under_the_confirmed_duration_cap_is_accepted(self, temp_db):
        markers = [_held(100.0, 1200.0)]
        slug, eid = _seed(temp_db, markers)

        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 100.0, 'end': 1200.0},
                            {'adjusted_start': 400.0, 'adjusted_end': 1200.0})

        assert _status(resp) == 200
        saved, _ = _markers(temp_db, slug, eid)
        assert saved[0]['approved'] is True


def test_user_trimmed_confirm_remainder_is_a_keep_range(temp_db):
    slug, eid = _seed(temp_db, [_held(2457.8, 2545.3)])

    _confirm_trimmed(temp_db, slug, eid, 2457.8, 2545.3, 2485.2, 2545.3)

    podcast_id = temp_db.get_podcast_by_slug(slug)['id']
    corrections = temp_db.get_confirmed_corrections(podcast_id, eid)
    assert not corrections[0].get('auto_filed')
    assert user_trimmed_keep_ranges(corrections) == [
        {'start': 2457.8, 'end': 2485.2}]


def test_auto_filed_confirm_remainder_is_not_a_keep_range(temp_db, monkeypatch):
    hold = dict(_held(2457.8, 2545.3), hold_reason='estimated_pattern_bounds',
                pass2_corroborated=True,
                pass2_corroborated_span={'start': 2485.2, 'end': 2545.3})
    slug, eid = _seed(temp_db, [hold])
    monkeypatch.setattr(processing, 'db', temp_db)
    monkeypatch.setattr(processing, 'storage', MagicMock())
    monkeypatch.setattr(temp_db, 'get_original_segments',
                        lambda *a: [{'start': 0.0, 'end': 30.0}])

    assert verify._file_corroborated_hold_approvals(slug, eid, [hold], corrections=_user_corrections(slug, eid)) == 1

    podcast_id = temp_db.get_podcast_by_slug(slug)['id']
    corrections = temp_db.get_confirmed_corrections(podcast_id, eid)
    assert corrections[0]['auto_filed'] is True
    assert corrections[0]['hold_reason'] == 'estimated_pattern_bounds'
    assert corrections[0]['confirmed_span'] == {'start': 2485.2, 'end': 2545.3}
    assert user_trimmed_keep_ranges(corrections) == []
    row = temp_db.get_connection().execute(
        "SELECT origin, source_hold_reason FROM pattern_corrections "
        "WHERE podcast_id = ? AND episode_id = ?", (podcast_id, eid)).fetchone()
    assert dict(row) == {'origin': 'auto_pass2',
                         'source_hold_reason': 'estimated_pattern_bounds'}


class TestStaleReviewerProposal:
    def test_disjoint_proposal_names_both_spans(self, temp_db):
        marker = _held(2086.0, 2093.69)
        marker['hold_reason'] = 'reviewer_boundary_conflict'
        marker['reviewer_proposed_start'] = 2158.3
        marker['reviewer_proposed_end'] = 2203.1
        slug, eid = _seed(temp_db, [marker])
        resp = _confirm_raw(temp_db, slug, eid,
                            {'start': 2086.0, 'end': 2093.69},
                            {'adjusted_start': 2158.3, 'adjusted_end': 2203.1})
        assert _status(resp) == 400
        body = (resp[0] if isinstance(resp, tuple) else resp).get_json()
        assert body['error'] == (
            'Reviewer trim 2158.3-2203.1 does not overlap this held span '
            '2086.0-2093.7; confirm or reject the whole span')
