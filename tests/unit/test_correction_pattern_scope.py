"""Pattern auto-creation from corrections must store the slug, not the numeric podcast id (PR #196).

Detection reads `ad_patterns.podcast_id` against `podcasts.slug` (`src/database/patterns.py`);
this pins the two correction paths (`type=confirm`, `type=adjust` with no existing pattern_id) to
the slug."""
import json
from unittest.mock import patch, MagicMock

import pytest

from tests.app_bootstrap import bootstrap
from tests.segment_helpers import timed_segment

_test_data_dir = bootstrap('corr_test_')
from main_app import app


SLUG = 'my-test-podcast'
EPISODE_ID = 'abc123def001'  # 12-hex: blueprint guard 400s malformed episode ids
NUMERIC_PODCAST_ID = 42
TRANSCRIPT_TEXT = (
    "[00:00:00.000 --> 00:01:00.000] This episode is brought to you by "
    "ExampleSponsor. Visit examplesponsor.com slash podcast for fifty percent "
    "off your first month. ExampleSponsor makes everything better and faster "
    "than the competition."
)


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


def _mock_db():
    """A db mock that produces the conditions for the no-pattern_id branch
    of submit_correction, and records the create_ad_pattern call."""
    db = MagicMock()
    db.get_transcript_for_timestamps.return_value = TRANSCRIPT_TEXT
    db.get_original_segments.return_value = [timed_segment((TRANSCRIPT_TEXT.split('] ', 1)[1], 0.0, 60.0))]
    db.get_episode.return_value = {}
    db.get_podcast_row.return_value = {'id': NUMERIC_PODCAST_ID, 'slug': SLUG}
    # Real rows, not MagicMocks: pattern creation reads the sponsor row's
    # name/aliases as strings and scans existing patterns for near-duplicates.
    db.get_known_sponsor_by_name.return_value = None
    db.get_ad_patterns.return_value = []
    # Duration caps read real numbers; a bare MagicMock floats to 1.0.
    db.get_setting_float.side_effect = lambda key, default=None: default
    db.create_ad_pattern.return_value = 1234
    return db


def _correction_payload(correction_type, *, with_adjusted=False):
    payload = {
        'type': correction_type,
        'original_ad': {
            'start': 0.0,
            'end': 60.0,
            'sponsor': 'ExampleSponsor',
            'reason': 'host-read sponsor',
        },
    }
    if with_adjusted:
        payload['adjusted_start'] = 5.0
        payload['adjusted_end'] = 55.0
    return payload


def _slug_passed_to_create_ad_pattern(db_mock):
    db_mock.create_ad_pattern.assert_called_once()
    return db_mock.create_ad_pattern.call_args.kwargs['podcast_id']


def test_confirm_correction_stores_slug_not_numeric_id(client):
    db = _mock_db()
    with patch('api.patterns.get_database', return_value=db):
        resp = client.post(
            f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
            data=json.dumps(_correction_payload('confirm')),
            content_type='application/json',
        )
    assert resp.status_code == 200, resp.data
    assert _slug_passed_to_create_ad_pattern(db) == SLUG


def test_adjust_correction_stores_slug_not_numeric_id(client):
    db = _mock_db()
    with patch('api.patterns.get_database', return_value=db):
        resp = client.post(
            f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
            data=json.dumps(_correction_payload('adjust', with_adjusted=True)),
            content_type='application/json',
        )
    assert resp.status_code == 200, resp.data
    assert _slug_passed_to_create_ad_pattern(db) == SLUG


def test_adjust_correction_supersedes_false_positive(client):
    db = _mock_db()
    with patch('api.patterns.get_database', return_value=db):
        resp = client.post(
            f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
            data=json.dumps(_correction_payload('adjust', with_adjusted=True)),
            content_type='application/json',
        )

    assert resp.status_code == 200, resp.data
    db.delete_conflicting_corrections.assert_called_once_with(
        NUMERIC_PODCAST_ID, EPISODE_ID, 'boundary_adjustment', 5.0, 55.0)


def test_confirm_correction_dedup_lookup_uses_slug(client):
    """The near-duplicate lookup (get_ad_patterns) is also a podcast_id
    consumer; it has to use the slug too or it'll fail to find existing
    patterns and create duplicates."""
    db = _mock_db()
    with patch('api.patterns.get_database', return_value=db):
        client.post(
            f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
            data=json.dumps(_correction_payload('confirm')),
            content_type='application/json',
        )
    lookups = [c.kwargs for c in db.get_ad_patterns.call_args_list if c.kwargs.get('own_only')]
    # A confirm's dedupe also sees disabled rows, so it declines rather than re-adding one.
    assert lookups == [{'podcast_id': SLUG, 'own_only': True, 'active_only': False}]
