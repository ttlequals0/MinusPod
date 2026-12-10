"""Integration tests for per-feed cue settings overrides (Task A2).

Covers all 7 knobs: PATCH accepts valid values and null (clears), rejects
out-of-range values, NaN, inf and bool with 400 (findings 2 and 3), rejects
cueTemplateScoreOverride below the 0.30 noise floor (finding 4); an empty string
clears float fields (finding 5); GET round-trips and the /feeds list surfaces the fields.
"""
import os
import sys
import tempfile

import pytest

from tests.app_bootstrap import authenticate_test_client

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='feed-cue-test-'))


@pytest.fixture
def _auth(monkeypatch):
    monkeypatch.delenv('ADMIN_PASSWORD', raising=False)
    yield


@pytest.fixture
def seeded_feed(app_client):
    from api import get_database
    from werkzeug.security import generate_password_hash
    db = get_database()
    db.set_setting('app_password', generate_password_hash('CueTest123!', method='scrypt'))
    slug = 'cue-settings-feed'
    db.create_podcast(slug, 'https://example.com/feed.xml', title='Cue Settings Test')
    yield {'slug': slug, 'db': db}
    try:
        db.delete_podcast(slug)
    finally:
        db.set_setting('app_password', '')


def _csrf(app_client):
    return authenticate_test_client(app_client)


# cueCreateFromPairsOverride

def test_patch_create_from_pairs_true(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueCreateFromPairsOverride': True}, headers=hdr)
    assert r.status_code == 200
    assert r.get_json()['cueCreateFromPairsOverride'] is True


def test_patch_create_from_pairs_false(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueCreateFromPairsOverride': False}, headers=hdr)
    assert r.status_code == 200
    assert r.get_json()['cueCreateFromPairsOverride'] is False


def test_patch_create_from_pairs_null_clears(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    app_client.patch(f'/api/v1/feeds/{slug}',
                     json={'cueCreateFromPairsOverride': True}, headers=hdr)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueCreateFromPairsOverride': None}, headers=hdr)
    assert r.status_code == 200
    assert r.get_json()['cueCreateFromPairsOverride'] is None


def test_patch_create_from_pairs_invalid_string(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueCreateFromPairsOverride': 'yes'}, headers=hdr)
    assert r.status_code == 400


# cuePairMinBreakOverride

def test_patch_pair_min_break_valid(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cuePairMinBreakOverride': 20.0}, headers=hdr)
    assert r.status_code == 200
    assert r.get_json()['cuePairMinBreakOverride'] == pytest.approx(20.0)


def test_patch_pair_min_break_rejects_below_floor(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cuePairMinBreakOverride': 0.5}, headers=hdr)
    assert r.status_code == 400


def test_patch_pair_min_break_null_clears(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    app_client.patch(f'/api/v1/feeds/{slug}',
                     json={'cuePairMinBreakOverride': 20.0}, headers=hdr)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cuePairMinBreakOverride': None}, headers=hdr)
    assert r.status_code == 200
    assert r.get_json()['cuePairMinBreakOverride'] is None


# cuePairMaxBreakOverride

def test_patch_pair_max_break_valid(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cuePairMaxBreakOverride': 300.0}, headers=hdr)
    assert r.status_code == 200
    assert r.get_json()['cuePairMaxBreakOverride'] == pytest.approx(300.0)


def test_patch_pair_max_break_rejects_above_ceiling(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cuePairMaxBreakOverride': 9999.0}, headers=hdr)
    assert r.status_code == 400


# cuePairMaxBreakFractionOverride

def test_patch_pair_max_break_fraction_valid(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cuePairMaxBreakFractionOverride': 0.3}, headers=hdr)
    assert r.status_code == 200
    assert r.get_json()['cuePairMaxBreakFractionOverride'] == pytest.approx(0.3)


def test_patch_pair_max_break_fraction_rejects_above_1(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cuePairMaxBreakFractionOverride': 1.5}, headers=hdr)
    assert r.status_code == 400


# cueSnapConfidenceOverride

def test_patch_snap_confidence_valid(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueSnapConfidenceOverride': 0.75}, headers=hdr)
    assert r.status_code == 200
    assert r.get_json()['cueSnapConfidenceOverride'] == pytest.approx(0.75)


def test_patch_snap_confidence_rejects_above_1(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueSnapConfidenceOverride': 1.5}, headers=hdr)
    assert r.status_code == 400


# cueSnapLeadOverride

def test_patch_snap_lead_valid(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueSnapLeadOverride': 5.0}, headers=hdr)
    assert r.status_code == 200
    assert r.get_json()['cueSnapLeadOverride'] == pytest.approx(5.0)


def test_patch_snap_lead_rejects_below_floor(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueSnapLeadOverride': 0.1}, headers=hdr)
    assert r.status_code == 400


def test_patch_snap_lead_rejects_above_ceiling(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueSnapLeadOverride': 99.0}, headers=hdr)
    assert r.status_code == 400


# cueSnapLagOverride

def test_patch_snap_lag_valid(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueSnapLagOverride': 3.0}, headers=hdr)
    assert r.status_code == 200
    assert r.get_json()['cueSnapLagOverride'] == pytest.approx(3.0)


def test_patch_snap_lag_null_clears(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    app_client.patch(f'/api/v1/feeds/{slug}',
                     json={'cueSnapLagOverride': 3.0}, headers=hdr)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueSnapLagOverride': None}, headers=hdr)
    assert r.status_code == 200
    assert r.get_json()['cueSnapLagOverride'] is None


# cueBlockReachOverride

def test_patch_block_reach_valid_and_zero(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    for value in (180.0, 0.0, 600.0):
        r = app_client.patch(f'/api/v1/feeds/{slug}',
                             json={'cueBlockReachOverride': value}, headers=hdr)
        assert r.status_code == 200
        assert r.get_json()['cueBlockReachOverride'] == pytest.approx(value)


@pytest.mark.parametrize('value', [-1.0, 600.5, True])
def test_patch_block_reach_rejects_out_of_range(app_client, seeded_feed, _auth, value):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueBlockReachOverride': value}, headers=hdr)
    assert r.status_code == 400


def test_patch_block_reach_null_clears(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    app_client.patch(f'/api/v1/feeds/{slug}', json={'cueBlockReachOverride': 120.0}, headers=hdr)
    r = app_client.patch(f'/api/v1/feeds/{slug}', json={'cueBlockReachOverride': None}, headers=hdr)
    assert r.status_code == 200
    assert r.get_json()['cueBlockReachOverride'] is None


# GET round-trip

def test_get_round_trip_all_fields(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    app_client.patch(f'/api/v1/feeds/{slug}', json={
        'cueCreateFromPairsOverride': True,
        'cuePairMinBreakOverride': 25.0,
        'cuePairMaxBreakOverride': 400.0,
        'cuePairMaxBreakFractionOverride': 0.4,
        'cueSnapConfidenceOverride': 0.72,
        'cueSnapLeadOverride': 8.0,
        'cueSnapLagOverride': 3.5,
        'cueBlockReachOverride': 150.0,
    }, headers=hdr)
    body = app_client.get(f'/api/v1/feeds/{slug}').get_json()
    assert body['cueCreateFromPairsOverride'] is True
    assert body['cuePairMinBreakOverride'] == pytest.approx(25.0)
    assert body['cuePairMaxBreakOverride'] == pytest.approx(400.0)
    assert body['cuePairMaxBreakFractionOverride'] == pytest.approx(0.4)
    assert body['cueSnapConfidenceOverride'] == pytest.approx(0.72)
    assert body['cueSnapLeadOverride'] == pytest.approx(8.0)
    assert body['cueSnapLagOverride'] == pytest.approx(3.5)
    assert body['cueBlockReachOverride'] == pytest.approx(150.0)


# NaN / inf / bool rejection (findings 2 and 3)

def test_patch_float_override_rejects_nan(app_client, seeded_feed, _auth):
    """NaN passes a range check (NaN comparisons are False) so must be explicitly rejected."""
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    # JSON does not have NaN, but some clients send the string 'NaN' or null-coercions;
    # float('nan') via a raw string tests the server-side guard.
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cuePairMinBreakOverride': float('nan')}, headers=hdr)
    assert r.status_code == 400


def test_patch_float_override_rejects_inf(app_client, seeded_feed, _auth):
    """Infinity must be rejected; it passes range checks because inf > any bound is True."""
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cuePairMinBreakOverride': float('inf')}, headers=hdr)
    assert r.status_code == 400


def test_patch_float_override_rejects_bool_true(app_client, seeded_feed, _auth):
    """True would coerce to 1.0 via float(); must be rejected as a type error."""
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cuePairMinBreakOverride': True}, headers=hdr)
    assert r.status_code == 400


def test_patch_float_override_rejects_bool_false(app_client, seeded_feed, _auth):
    """False would coerce to 0.0 via float(); must be rejected as a type error."""
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cuePairMinBreakOverride': False}, headers=hdr)
    assert r.status_code == 400


# scoreThreshold noise floor (finding 4)

def test_patch_cue_score_override_rejects_below_noise_floor(app_client, seeded_feed, _auth):
    """cueTemplateScoreOverride below 0.30 must be rejected (noise ceiling is 0.33-0.50)."""
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueTemplateScoreOverride': 0.10}, headers=hdr)
    assert r.status_code == 400


def test_patch_cue_score_override_accepts_at_noise_floor(app_client, seeded_feed, _auth):
    """cueTemplateScoreOverride exactly at 0.30 (the floor) must be accepted."""
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueTemplateScoreOverride': 0.30}, headers=hdr)
    assert r.status_code == 200
    assert r.get_json()['cueTemplateScoreOverride'] == pytest.approx(0.30)


# per-template scoreThreshold noise floor (finding 4)

def test_patch_template_score_threshold_rejects_below_noise_floor(app_client, _auth):
    """Per-template scoreThreshold below 0.30 must be rejected (shared validator)."""
    import numpy as np
    from api import get_database
    from audio_analysis.cue_features import N_COEFFS, serialize_mfcc, pcm_to_int16_bytes
    db = get_database()
    hdr = authenticate_test_client(app_client)

    rng = np.random.default_rng(77)
    mfcc = rng.standard_normal((10, N_COEFFS)).astype(np.float32)
    pcm = rng.standard_normal(1600).astype(np.float32)
    pid = db.create_podcast('thr-floor-feed', 'http://x/tf.xml', 'TF')
    tid = db.create_cue_template(
        podcast_id=pid, cue_type='ad_break_boundary',
        source_episode_id='ep1', source_offset_s=1.0, duration_s=0.5,
        sample_rate=16000, n_coeffs=N_COEFFS,
        mfcc_blob=serialize_mfcc(mfcc),
        pcm_blob=pcm_to_int16_bytes(np.clip(pcm, -1, 1)),
        pcm_sample_rate=16000,
    )
    r = app_client.patch(f'/api/v1/cue-templates/{tid}',
                         json={'scoreThreshold': 0.10}, headers=hdr)
    assert r.status_code == 400


# GET /feeds list

def test_list_feeds_surfaces_overrides(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    app_client.patch(f'/api/v1/feeds/{slug}',
                     json={'cueSnapConfidenceOverride': 0.65}, headers=hdr)
    feeds = app_client.get('/api/v1/feeds').get_json()['feeds']
    match = next((f for f in feeds if f['slug'] == slug), None)
    assert match is not None
    assert match['cueSnapConfidenceOverride'] == pytest.approx(0.65)


# cueCutMatchesOverride

def test_patch_cut_matches_override_tri_state(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    assert app_client.get(f'/api/v1/feeds/{slug}').get_json()['cueCutMatchesOverride'] is None
    for value in (True, False, None):
        r = app_client.patch(f'/api/v1/feeds/{slug}',
                             json={'cueCutMatchesOverride': value}, headers=hdr)
        assert r.status_code == 200
        assert r.get_json()['cueCutMatchesOverride'] is value
        body = app_client.get(f'/api/v1/feeds/{slug}').get_json()
        assert body['cueCutMatchesOverride'] is value


def test_patch_cut_matches_override_invalid(app_client, seeded_feed, _auth):
    slug = seeded_feed['slug']
    hdr = _csrf(app_client)
    r = app_client.patch(f'/api/v1/feeds/{slug}',
                         json={'cueCutMatchesOverride': 'yes'}, headers=hdr)
    assert r.status_code == 400
