"""A Not ad from the episode page (no pattern_id) counts against the pattern that made the marker."""
import json
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('reject_count_test_')
from main_app import app

SLUG = 'example-podcast'
EPISODE_ID = 'a1b2c3d4e5f6'
PID = 7


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _marker(**extra):
    base = {'start': 100.0, 'end': 160.0, 'confidence': 0.9, 'sponsor': 'Acme',
            'category': 'sponsor', 'pattern_id': PID}
    base.update(extra)
    return base


def _db(marker):
    db = MagicMock()
    markers = [marker] if marker else []
    db.get_episode.return_value = {'ad_markers_json': json.dumps(markers), 'status': 'processed'}
    db.get_transcript_for_timestamps.return_value = None
    db.get_podcast_row.return_value = {'id': 42, 'slug': SLUG}
    db.get_ad_pattern_by_id.return_value = {'id': PID, 'false_positive_count': 2}
    db.delete_conflicting_correction_rows.return_value = []
    return db


def _post(client, db, ctype, start, end, **ad):
    payload = {'type': ctype, 'original_ad': {'start': start, 'end': end, **ad}}
    with patch('api.patterns.get_database', return_value=db), \
            patch('api.patterns.downvote_offer', return_value={'patternId': PID}) as offer:
        resp = client.post(f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
                           data=json.dumps(payload), content_type='application/json')
    return resp, offer


def _counted(db):
    return any(c.kwargs.get('false_positive_count') == 3 for c in db.update_ad_pattern.call_args_list)


def _stored_id(db):
    return db.create_pattern_correction.call_args.kwargs['pattern_id']


def test_reject_without_id_adopts_marker_pattern(client):
    db = _db(_marker())
    resp, offer = _post(client, db, 'reject', 100.0, 160.0)
    assert resp.status_code == 200
    assert _counted(db)
    assert _stored_id(db) == PID
    assert resp.get_json()['adsieveVoteOffer'] == {'patternId': PID}
    offer.assert_called_once_with(db, PID)


def test_half_or_less_of_text_span_is_not_counted(client):
    db = _db(_marker(text_start=20.0, text_end=160.0))
    resp, offer = _post(client, db, 'reject', 100.0, 160.0)
    assert resp.status_code == 200
    assert not db.update_ad_pattern.called
    assert _stored_id(db) is None
    assert offer.call_args.args[1] is None


def test_exactly_half_of_text_span_is_not_counted(client):
    db = _db(_marker(text_start=40.0, text_end=160.0))
    _post(client, db, 'reject', 100.0, 160.0)
    assert not db.update_ad_pattern.called


def test_more_than_half_of_text_span_is_counted(client):
    db = _db(_marker(text_start=60.0, text_end=160.0))
    _post(client, db, 'reject', 100.0, 160.0)
    assert _counted(db)


def test_falls_back_to_fingerprint_match_span(client):
    low = _db(_marker(text_start=None, text_end=None,
                      fingerprint_match_start=40.0, fingerprint_match_end=160.0))
    _post(client, low, 'reject', 100.0, 160.0)
    assert not low.update_ad_pattern.called
    high = _db(_marker(fingerprint_match_start=41.0, fingerprint_match_end=160.0))
    _post(client, high, 'reject', 100.0, 160.0)
    assert _counted(high)


def test_falls_back_to_whole_marker(client):
    db = _db(_marker())
    _post(client, db, 'reject', 100.0, 160.0)
    assert _counted(db)


def test_zero_length_matched_span_is_not_covered(client):
    db = _db(_marker(text_start=120.0, text_end=120.0))
    _post(client, db, 'reject', 100.0, 160.0)
    assert not db.update_ad_pattern.called


def test_marker_without_pattern_changes_nothing(client):
    marker = _marker()
    marker.pop('pattern_id')
    db = _db(marker)
    resp, _ = _post(client, db, 'reject', 100.0, 160.0)
    assert resp.status_code == 200
    assert not db.update_ad_pattern.called
    assert _stored_id(db) is None


def test_ad_review_reject_with_id_and_low_coverage_is_not_counted(client):
    db = _db(_marker(text_start=20.0, text_end=160.0))
    resp, offer = _post(client, db, 'reject', 100.0, 160.0, pattern_id=PID)
    assert resp.status_code == 200
    assert not db.update_ad_pattern.called
    assert _stored_id(db) == PID
    assert offer.call_args.args[1] is None


def test_ad_review_reject_with_id_and_full_coverage_is_counted(client):
    db = _db(_marker(text_start=60.0, text_end=160.0))
    _, offer = _post(client, db, 'reject', 100.0, 160.0, pattern_id=PID)
    assert _counted(db)
    assert _stored_id(db) == PID
    assert offer.call_args.args[1] == PID


def test_ad_review_reject_with_id_and_no_marker_behaves_as_before(client):
    db = _db(None)
    _post(client, db, 'reject', 500.0, 520.0, pattern_id=PID)
    assert _counted(db)


@pytest.mark.parametrize('ctype,handler', [
    ('confirm', '_handle_confirm_correction'), ('adjust', '_handle_adjust_correction')])
def test_confirm_and_adjust_do_not_adopt_marker_id(client, ctype, handler):
    db = _db(_marker())
    seen = {}

    def grab(*args, **kwargs):
        seen['ad'] = dict(args[4])
        return {'ok': True}

    with patch(f'api.patterns.{handler}', side_effect=grab), \
            patch('api.patterns.json_response', side_effect=lambda x, *a: x):
        _post(client, db, ctype, 100.0, 160.0)
    assert 'ad' in seen
    assert not seen['ad'].get('pattern_id')
