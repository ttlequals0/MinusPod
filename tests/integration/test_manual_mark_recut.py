"""A span the user adds by hand is cut by the next recut, whatever earlier decisions overlap it."""
import time
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('manual_mark_recut_test_')

from api import get_database
from audio_processor import AudioProcessor
from main_app import processing
from main_app.pipeline import common, finalize, publish, recut
from utils.markers import parse_ad_markers

SLUG = 'manual-mark-feed'
EPISODE = 'c1d2e3f4a5b6'
DURATION = 1200.0
TEXT = 'This episode is brought to you by Acme, the best widgets for your home and garden.'
SEGMENTS = [{'start': float(t), 'end': float(t + 5), 'text': 'Show talk'} for t in range(0, 1200, 5)]

DETECTION = {
    'start': 110.0, 'end': 190.0, 'confidence': 0.95, 'sponsor': 'Acme',
    'reason': 'Acme sponsor read', 'category': 'sponsor', 'action_applied': 'remove',
    'detection_stage': 'first_pass', 'was_cut': False,
}
REVIEWER_REJECT = dict(DETECTION, source='reviewer', reviewer_verdict='reject',
                       validation={'decision': 'REJECT'})


def _csrf(client):
    with client.session_transaction() as sess:
        sess['authenticated'] = True
    client.get('/api/v1/auth/status')
    cookie = client.get_cookie('minuspod_csrf')
    return {'X-CSRF-Token': cookie.value} if cookie else {}


@pytest.fixture
def feed(app_client):
    db = get_database()
    db.create_podcast(SLUG, 'https://example.com/feed.xml', 'Manual Mark Show')
    db.upsert_episode(slug=SLUG, episode_id=EPISODE, original_url='https://example.com/ep.mp3',
                      title='Ep', original_duration=DURATION, status='processed')
    yield {'db': db, 'client': app_client}
    db.delete_podcast(SLUG)


def _seed(feed, markers):
    feed['db'].save_episode_details(SLUG, EPISODE, ad_markers=markers)


def _post(feed, body):
    return feed['client'].post(f'/api/v1/episodes/{SLUG}/{EPISODE}/corrections',
                               json=body, headers=_csrf(feed['client']))


def _add_ad(feed, start, end):
    response = _post(feed, {'type': 'create', 'start': start, 'end': end,
                            'sponsor': 'Acme', 'text_template': TEXT})
    assert response.status_code == 200, response.get_json()


def _recut_cuts(feed, tmp_path, monkeypatch):
    """Run the production recut and return the cuts the renderer applies."""
    monkeypatch.setattr(processing, 'db', feed['db'])
    original = tmp_path / 'original.mp3'
    original.write_bytes(b'x')
    renders = []

    def render(path, segments, cut_barriers=None, hard_barriers=None):
        applied = AudioProcessor().compute_applied_cuts(
            segments, DURATION, cut_barriers=cut_barriers, hard_barriers=hard_barriers)
        renders.append(applied)
        return str(tmp_path / 'out.mp3'), applied

    with (patch.object(processing.storage, 'get_original_path', return_value=original),
          patch.object(feed['db'], 'get_original_segments', return_value=SEGMENTS),
          patch.object(common, '_copy_retained_original_to_temp', return_value=str(tmp_path / 'w.mp3')),
          patch.object(processing, 'AudioProcessor') as ap_cls,
          patch.object(recut, 'AudioProcessor', new=ap_cls),
          patch.object(processing.shutil, 'move'),
          patch.object(publish, '_generate_assets'),
          patch.object(finalize, '_finalize_episode')):
        ap_cls.return_value.get_audio_duration.return_value = DURATION
        ap_cls.return_value.process_episode.side_effect = render
        assert recut._recut_episode(SLUG, EPISODE, 'Ep', 'Show', '', time.time()) is True
    return [(c['start'], c['end']) for c in renders[-1]]


def _covers(cuts, start, end):
    return any(lo <= start + 0.5 and hi >= end - 0.5 for lo, hi in cuts)


def test_added_ad_alone_is_cut(feed, tmp_path, monkeypatch):
    _seed(feed, [])
    _add_ad(feed, 120.0, 180.0)
    assert _covers(_recut_cuts(feed, tmp_path, monkeypatch), 120.0, 180.0)


def test_added_ad_over_reviewer_reject_is_cut(feed, tmp_path, monkeypatch):
    _seed(feed, [dict(REVIEWER_REJECT)])
    _add_ad(feed, 120.0, 180.0)
    assert _covers(_recut_cuts(feed, tmp_path, monkeypatch), 120.0, 180.0)


def test_added_ad_over_a_rejected_detection_is_cut(feed, tmp_path, monkeypatch):
    _seed(feed, [dict(DETECTION)])
    assert _post(feed, {'type': 'reject',
                        'original_ad': {'start': 110.0, 'end': 190.0}}).status_code == 200
    _add_ad(feed, 120.0, 180.0)
    assert _covers(_recut_cuts(feed, tmp_path, monkeypatch), 120.0, 180.0)


def test_added_short_ad_is_cut(feed, tmp_path, monkeypatch):
    _seed(feed, [])
    _add_ad(feed, 120.0, 124.0)
    assert _covers(_recut_cuts(feed, tmp_path, monkeypatch), 120.0, 124.0)


def test_rejecting_an_added_ad_uncuts_it(feed, tmp_path, monkeypatch):
    _seed(feed, [])
    _add_ad(feed, 120.0, 180.0)
    assert _post(feed, {'type': 'reject',
                        'original_ad': {'start': 120.0, 'end': 180.0}}).status_code == 200
    assert _recut_cuts(feed, tmp_path, monkeypatch) == []


def test_added_ad_over_the_confirmed_cap_is_refused(feed):
    _seed(feed, [])
    response = _post(feed, {'type': 'create', 'start': 0.0, 'end': 901.0,
                            'sponsor': 'Acme', 'text_template': TEXT})
    assert response.status_code == 400
    assert feed['db'].get_episode(SLUG, EPISODE)['ad_markers_json'] in (None, '[]')


def _stored_rows(feed):
    conn = feed['db'].get_connection()
    return conn.execute('SELECT COUNT(*) FROM pattern_corrections WHERE episode_id = ?',
                        (EPISODE,)).fetchone()[0]


def _create_body(start, end, **extra):
    return {'type': 'create', 'start': start, 'end': end, 'sponsor': 'Acme',
            'text_template': TEXT, **extra}


@pytest.mark.parametrize('category,action,message', [
    ('self_promo', 'keep', 'Self-promo is set to Keep for this feed, so it would stay in. '
                           'Change category or change it in Feed settings > Segment actions.'),
    (None, 'mark', 'Sponsor is set to Mark for this feed, so it would stay in. '
                   'Change category or change it in Feed settings > Segment actions.'),
])
def test_added_ad_in_a_kept_category_is_refused(feed, category, action, message):
    _seed(feed, [])
    rows_before = _stored_rows(feed)
    resolved = {**feed['db'].resolve_segment_actions(SLUG), (category or 'sponsor'): action}
    extra = {'category': category} if category else {}
    with patch.object(feed['db'], 'resolve_segment_actions', return_value=resolved):
        response = _post(feed, _create_body(120.0, 180.0, **extra))
    assert response.status_code == 409
    assert response.get_json()['error'] == message
    assert feed['db'].get_episode(SLUG, EPISODE)['ad_markers_json'] in (None, '[]')
    assert _stored_rows(feed) == rows_before


def test_added_ad_under_one_second_is_refused(feed):
    _seed(feed, [])
    rows_before = _stored_rows(feed)
    response = _post(feed, _create_body(120.0, 120.5))
    assert response.status_code == 400
    assert response.get_json()['error'] == 'An ad must be at least 1 second. Widen the selection.'
    assert feed['db'].get_episode(SLUG, EPISODE)['ad_markers_json'] in (None, '[]')
    assert _stored_rows(feed) == rows_before


def test_over_cap_message_gives_the_fix(feed):
    _seed(feed, [])
    response = _post(feed, _create_body(0.0, 901.0))
    assert response.get_json()['error'] == 'An ad can be at most 900 seconds. Shorten the selection.'


def _trimmed_confirm(feed):
    """Confirm 100-200 trimmed to 100-130, so 130-200 is a saved keep range."""
    _seed(feed, [dict(DETECTION, start=100.0, end=200.0, was_cut=True)])
    assert _post(feed, {'type': 'confirm', 'original_ad': {'start': 100.0, 'end': 200.0},
                        'adjusted_start': 100.0, 'adjusted_end': 130.0}).status_code == 200


def _cut_hits(cuts, start, end):
    return any(lo < end and hi > start for lo, hi in cuts)


def test_added_ad_over_a_trimmed_out_span_is_cut(feed, tmp_path, monkeypatch):
    _trimmed_confirm(feed)
    _add_ad(feed, 150.0, 180.0)
    cuts = _recut_cuts(feed, tmp_path, monkeypatch)
    assert _covers(cuts, 150.0, 180.0)
    assert _covers(cuts, 100.0, 130.0)
    assert not _cut_hits(cuts, 131.0, 149.0)
    assert not _cut_hits(cuts, 181.0, 199.0)


def test_rejecting_the_added_ad_restores_the_trim(feed, tmp_path, monkeypatch):
    _trimmed_confirm(feed)
    _add_ad(feed, 150.0, 180.0)
    assert _post(feed, {'type': 'reject',
                        'original_ad': {'start': 150.0, 'end': 180.0}}).status_code == 200
    cuts = _recut_cuts(feed, tmp_path, monkeypatch)
    assert _covers(cuts, 100.0, 130.0)
    assert not _cut_hits(cuts, 131.0, 199.0)


def _manual_markers(feed):
    markers = parse_ad_markers(feed['db'].get_episode(SLUG, EPISODE)['ad_markers_json']) or []
    return [m for m in markers if m.get('detection_stage') == 'manual']


def test_double_submitted_add_is_idempotent(feed):
    _seed(feed, [])
    first = _post(feed, _create_body(120.0, 180.0))
    single_rows = _stored_rows(feed)
    second = _post(feed, _create_body(120.2, 180.0, category='sponsor'))
    assert first.status_code == 200 and second.status_code == 200
    assert second.get_json()['pattern_id'] == first.get_json()['pattern_id']
    assert second.get_json()['sponsor'] == first.get_json()['sponsor']
    assert second.get_json()['patternIds'] == first.get_json()['patternIds']
    assert len(_manual_markers(feed)) == 1
    assert _stored_rows(feed) == single_rows


def test_add_reject_add_again_is_cut(feed, tmp_path, monkeypatch):
    _seed(feed, [])
    _add_ad(feed, 120.0, 180.0)
    assert _post(feed, {'type': 'reject',
                        'original_ad': {'start': 120.0, 'end': 180.0}}).status_code == 200
    _add_ad(feed, 120.0, 180.0)
    assert len(_manual_markers(feed)) == 1
    assert _covers(_recut_cuts(feed, tmp_path, monkeypatch), 120.0, 180.0)
