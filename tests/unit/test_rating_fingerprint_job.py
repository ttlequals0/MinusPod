"""A thumbs up records its confirms inline and builds the audio fingerprints in one background job."""
import logging
import os
import sys
import tempfile
import threading
import types
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='rating-fingerprint-test-'))

from audio_fingerprinter import FingerprintStoreResult  # noqa: E402

pytestmark = pytest.mark.real_background('rating_fingerprints')

SLUG = 'rating-fp-feed'
EPISODE = 'a1b2c3d4e5f6'
URL = f'/api/v1/feeds/{SLUG}/episodes/{EPISODE}/rating'
SPANS = [(10.0, 40.0), (100.0, 130.0), (200.0, 230.0)]


def _csrf(client):
    for cookie in client._cookies.values():
        if cookie.key == 'minuspod_csrf':
            return {'X-CSRF-Token': cookie.value}
    return {}


@pytest.fixture
def seeded(app_client):
    from api import get_database
    db = get_database()
    with app_client.session_transaction() as sess:
        sess['authenticated'] = True
    app_client.get('/api/v1/auth/status')
    db.create_podcast(SLUG, 'https://example.com/feed.xml', title='Rated')
    db.upsert_episode(SLUG, EPISODE, title='Ep', status='processed', original_url='https://example.com/a.mp3')
    ids = [db.create_ad_pattern('podcast', text_template=None, podcast_id=SLUG, created_by='user')
           for _ in SPANS]
    markers = [{'start': s, 'end': e, 'category': 'sponsor', 'was_cut': True, 'pattern_id': pid,
                'sponsor': 'Acme'} for (s, e), pid in zip(SPANS, ids, strict=True)]
    db.save_episode_details(SLUG, EPISODE, ad_markers=markers)
    try:
        yield app_client, db, ids
    finally:
        db.delete_podcast(SLUG)
        conn = db.get_connection()
        conn.execute('DELETE FROM pattern_corrections WHERE episode_id = ?', (EPISODE,))
        conn.commit()


def _put(client):
    return client.put(URL, json={'rating': 'up'}, headers=_csrf(client))


def _pieces(ids):
    return [{'id': pid, 'start': s, 'end': e} for pid, (s, e) in zip(ids, SPANS, strict=True)]


def test_the_route_returns_while_the_audio_work_is_blocked(seeded, monkeypatch):
    client, db, ids = seeded
    from api.episodes import rating
    entered, release, calls = threading.Event(), threading.Event(), []

    def blocked(db_, slug, episode_id, pattern_id, start, end, **kwargs):
        calls.append(pattern_id)
        entered.set()
        assert release.wait(10)
        return FingerprintStoreResult(True, None)

    monkeypatch.setattr(rating, 'store_pattern_audio', blocked)
    response = _put(client)
    assert response.status_code == 200
    assert set(response.get_json()) == {'rating', 'confirmedMarkers', 'dismissedMarkers'}
    assert response.get_json()['confirmedMarkers'] == 3
    assert entered.wait(10)
    assert calls == [ids[0]]
    worker = next(t for t in threading.enumerate() if t.name == f'rating-fingerprints-{EPISODE}')
    release.set()
    worker.join(10)
    assert calls == ids
    assert len(db.get_confirmed_corrections(db.get_podcast_row(SLUG)['id'], EPISODE)) == 3


def test_the_job_fingerprints_every_pattern_in_order_and_logs_a_summary(seeded, monkeypatch, caplog):
    _, db, ids = seeded
    from api.episodes import rating
    seen = []
    monkeypatch.setattr(rating, 'store_pattern_audio', lambda *a, **k: seen.append(a[3]) or FingerprintStoreResult(True, None))
    with caplog.at_level(logging.INFO):
        rating._fingerprint_job(SLUG, EPISODE, _pieces(ids))
    assert seen == ids
    summary, = [r.getMessage() for r in caplog.records if 'Rating fingerprints:' in r.getMessage()]
    assert '3 patterns, 3 stored, 0 skipped, 0 failed in ' in summary


def test_one_failing_pattern_does_not_stop_the_others(seeded, monkeypatch, caplog):
    _, db, ids = seeded
    from api.episodes import rating
    seen = []

    def flaky(db_, slug, episode_id, pattern_id, *args, **kwargs):
        seen.append(pattern_id)
        if pattern_id == ids[0]:
            raise RuntimeError('ffmpeg exploded')
        return FingerprintStoreResult(False, 'fingerprint_exists') if pattern_id == ids[1] else \
            FingerprintStoreResult(True, None)

    monkeypatch.setattr(rating, 'store_pattern_audio', flaky)
    with caplog.at_level(logging.INFO):
        rating._fingerprint_job(SLUG, EPISODE, _pieces(ids))
    assert seen == ids
    assert '3 patterns, 1 stored, 1 skipped, 1 failed in ' in caplog.text


def test_deleted_audio_is_skipped_without_an_exception(seeded):
    _, db, ids = seeded
    from api.episodes import rating
    rating._fingerprint_job(SLUG, EPISODE, _pieces(ids))
    assert all(db.get_audio_fingerprint(pid, with_blob=False) is None for pid in ids)


def test_a_deleted_episode_is_skipped(seeded, monkeypatch, caplog):
    _, db, ids = seeded
    from api.episodes import rating
    store = MagicMock()
    monkeypatch.setattr(rating, 'store_pattern_audio', store)
    with caplog.at_level(logging.INFO):
        rating._fingerprint_job(SLUG, 'ffffffffffff', _pieces(ids))
    store.assert_not_called()
    assert 'episode no longer exists' in caplog.text


def test_a_pattern_that_gained_a_fingerprint_is_not_rebuilt(seeded):
    _, db, ids = seeded
    from api.episodes import rating
    db.create_audio_fingerprint(pattern_id=ids[0], fingerprint=b'AQAA', duration=30.0,
                                source_podcast_slug=SLUG, source_episode_id=EPISODE,
                                source_start=10.0, source_end=40.0)
    rating._fingerprint_job(SLUG, EPISODE, _pieces(ids)[:1])
    assert db.get_audio_fingerprint(ids[0])['fingerprint'] == b'AQAA'


def test_a_thread_that_cannot_start_does_not_fail_the_rating(seeded, monkeypatch):
    client, _, _ = seeded
    from api.episodes import rating

    def broken(*args, **kwargs):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(rating, 'threading', types.SimpleNamespace(Thread=broken))
    assert _put(client).status_code == 200
