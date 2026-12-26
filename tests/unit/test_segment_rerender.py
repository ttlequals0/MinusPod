"""Recut re-resolution against current segment-category action maps, and the feed-wide re-render endpoint (#565).

Part A drives _recut_episode (audio processor mocked) when the action map changed since a marker was
processed: a previously-cut marker now resolving 'keep' must not cut, even after a force-accepted approval;
a previously-kept marker can cut if it now resolves 'remove'/'beep'; action_applied is restamped from the
current map; an all-remove map recuts unchanged.

Part B drives POST /feeds/<slug>/rerender-segments through the Flask app (start_background_processing mocked):
only processed episodes with a retained original, saved segments and ad detections are queued; the response
reports {queued, skipped}; CSRF is enforced.
"""
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap(
    'segment_rerender_test_', passphrase='segment-rerender-test-passphrase')

from audio_processor import AudioProcessor
from werkzeug.security import generate_password_hash
from tests.unit.recut_test_utils import ALL_REMOVE, run_action_recut

# ---------------------------------------------------------------------------
# Part A: _recut_episode re-resolution
# ---------------------------------------------------------------------------

def _marker(start, end, category, action_applied, was_cut, **overrides):
    m = {'start': start, 'end': end, 'category': category,
        'action_applied': action_applied, 'was_cut': was_cut,
        'confidence': 0.95, 'detection_stage': 'llm'}
    m.update(overrides)
    return m


class TestRecutReResolvesAgainstCurrentMap:
    def test_recut_logs_resolved_action_map_once(self, caplog):
        marker = _marker(10.0, 20.0, 'sponsor', 'remove', True)
        actions = dict(ALL_REMOVE, self_promo='keep')
        podcast_row = {'id': 1, 'segment_category_actions': '{"self_promo": "keep"}'}

        with caplog.at_level('INFO', logger='podcast.audio'):
            run_action_recut([marker], [marker], actions, podcast_row=podcast_row)

        lines = [r.getMessage() for r in caplog.records
                 if 'Segment action map' in r.getMessage()]
        assert len(lines) == 1
        assert 'self_promo=keep' in lines[0] and 'sponsor=remove' in lines[0]
        assert '; feed overrides: self_promo; overrides: ' in lines[0]

    def test_recut_logs_override_rows(self, caplog):
        from config import SegmentActions
        marker = _marker(10.0, 20.0, 'sponsor', 'remove', True)
        actions = SegmentActions(ALL_REMOVE, {'known_pattern': 'beep', 'inserted_ad': 'category'})

        with caplog.at_level('INFO', logger='podcast.audio'):
            run_action_recut([marker], [marker], actions)

        lines = [r.getMessage() for r in caplog.records
                 if 'Segment action map' in r.getMessage()]
        assert len(lines) == 1
        assert lines[0].endswith('; overrides: known_pattern=beep, inserted_ad=category')

    def test_flipped_map_keep_to_remove_cuts_previously_kept_marker(self):
        # Stale stored action_applied='keep' from a run where cross_promo
        # resolved 'keep'; the map has since flipped it back to 'remove'.
        marker = _marker(30.0, 40.0, 'cross_promo', 'keep', True)
        actions = ALL_REMOVE

        audio_segments, saved = run_action_recut([marker], [marker], actions)

        assert (30.0, 40.0) in {(s['start'], s['end']) for s in audio_segments}
        saved_marker = next(m for m in saved if m['start'] == 30.0)
        assert saved_marker['action_applied'] == 'remove'

    def test_flipped_map_remove_to_keep_uncuts_previously_cut_marker(self):
        # Previously cut; the map has since flipped sponsor -> 'keep', so
        # it must not cut even though it's sitting in ads_to_remove.
        marker = _marker(10.0, 20.0, 'sponsor', 'remove', True)
        actions = dict(ALL_REMOVE, sponsor='keep')

        audio_segments, saved = run_action_recut([marker], [marker], actions)

        assert audio_segments == []
        saved_marker = next(m for m in saved if m['start'] == 10.0)
        assert saved_marker['action_applied'] == 'keep'
        assert saved_marker['was_cut'] is False

    def test_keep_wins_over_a_stale_user_approval(self):
        # Simulates a marker force-accepted via a confirmed user approval:
        # was_cut=True, in ads_to_remove, no timestamp to distinguish a
        # fresh approval from a stale one. Keep wins unconditionally.
        marker = _marker(50.0, 60.0, 'sponsor', 'remove', True,
                         validation={'decision': 'ACCEPT',
                                    'flags': ['INFO: User confirmed as ad']})
        actions = dict(ALL_REMOVE, sponsor='keep')

        audio_segments, saved = run_action_recut([marker], [marker], actions)

        assert audio_segments == []
        saved_marker = next(m for m in saved if m['start'] == 50.0)
        assert saved_marker['action_applied'] == 'keep'
        assert saved_marker['was_cut'] is False

    def test_action_applied_restamped_from_current_map_not_stale_value(self):
        # Stale action_applied='remove' from an earlier run; the current
        # map resolves this category to 'beep'.
        marker = _marker(5.0, 15.0, 'interaction', 'remove', True)
        actions = dict(ALL_REMOVE, interaction='beep')

        audio_segments, saved = run_action_recut([marker], [marker], actions)

        by_span = {(s['start'], s['end']): s for s in audio_segments}
        assert by_span[(5.0, 15.0)]['beep'] is True
        saved_marker = next(m for m in saved if m['start'] == 5.0)
        assert saved_marker['action_applied'] == 'beep'

    def test_cut_over_a_kept_marker_is_carved_before_render(self):
        cut = _marker(10.0, 50.0, 'sponsor', 'remove', True)
        kept = _marker(20.0, 30.0, 'cross_promo', 'keep', False)
        actions = dict(ALL_REMOVE, cross_promo='keep')

        calls = []
        audio_segments, saved = run_action_recut([cut], [cut, kept], actions,
                                           render_calls=calls)

        assert [(s['start'], s['end']) for s in audio_segments] == [
            (10.0, 20.0), (30.0, 50.0)]
        assert (20.0, 30.0) in {(b['start'], b['end'])
                                for b in calls[0].kwargs['hard_barriers']}
        assert sorted((m['start'], m['end'], m['action_applied'])
                      for m in saved) == [
            (10.0, 20.0, 'remove'), (20.0, 30.0, 'keep'), (30.0, 50.0, 'remove')]

    def test_recut_clips_a_cut_at_a_user_rejection(self):
        cut = _marker(10.0, 50.0, 'sponsor', 'remove', True)
        calls = []
        audio_segments, _saved = run_action_recut(
            [cut], [cut], dict(ALL_REMOVE), render_calls=calls,
            fp_corrections=[{'start': 40.0, 'end': 55.0}])

        applied = AudioProcessor().compute_applied_cuts(
            audio_segments, 60.0, hard_barriers=calls[0].kwargs['hard_barriers'])
        assert [(c['start'], c['end']) for c in applied] == [(10.0, 40.0)]

    def test_all_remove_map_regresses_exactly_as_before(self):
        # No 'keep' anywhere in the map: _partition_keep_ads is a no-op
        # (same objects, same order), so the recut path is byte-identical.
        sponsor = _marker(10.0, 20.0, 'sponsor', 'remove', True)
        promo = _marker(30.0, 40.0, 'cross_promo', 'remove', True)

        audio_segments, saved = run_action_recut(
            [sponsor, promo], [sponsor, promo], dict(ALL_REMOVE))

        spans = {(s['start'], s['end']) for s in audio_segments}
        assert spans == {(10.0, 20.0), (30.0, 40.0)}
        assert all(s['beep'] is False for s in audio_segments)
        assert all(m['action_applied'] == 'remove' for m in saved)


# ---------------------------------------------------------------------------
# Part B: POST /feeds/<slug>/rerender-segments
# ---------------------------------------------------------------------------

from main_app import app as flask_app  # noqa: E402  (after bootstrap, by design)


_SEEDED_SLUGS = ('segrerender-counts-feed', 'segrerender-mode-feed',
                 'segrerender-empty', 'segrerender-csrf-feed',
                 'segrerender-csrf-feed-2')


@pytest.fixture
def client():
    from api import get_database, get_storage
    db = get_database()
    db.set_setting('app_password', '')
    flask_app.config['TESTING'] = True
    with flask_app.test_client() as c:
        yield c, db, get_storage()
    # The CSRF tests below set a real app_password; clear it so a later
    # test module reading this same singleton does not inherit a locked db.
    db.set_setting('app_password', '')
    # Feeds seeded below would otherwise leak into global endpoints (/detections).
    for slug in _SEEDED_SLUGS:
        db.delete_podcast(slug)


def _seed_episode(db, storage, slug, episode_id, *, status='processed',
                  retained_original=True, segments=True, markers=True):
    db.upsert_episode(
        slug, episode_id, original_url='https://example.com/ep.mp3',
        title=f'Episode {episode_id}', description='desc', status=status)
    if retained_original:
        path = storage.get_original_path(slug, episode_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'fake-audio')
    if segments:
        db.save_original_segments(
            slug, episode_id, [{'start': 0.0, 'end': 60.0, 'text': 'hi'}])
    if markers:
        db.save_episode_details(
            slug, episode_id,
            ad_markers=[{'start': 10.0, 'end': 20.0, 'category': 'sponsor'}])


def _seed_feed(db, storage, slug):
    db.create_podcast(slug, 'https://example.com/feed.xml', 'Rerender Test')
    _seed_episode(db, storage, slug, 'aaaaaaaaaaaa')  # fully qualifying
    _seed_episode(db, storage, slug, 'bbbbbbbbbbbb')  # fully qualifying
    _seed_episode(db, storage, slug, 'cccccccccccc',
                 retained_original=False)              # no retained original
    _seed_episode(db, storage, slug, 'dddddddddddd',
                 status='discovered')                   # never processed
    return slug


class TestRerenderSegmentsEndpoint:
    def test_queues_only_qualifying_processed_episodes_and_returns_counts(self, client):
        c, db, storage = client
        slug = _seed_feed(db, storage, 'segrerender-counts-feed')

        with patch('main_app.processing.start_background_processing',
                   return_value=(True, 'started')) as mock_start:
            resp = c.post(f'/api/v1/feeds/{slug}/rerender-segments')

        assert resp.status_code == 200
        body = resp.get_json()
        assert body == {'queued': 2, 'skipped': 1}
        queued_ids = {call.args[1] for call in mock_start.call_args_list}
        assert queued_ids == {'aaaaaaaaaaaa', 'bbbbbbbbbbbb'}

    def test_queued_episode_is_marked_recut_mode(self, client):
        c, db, storage = client
        slug = _seed_feed(db, storage, 'segrerender-mode-feed')

        with patch('main_app.processing.start_background_processing',
                   return_value=(True, 'started')):
            c.post(f'/api/v1/feeds/{slug}/rerender-segments')

        ep = db.get_episode(slug, 'aaaaaaaaaaaa')
        assert ep['reprocess_mode'] == 'recut'
        assert ep['status'] == 'pending'

    def test_unknown_feed_404s(self, client):
        c, _db, _storage = client
        resp = c.post('/api/v1/feeds/does-not-exist/rerender-segments')
        assert resp.status_code == 404

    def test_no_processed_episodes_returns_zero_counts(self, client):
        c, db, storage = client
        slug = 'segrerender-empty'
        db.create_podcast(slug, 'https://example.com/feed.xml', 'Empty')
        _seed_episode(db, storage, slug, 'eeeeeeeeeeee', status='discovered')

        resp = c.post(f'/api/v1/feeds/{slug}/rerender-segments')

        assert resp.status_code == 200
        assert resp.get_json() == {'queued': 0, 'skipped': 0}


class TestRerenderSegmentsCsrf:
    def _login(self, c, db, password='segrerender-pw'):
        db.set_setting('app_password', generate_password_hash(password))
        resp = c.post('/api/v1/auth/login', json={'password': password})
        assert resp.status_code == 200

    def _csrf_header(self, c):
        for cookie in c._cookies.values():
            if cookie.key == 'minuspod_csrf':
                return {'X-CSRF-Token': cookie.value}
        return {}

    def test_rejected_without_csrf_token(self, client):
        c, db, storage = client
        slug = _seed_feed(db, storage, slug='segrerender-csrf-feed')
        self._login(c, db)

        resp = c.post(f'/api/v1/feeds/{slug}/rerender-segments')

        assert resp.status_code == 403

    def test_accepted_with_csrf_token(self, client):
        c, db, storage = client
        slug = _seed_feed(db, storage, slug='segrerender-csrf-feed-2')
        self._login(c, db)
        headers = self._csrf_header(c)

        with patch('main_app.processing.start_background_processing',
                   return_value=(True, 'started')):
            resp = c.post(f'/api/v1/feeds/{slug}/rerender-segments',
                          headers=headers)

        assert resp.status_code == 200
