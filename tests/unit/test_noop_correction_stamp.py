"""A review decision stamps an episode for recut only when it can change something.

Rejecting a held marker that was never cut leaves the applied cuts and the ad chapters as they
are, so stamping would invite a pointless full re-render.
"""
import os
import tempfile

import pytest

os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='noop_stamp_test_'))
os.environ.setdefault('SECRET_KEY', 'test-secret')

from main_app import app
from main_app import processing
from main_app.pipeline import publish

SLUG = 'noop-stamp-test'
EPISODE_ID = 'a1b2c3d4e5f6'

CUT_AD = {'start': 300.0, 'end': 360.0, 'confidence': 0.95, 'category': 'sponsor',
          'reason': 'sponsor read', 'was_cut': True, 'action_applied': 'remove'}
# A held marker: never cut, stays in the audio whether or not it is rejected.
HELD = {'start': 1500.0, 'end': 1540.0, 'confidence': 0.8, 'category': 'sponsor',
        'reason': 'held read', 'was_cut': False, 'action_applied': 'remove',
        'held_for_review': True, 'hold_reason': 'low_confidence'}


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    from api import limiter
    limiter.reset()
    yield


@pytest.fixture
def client():
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def processed(temp_db, storage, monkeypatch):
    # The pipeline module binds the process-wide db and storage at import.
    monkeypatch.setattr(publish, 'db', temp_db)
    monkeypatch.setattr(publish, 'storage', storage)
    temp_db.create_podcast(SLUG, 'https://example.com/feed.xml', 'Noop Stamp Test')
    temp_db.upsert_episode(slug=SLUG, episode_id=EPISODE_ID,
                           original_url='https://example.com/ep.mp3',
                           title='Episode One', original_duration=1800.0,
                           status='processed')
    temp_db.save_episode_details(SLUG, EPISODE_ID,
                                 ad_markers=[dict(CUT_AD), dict(HELD)],
                                 pending_review_count=1)
    temp_db.save_applied_cuts(SLUG, EPISODE_ID,
                              [{'start': CUT_AD['start'], 'end': CUT_AD['end']}])
    return temp_db


def _correct(client, kind, ad):
    return client.post(f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
                       json={'type': kind,
                             'original_ad': {'start': ad['start'], 'end': ad['end']}})


def _pending(db):
    return len(db.get_episodes_pending_recut())


def test_rejecting_a_held_never_cut_marker_does_not_stamp(client, processed):
    r = _correct(client, 'reject', HELD)
    assert r.status_code == 200
    assert _pending(processed) == 0
    assert r.get_json()['recut_pending'] is False


def test_rejecting_a_cut_marker_stamps(client, processed):
    r = _correct(client, 'reject', CUT_AD)
    assert r.status_code == 200
    assert _pending(processed) == 1
    assert r.get_json()['recut_pending'] is True


def test_confirming_a_held_marker_stamps(client, processed):
    # Confirming turns the held marker into a new cut, so the audio changes.
    r = _correct(client, 'confirm', HELD)
    assert r.status_code == 200
    assert _pending(processed) == 1
    assert r.get_json()['recut_pending'] is True


def test_a_processing_episode_is_stamped(client, processed):
    processed.upsert_episode(slug=SLUG, episode_id=EPISODE_ID, status='processing')
    r = _correct(client, 'reject', HELD)
    assert r.status_code == 200
    assert _pending(processed) == 1
    assert r.get_json()['recut_pending'] is True


def test_an_already_stamped_episode_stays_stamped(client, processed):
    processed.mark_episode_pending_recut(SLUG, EPISODE_ID)
    stamp = processed.get_episodes_pending_recut()[0]['pending_recut_at']
    r = _correct(client, 'reject', HELD)
    assert r.status_code == 200
    rows = processed.get_episodes_pending_recut()
    assert [row['pending_recut_at'] for row in rows] == [stamp]
    assert r.get_json()['recut_pending'] is True


def test_a_failing_chapter_check_stamps(client, processed, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError('chapter check failed')
    monkeypatch.setattr(publish, '_plan_ad_chapter_rebuild', boom)
    r = _correct(client, 'reject', HELD)
    assert r.status_code == 200
    assert _pending(processed) == 1
    assert r.get_json()['recut_pending'] is True


def test_changed_chapters_stamp(client, processed):
    # The held marker still carries a chapter that the reject would drop.
    processed.save_episode_details(
        SLUG, EPISODE_ID,
        chapters_json='{"version": "1.2.0", "chapters": ['
                      '{"startTime": 1500, "title": "[mp:sponsor?]", "kind": "ad", '
                      '"category": "sponsor", "held": true}]}')
    r = _correct(client, 'reject', HELD)
    assert r.status_code == 200
    assert _pending(processed) == 1


def test_widening_an_already_cut_marker_stamps(client, processed, monkeypatch):
    # The adjust leaves the stored marker bounds alone until a recut replays it, so the
    # check has to replay it, or the widened cut reads as unchanged and nothing is stamped.
    monkeypatch.setattr(processing, 'db', processed)
    r = client.post(f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
                    json={'type': 'adjust',
                          'original_ad': {'start': CUT_AD['start'], 'end': CUT_AD['end']},
                          'adjusted_start': 290.0, 'adjusted_end': 370.0})
    assert r.status_code == 200
    assert _pending(processed) == 1
    assert r.get_json()['recut_pending'] is True


def test_recategorizing_a_cut_marker_to_a_keep_category_stamps(client, processed):
    # The feed keeps intros, so the cut would come back on a recut.
    processed.update_podcast(SLUG, segment_category_actions='{"intro": "keep"}')
    r = client.post(f'/api/v1/episodes/{SLUG}/{EPISODE_ID}/corrections',
                    json={'type': 'recategorize', 'category': 'intro',
                          'original_ad': {'start': CUT_AD['start'], 'end': CUT_AD['end']}})
    assert r.status_code == 200
    assert _pending(processed) == 1
    assert r.get_json()['recut_pending'] is True


def test_confirming_an_already_cut_marker_does_not_stamp(client, processed):
    r = _correct(client, 'confirm', CUT_AD)
    assert r.status_code == 200
    assert _pending(processed) == 0
    assert r.get_json()['recut_pending'] is False


def test_a_check_that_would_probe_the_audio_stamps_instead(client, processed, monkeypatch):
    # With no stored duration the chapter check would run ffprobe inside the request;
    # it answers "would change" instead, and never probes.
    probed = []
    monkeypatch.setattr(publish, 'get_audio_duration',
                        lambda p: probed.append(p) or 1800.0)
    processed.save_episode_details(
        SLUG, EPISODE_ID,
        chapters_json='{"version": "1.2.0", "chapters": ['
                      '{"startTime": 1500, "title": "[mp:sponsor?]", "kind": "ad", '
                      '"category": "sponsor", "held": true}]}')
    r = _correct(client, 'reject', HELD)
    assert r.status_code == 200
    assert probed == []
