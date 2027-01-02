"""Live responses from the Flask test client must match openapi.yaml."""
import os
import re
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='openapi-conformance-test-'))

from tests.app_bootstrap import authenticate_test_client  # noqa: E402
from tests.integration.openapi_conformance import (  # noqa: E402
    _spec, assert_response_conforms, response_schema,
)
from tests.fingerprint_match_helpers import record_fingerprint_match

import listening_sync  # noqa: E402

SLUG = 'conformance-feed'
EPISODE_ID = 'a1b2c3d4e5f6'
_SEEDED = {}
MARKERS = [
    {'start': 10.0, 'end': 40.0, 'confidence': 0.9, 'sponsor': 'Acme', 'reason': 'sponsor read'},
    {'start': 100.0, 'end': 130.0, 'confidence': 0.4, 'was_cut': False,
     'validation': {'decision': 'REJECT'}},
    {'start': 200.0, 'end': 230.0, 'confidence': 0.6, 'held_for_review': True, 'was_cut': False},
]


pytestmark = pytest.mark.usefixtures('no_feed_fetch')


@pytest.fixture(scope='module')
def seeded_rows():
    from api import get_database
    db = get_database()
    db.create_podcast(SLUG, 'https://example.com/feed.xml', title='Conformance Test Show')
    try:
        db.upsert_episode(SLUG, EPISODE_ID, original_url='https://example.com/e1.mp3',
                          title='Episode 1', status='processed', original_duration=3600.0)
        db.save_episode_details(SLUG, EPISODE_ID, ad_markers=MARKERS,
                                transcript_text='[00:00:01.000 --> 00:00:05.000] hello there')
        segments = [{'start': 1.0, 'end': 5.0, 'text': 'hello there'}]
        db.save_original_transcript(SLUG, EPISODE_ID, '[00:00:01.000 --> 00:00:05.000] hello there')
        db.save_original_segments(SLUG, EPISODE_ID, segments)
        db.save_final_segments(SLUG, EPISODE_ID, segments)
        db.create_feed_subscriber_key(SLUG, 'Living room')
        listening_sync.sync(db, listening_sync.validate_request({
            'deviceId': 'conformance', 'clientTime': 1, 'progress': [{
                'slug': SLUG, 'episodeId': EPISODE_ID, 'positionSeconds': 5.0, 'played': False, 'changedAt': 1}],
            'upNext': {'changedAt': 1, 'items': [{'slug': SLUG, 'episodeId': EPISODE_ID}]}}), 1, profile_id=1)
        _SEEDED['pattern_id'] = db.create_ad_pattern(
            scope='podcast', podcast_id=SLUG, text_template='Acme read for the conformance test ' * 3)
        db.create_audio_fingerprint(_SEEDED['pattern_id'], b'AQAA', 6.0, source_podcast_slug=SLUG,
                                    source_episode_id=EPISODE_ID, source_start=2.0, source_end=8.0)
        record_fingerprint_match(db, _SEEDED['pattern_id'], EPISODE_ID, SLUG, 10.0, 40.0,
                                    0.9, 0.8, True, False)
        db.create_pattern_correction(
            'false_positive', episode_id=EPISODE_ID, podcast_title='Conformance Test Show',
            episode_title='Episode 1', original_bounds={'start': 10.0, 'end': 40.0})
        yield
    finally:
        db.delete_podcast(SLUG)
        if 'pattern_id' in _SEEDED:
            db.delete_ad_pattern(_SEEDED.pop('pattern_id'))
        conn = db.get_connection()
        conn.execute('DELETE FROM pattern_corrections WHERE episode_id = ?', (EPISODE_ID,))
        conn.commit()


@pytest.fixture
def seeded(app_client, seeded_rows):
    return app_client, authenticate_test_client(app_client)


GET_ROUTES = [
    ('/profiles', ''),
    ('/profiles/{profileId}/devices', ''),
    ('/settings/client', ''),
    ('/settings/media-address', ''),
    ('/auth/status', ''),
    ('/auth/tokens', ''),
    ('/feeds', ''),
    ('/feeds/problems', ''),
    ('/feeds/{slug}', ''),
    ('/feeds/{slug}/episodes', ''),
    ('/feeds/{slug}/episodes/{episode_id}', ''),
    ('/feeds/{slug}/ad-distribution', ''),
    ('/feeds/{slug}/subscriber-keys', ''),
    ('/feeds/subscriber-keys', ''),
    ('/feeds/{slug}/cue-candidate-dismissals', ''),
    ('/feeds/{slug}/cue-detections/advisory', ''),
    ('/feeds/{slug}/cue-templates', ''),
    ('/feeds/{slug}/episodes/{episode_id}/progress', ''),
    ('/feeds/{slug}/episodes/{episode_id}/transcript', ''),
    ('/feeds/{slug}/episodes/{episode_id}/original-transcript', ''),
    ('/feeds/{slug}/episodes/{episode_id}/original-segments', ''),
    ('/feeds/{slug}/episodes/{episode_id}/final-segments', ''),
    ('/feeds/{slug}/episodes/{episode_id}/split-candidates', 'start=1&end=5'),
    ('/feeds/{slug}/episodes/{episode_id}/detected-cues', ''),
    ('/feeds/{slug}/episodes/{episode_id}/sponsorblock/candidates', ''),
    ('/episodes/pending-recuts', ''),
    ('/episodes/awaiting-approval', ''),
    ('/episodes/held', ''),
    ('/episodes/processing', ''),
    ('/stats/dashboard', ''),
    ('/stats/by-day', ''),
    ('/stats/by-podcast', ''),
    ('/stats/reviewer', ''),
    ('/stats/addressing', ''),
    ('/stats/model-usage', ''),
    ('/stats/systemone', ''),
    ('/stats/llm', ''),
    ('/stats/cleanup', ''),
    ('/stats/audio-matching', 'from=2026-11-01&to=2026-11-30'),
    ('/stats/downloads', ''),
    ('/stats/adsieve', ''),
    ('/stats/sponsorblock', ''),
    ('/stats/episode-costs', ''),
    ('/stats/spend/attempts', 'slug={slug}&episodeId={episode_id}'),
    ('/stats/episode-costs/runs', 'slug={slug}&episodeId={episode_id}'),
    ('/stats/ledger-filter-options', ''),
    ('/patterns', ''),
    ('/patterns/corrections/unresolved', ''),
    ('/patterns/stats', ''),
    ('/patterns/health', ''),
    ('/patterns/contaminated', ''),
    ('/patterns/merge-suggestions', ''),
    ('/patterns/cleanup', ''),
    ('/patterns/cleanup/runs', ''),
    ('/patterns/cleanup/suggestions', ''),
    ('/patterns/cleanup/sponsor-suggestions', ''),
    ('/search', 'q=episode'),
    ('/search/stats', ''),
    ('/networks', ''),
    ('/platforms', ''),
    ('/status', ''),
    ('/status/processing-admission', ''),
    ('/detections', ''),
    ('/detections', 'status=all'),
    ('/history', ''),
    ('/history/stats', ''),
    ('/history/downloads', ''),
    ('/failover', ''),
    ('/sponsors', ''),
    ('/sponsors/normalizations', ''),
    ('/settings', ''),
    ('/settings/providers', ''),
    ('/settings/models', ''),
    ('/settings/whisper-models', ''),
    ('/settings/whisper/capacity', ''),
    ('/settings/provider-budget', ''),
    ('/settings/retention', ''),
    ('/setup/state', ''),
    ('/settings/offline-queue', ''),
    ('/settings/processing-schedule', ''),
    ('/settings/rate-limit-hold', ''),
    ('/settings/update-check', ''),
    ('/settings/youtube', ''),
    ('/settings/gpodder', ''),
    ('/settings/preferences', ''),
    ('/settings/audiobookshelf', ''),
    ('/settings/culvert', ''),
    ('/youtube/search', 'q=example'),
    ('/settings/audio', ''),
    ('/settings/processing-timeouts', ''),
    ('/settings/webhooks', ''),
    ('/settings/notifications/timezone', ''),
    ('/settings/notifications/email', ''),
    ('/settings/reviewer', ''),
    ('/settings/community-sync', ''),
    ('/settings/replacement-audio', ''),
    ('/settings/db-backup', ''),
    ('/health', ''),
    ('/health/live', ''),
    ('/system/status', ''),
    ('/changelog', ''),
    ('/system/token-usage', ''),
    ('/system/model-pricing', ''),
    ('/system/queue', ''),
    ('/system/jobs', ''),
    ('/podping/hosts', ''),
    ('/podping/nodes', ''),
    ('/community-patterns/sync-status', ''),
    ('/community-patterns/snapshots', ''),
    ('/community-patterns/outbox', ''),
    ('/community-patterns/outbox', 'ids=1'),
    ('/community-patterns/network-sponsors', ''),
    ('/community-patterns/network-stats', ''),
    ('/cue-detections/aggregate', ''),
    ('/patterns', ''),
    ('/patterns/{pattern_id}', ''),
    ('/patterns/{pattern_id}/audio', ''),
    ('/patterns/{pattern_id}/audio/matches', 'perPage=5'),
]


def _fill(template):
    from api import get_database
    return template.format(slug=SLUG, episode_id=EPISODE_ID, pattern_id=_SEEDED.get('pattern_id'),
                           profileId=get_database().list_profiles()[0]['id'])


def _spec_paths_with_json_200(method, prefix=''):
    paths = []
    for path, item in _spec()['paths'].items():
        if not path.startswith(prefix) or method not in item:
            continue
        try:
            response_schema(method, path)
        except KeyError:
            continue
        paths.append(path)
    return paths


# Routes with their own conformance tests (a generated original, or a device token)
OWN_TESTS = {
    '/feeds/{slug}/episodes/{episode_id}/peaks', '/streaming/streams',
    '/client/ping', '/client/me', '/client/me/devices', '/client/capabilities', '/client/listening/up-next', '/client/events',
    '/client/feeds/{slug}/episodes', '/client/feeds/{slug}/episodes/{episode_id}/playback',
    '/client/library', '/client/feeds/{slug}', '/client/library/latest',
    '/client/podcast-search', '/client/podcast-search/top', '/client/youtube/search', '/client/people/episodes', '/client/search',
    '/client/feeds/{slug}/episodes/{episode_id}/share', '/client/me/export',
    '/client/listening/stats', '/client/listening/stats/summary', '/client/listening/history',
    '/client/listening/wrap/{year}', '/client/listening/insights',
}

UNCOVERED = {
    '/feeds/{slug}/episodes/{episode_id}/runs/{run_number}/log': 'needs a recorded processing run',
    '/feeds/{slug}/episodes/{episode_id}/transcript-span': 'needs an argument the seed cannot provide',
    '/feeds/{slug}/episodes/{episode_id}/cue-loud-spots': 'needs retained original audio',
    '/feeds/{slug}/episodes/{episode_id}/cue-candidates': 'needs retained original audio',
    '/feeds/{slug}/import/status': 'local feeds only',
    '/patterns/export': 'binary or streaming body',
    '/patterns/{pattern_id}/audio/preview': 'binary audio body; covered in test_audio_preview_route',
    '/podcast-search': 'network call',
    '/sponsors/{sponsor_id}': 'needs an argument the seed cannot provide',
    '/history/export': 'binary or streaming body',
    '/settings/providers/{slot}/affected-runs': 'needs an argument the seed cannot provide',
    '/system/updates': 'network call',
    '/settings/provider-budget/currencies': 'network call',
    '/settings/community-sync/instance-id': 'needs a stored secret and secret encryption; covered in test_community_sync_settings_routes',
    '/settings/gpodder/devices': 'network call; covered in test_gpodder_settings_routes',
    '/settings/audiobookshelf/libraries': 'network call; covered in test_audiobookshelf_settings_routes',
    '/setup/encryption-key': 'needs a generated key file; covered in test_setup_routes',
    '/settings/youtube/sb-user-id': 'needs a stored secret and secret encryption; covered in test_youtube_settings_api',
    '/settings/provider-budget/rate/{currency}': 'network call',
    '/system/config-backup': 'binary or streaming body',
    '/system/config-export': 'binary or streaming body',
    '/system/diagnostic-export': 'binary or streaming body',
    '/app/pairing': 'needs the launcher secret; covered in test_app_pairing',
    '/app/pairing/{token}': 'needs a minted token; covered in test_app_pairing',
    '/app/culvert': 'needs the launcher secret; covered in test_app_culvert',
    '/app/update': 'needs the launcher secret; covered in test_app_update',
    '/app/processing': 'needs the launcher secret; covered in test_app_update',
}


def test_every_spec_get_route_is_covered():
    covered = {template for template, _ in GET_ROUTES} | set(UNCOVERED) | OWN_TESTS
    missing = [p for p in _spec_paths_with_json_200('get') if p not in covered]
    assert not missing, f'GET routes in openapi.yaml with no conformance test or UNCOVERED reason: {missing}'


@pytest.mark.parametrize('template,query', GET_ROUTES, ids=[t for t, _ in GET_ROUTES])
def test_get_response_matches_spec(seeded, template, query):
    client, headers = seeded
    url = _fill(template + (f'?{query}' if query else ''))
    assert_response_conforms('get', template, client.get(f'/api/v1{url}', headers=headers))


STREAM_STATES = ['fetching', 'streaming', 'waiting', 'paused', 'done', 'error', 'cancelled']


@pytest.fixture
def seeded_streams(seeded):
    import shutil
    from main_app import db, storage
    from tests.stream_helpers import seed_stream_run
    db.set_setting('stream_jit_enabled', 'true')
    db.set_setting('stream_slots', '1')
    for i, state in enumerate(STREAM_STATES):
        episode_id = f'a1b2c3d4e5{i:02x}'
        db.upsert_episode(SLUG, episode_id, original_url=f'https://example.com/{episode_id}.mp3',
                          title=f'Stream {i}', status='streamed')
        columns = {}
        if state in ('streaming', 'waiting', 'paused', 'done'):
            columns.update(output_seconds=60.0 * i, ads_removed=i, ads_seconds=12.5 * i)
        if state in ('waiting', 'paused', 'done', 'error'):
            columns['ended_at'] = '2026-01-01T00:00:00Z'
        if state in ('error', 'cancelled'):
            columns['error'] = 'cancelled' if state == 'cancelled' else 'boom'
        seed_stream_run(db, SLUG, episode_id, state, **columns)
    yield seeded
    db.get_connection().execute("DELETE FROM stream_runs")
    db.get_connection().commit()
    shutil.rmtree(storage.get_podcast_dir(SLUG) / 'episodes', ignore_errors=True)
    db.set_setting('stream_jit_enabled', 'false')


def test_streaming_streams_matches_spec_in_every_state(seeded_streams):
    client, headers = seeded_streams
    response = client.get('/api/v1/streaming/streams', headers=headers)
    assert_response_conforms('get', '/streaming/streams', response)
    streams = response.get_json()['streams']
    assert sorted(s['state'] for s in streams) == sorted(STREAM_STATES)
    declared = response_schema('get', '/streaming/streams')['properties']['streams']['items']['properties']['state']
    assert {s['state'] for s in streams} <= set(declared['enum'])


def test_streaming_streams_filters_by_slug_and_episode_id(seeded_streams):
    client, headers = seeded_streams
    episode_id = 'a1b2c3d4e501'
    one = client.get(f'/api/v1/streaming/streams?slug={SLUG}&episodeId={episode_id}', headers=headers)
    assert_response_conforms('get', '/streaming/streams', one)
    assert [s['episodeId'] for s in one.get_json()['streams']] == [episode_id]
    by_feed = client.get(f'/api/v1/streaming/streams?slug={SLUG}', headers=headers)
    assert len(by_feed.get_json()['streams']) == len(STREAM_STATES)
    other = client.get('/api/v1/streaming/streams?slug=other-feed', headers=headers)
    assert other.get_json() == {'streams': []}
    missing = client.get(f'/api/v1/streaming/streams?slug={SLUG}&episodeId=ffffffffffff', headers=headers)
    assert missing.get_json() == {'streams': []}


def test_streaming_streams_is_empty_when_streaming_is_unusable(seeded_streams):
    from main_app import db
    client, headers = seeded_streams
    for key, value in (('stream_jit_enabled', 'false'), ('stream_slots', '0')):
        db.set_setting('stream_jit_enabled', 'true')
        db.set_setting('stream_slots', '1')
        db.set_setting(key, value)
        response = client.get('/api/v1/streaming/streams', headers=headers)
        assert_response_conforms('get', '/streaming/streams', response)
        assert response.get_json() == {'streams': []}


@pytest.fixture
def peaks_original(seeded, tmp_path, monkeypatch):
    import subprocess
    from api import get_database
    src = tmp_path / f'{EPISODE_ID}-original.wav'
    subprocess.run(['ffmpeg', '-y', '-f', 'lavfi', '-i', 'sine=frequency=440:duration=3',
                    '-ac', '1', '-ar', '44100', str(src)], check=True, capture_output=True)

    class _Storage:
        def get_original_path(self, slug, episode_id, extension='.mp3'):
            return src
    monkeypatch.setattr('api.episodes.media.get_storage', lambda: _Storage())
    db = get_database()
    db.upsert_episode(SLUG, EPISODE_ID, original_file=str(src), original_duration=3.0)
    yield src
    db.upsert_episode(SLUG, EPISODE_ID, original_file=None, original_duration=3600.0)


def test_peaks_200_matches_spec(seeded, peaks_original):
    client, headers = seeded
    url = f'/api/v1/feeds/{SLUG}/episodes/{EPISODE_ID}/peaks?start=0&resolution_ms=100'
    assert_response_conforms('get', '/feeds/{slug}/episodes/{episode_id}/peaks',
                             client.get(url, headers=headers))


def test_peaks_503_matches_spec(seeded, peaks_original, monkeypatch):
    import audio_peaks
    from api import get_database
    monkeypatch.setattr(audio_peaks, 'PEAKS_INLINE_MAX_SECONDS', 1.0)
    monkeypatch.setattr(audio_peaks, 'start_background_build', lambda *a, **k: None)
    client, headers = seeded
    get_database().upsert_episode(SLUG, EPISODE_ID, original_duration=3.0)
    url = f'/api/v1/feeds/{SLUG}/episodes/{EPISODE_ID}/peaks?start=0&resolution_ms=100'
    resp = client.get(url, headers=headers)
    template = '/feeds/{slug}/episodes/{episode_id}/peaks'
    assert_response_conforms('get', template, resp, status=503)
    declared = _spec()['paths'][template]['get']['responses']['503']['headers']
    assert 'Retry-After' in declared
    assert resp.headers['Retry-After'] == '5'


def test_served_spec_carries_running_version(seeded):
    client, headers = seeded
    from utils.app_version import APP_VERSION
    body = client.get('/api/v1/openapi.yaml', headers=headers).get_data(as_text=True)
    assert re.search(r'^\s*version:\s*(.+)$', body, re.M).group(1).strip() == APP_VERSION
    assert '0.0.0-source' not in body


MUTATIONS = [
    ('post', '/youtube/one-offs', {'url': 'https://youtu.be/aaaaaaaaaaa'}),
    ('put', '/settings/processing-schedule',
     {'enabled': True, 'start': '22:00', 'end': '06:00', 'days': ['mon', 'fri']}),
    ('patch', '/feeds/{slug}', {'titleOverride': 'Renamed', 'descriptionOverride': 'About'}),
    ('put', '/settings/ad-detection', {'whisperBackend': 'local'}),
    ('put', '/patterns/{pattern_id}/audio', {'enabled': True}),
    ('post', '/patterns/{pattern_id}/audio/rebuild',
     {'podcastSlug': SLUG, 'episodeId': EPISODE_ID, 'start': 10.0, 'end': 40.0}),
    ('put', '/settings/provider-budget',
     {'enabled': False, 'dailyLimitMicrousd': 0, 'maxReservations': 8,
      'unknownCost': 'deny', 'unknownReserveMicrousd': 0}),
    ('post', '/patterns/import',
     {'mode': 'merge', 'patterns': [{'scope': 'global', 'sponsor': 'Acme',
                                     'text_template': 'Conformance merge row, brought to you by Acme today.'}]}),
]

# GET carries read-only fields (enabled, nextSyncAt) that PUT refuses; its PUT is covered in test_community_sync_settings_routes.
# GET wraps the keys in `preferences`; PUT takes them bare (test_ui_preferences_api).
ECHO_EXCLUDED = {'/settings/community-sync', '/settings/preferences', '/settings/media-address'}

ECHO_PUTS = [p for p in _spec_paths_with_json_200('get', '/settings')
             if p not in ECHO_EXCLUDED and p in _spec_paths_with_json_200('put', '/settings')]


@pytest.mark.parametrize('method,template,body', MUTATIONS, ids=[f'{m} {t}' for m, t, _ in MUTATIONS])
def test_mutation_response_matches_spec(seeded, method, template, body):
    client, headers = seeded
    response = getattr(client, method)(f'/api/v1{_fill(template)}', json=body, headers=headers)
    assert_response_conforms(method, template, response)


def test_replace_import_response_matches_spec(seeded):
    from api import get_database
    from utils.pattern_merge import is_own
    client, headers = seeded
    db = get_database()
    own = sum(1 for p in db.get_ad_patterns(active_only=False) if is_own(p))
    exported = client.get('/api/v1/patterns/export?include_disabled=true', headers=headers).get_json()['patterns']
    new_text = 'Conformance replace row, brought to you by Acme today.'
    rows = exported + [{'scope': 'global', 'sponsor': 'Acme', 'text_template': new_text}]
    response = client.post('/api/v1/patterns/import', json={'mode': 'replace', 'patterns': rows}, headers=headers)
    assert_response_conforms('post', '/patterns/import', response)
    body = response.get_json()
    # Rows other tests left behind need not round-trip (shared keys collapse, synced rows come back local),
    # so only the new row is certain to be imported and every own row is either kept or deleted.
    assert body['imported'] >= 1 and body['kept'] + body['deleted'] == own
    assert any(p['text_template'] == new_text for p in db.get_ad_patterns(active_only=False))


def test_pattern_stats_with_sponsorless_patterns_matches_spec(seeded):
    from api import get_database
    client, headers = seeded
    db = get_database()
    stale = db.create_ad_pattern(scope='global', text_template='Show level stale read with no sponsor named ' * 3)
    noisy = db.create_ad_pattern(scope='global', text_template='Show level noisy read with no sponsor named ' * 3)
    conn = db.get_connection()
    conn.execute("UPDATE ad_patterns SET last_matched_at = '2020-01-01T00:00:00Z' WHERE id = ?", (stale,))
    conn.execute('UPDATE ad_patterns SET false_positive_count = 3, confirmation_count = 1 WHERE id = ?', (noisy,))
    conn.commit()
    outro = db.create_ad_pattern(scope='global', text_template='Show level closing sign off with no sponsor named ' * 3, category='outro')
    try:
        response = client.get('/api/v1/patterns/stats', headers=headers)
        assert_response_conforms('get', '/patterns/stats', response)
        body = response.get_json()
        listed = {p['id'] for p in body['no_sponsor_patterns']}
        assert {stale, noisy} <= listed
        assert outro not in listed
        assert body['no_sponsor'] == len(body['no_sponsor_patterns'])
        assert any(p['id'] == stale and p['sponsor'] is None for p in body['stale_patterns'])
        assert any(p['id'] == noisy and p['sponsor'] is None for p in body['high_false_positive_patterns'])
    finally:
        db.delete_ad_pattern(stale)
        db.delete_ad_pattern(noisy)
        db.delete_ad_pattern(outro)


def test_processing_with_an_active_job_matches_spec(seeded, tmp_path, monkeypatch):
    from api import get_status_service
    client, headers = seeded
    service = get_status_service()
    # A file collected earlier may have built the singleton against the unwritable default data dir.
    monkeypatch.setattr(service, 'status_file', str(tmp_path / 'processing_status.json'))
    service.start_job(SLUG, EPISODE_ID, 'Episode 1', 'Conformance Test Show')
    try:
        response = client.get('/api/v1/episodes/processing', headers=headers)
        assert_response_conforms('get', '/episodes/processing', response)
        active = [e for e in response.get_json() if e['episodeId'] == EPISODE_ID]
        assert active and isinstance(active[0]['startedAt'], str)
    finally:
        service.clear_if_matches(SLUG, EPISODE_ID)


def test_delete_pattern_audio_matches_spec(seeded):
    from api import get_database
    client, headers = seeded
    db = get_database()
    pid = db.create_ad_pattern(scope='podcast', podcast_id=SLUG, text_template='Throwaway read for the delete test ' * 3)
    db.create_audio_fingerprint(pid, b'AQAA', 6.0)
    template = '/patterns/{pattern_id}/audio'
    assert_response_conforms('delete', template, client.delete(f'/api/v1/patterns/{pid}/audio', headers=headers))
    db.delete_ad_pattern(pid)


def test_delete_profile_listening_matches_spec(seeded):
    from api import get_database
    client, headers = seeded
    db = get_database()
    db.create_podcast('conformance-listening', 'https://example.com/listening.xml', title='Listening')
    try:
        db.upsert_episode('conformance-listening', EPISODE_ID, title='Episode')
        profile_id = db.first_profile_id()
        listening_sync.sync(db, listening_sync.validate_request({
            'deviceId': 'conformance', 'clientTime': 1, 'progress': [{
                'slug': 'conformance-listening', 'episodeId': EPISODE_ID, 'positionSeconds': 5.0,
                'played': False, 'changedAt': 1}]}), 1, profile_id=profile_id)
        template = '/profiles/{profileId}/listening'
        resp = client.delete(f'/api/v1/profiles/{profile_id}/listening', headers=headers)
        assert resp.status_code == 204 and not resp.data
        assert_response_conforms('delete', template, client.delete(
            '/api/v1/profiles/999999/listening', headers=headers), status=404)
    finally:
        db.delete_podcast('conformance-listening')


@pytest.mark.parametrize('template', ECHO_PUTS)
def test_put_echoing_current_settings_matches_spec(seeded, template):
    client, headers = seeded
    current = client.get(f'/api/v1{template}', headers=headers).get_json()
    assert_response_conforms('put', template, client.put(f'/api/v1{template}', json=current, headers=headers))


def test_put_media_address_matches_spec(seeded):
    client, headers = seeded
    assert_response_conforms('put', '/settings/media-address', client.put(
        '/api/v1/settings/media-address', json={'mediaAddress': None, 'sendFeedKeys': False}, headers=headers))


@pytest.mark.parametrize('value', ['oldest_first', 'newest_first', 'queued', None])
def test_feed_queue_order_patch_and_get_match_spec(seeded, value):
    client, headers = seeded
    patched = client.patch(f'/api/v1/feeds/{SLUG}', json={'queueOrder': value}, headers=headers)
    assert_response_conforms('patch', '/feeds/{slug}', patched)
    fetched = client.get(f'/api/v1/feeds/{SLUG}', headers=headers)
    assert_response_conforms('get', '/feeds/{slug}', fetched)
    assert fetched.get_json()['queueOrder'] == value


def test_global_queue_order_put_and_get_match_spec(seeded):
    client, headers = seeded
    put = client.put('/api/v1/settings/ad-detection', json={'queueOrder': 'newest_first'}, headers=headers)
    assert_response_conforms('put', '/settings/ad-detection', put)
    got = client.get('/api/v1/settings', headers=headers)
    assert_response_conforms('get', '/settings', got)
    entry = got.get_json()['queueOrder']
    assert (entry['value'], entry['isDefault']) == ('newest_first', False)
    assert entry['options'] == ['queued', 'oldest_first', 'newest_first']


def _documented_properties(schema_name):
    return _spec()['components']['schemas'][schema_name]['properties']


def test_settings_defaults_document_the_fingerprint_and_queue_keys(seeded):
    client, headers = seeded
    defaults = client.get('/api/v1/settings', headers=headers).get_json()['defaults']
    served = {k for k in defaults if k.startswith(('fingerprint', 'queue'))}
    documented = set(_documented_properties('Settings')['defaults']['properties'])
    assert {'queueOrder', 'fingerprintEnabled'} <= served
    assert served <= documented, sorted(served - documented)


def test_health_checks_are_all_documented(seeded):
    client, _ = seeded
    served = set(client.get('/api/v1/health').get_json()['checks'])
    ok = _spec()['paths']['/health']['get']['responses']['200']['content']['application/json']['schema']
    documented = set(ok['properties']['checks']['properties'])
    assert served <= documented and 'queue_available' not in documented


def test_pattern_audio_removed_is_documented_as_served(seeded):
    client, headers = seeded
    response = client.get(f"/api/v1/patterns/{_SEEDED['pattern_id']}", headers=headers)
    assert response.get_json()['audio_removed'] in (0, 1)
    assert 'audio_removed' in _documented_properties('Pattern')
    assert_response_conforms('get', '/patterns/{pattern_id}', response)


def test_retry_ad_detection_success_names_the_served_fields(seeded):
    from unittest.mock import MagicMock, patch
    client, headers = seeded
    detector = MagicMock()
    detector.process_transcript.return_value = {'status': 'success', 'ads': [{'start': 1.0, 'end': 5.0}]}
    with patch('ad_detector.AdDetector', return_value=detector):
        response = client.post(f'/api/v1/feeds/{SLUG}/episodes/{EPISODE_ID}/retry-ad-detection', headers=headers)
    assert_response_conforms('post', '/feeds/{slug}/episodes/{episode_id}/retry-ad-detection', response)
    body = response.get_json()
    documented = _spec()['paths']['/feeds/{slug}/episodes/{episode_id}/retry-ad-detection']['post'][
        'responses']['200']['content']['application/json']['schema']['properties']
    assert body['adsFound'] == 1 and set(body) <= set(documented), set(body) - set(documented)
