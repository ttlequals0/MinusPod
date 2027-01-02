"""The direct feed mode: listed and refreshed, never downloaded or processed, served from the publisher."""
import re
from datetime import timedelta
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap
from tests.client_helpers import issue_device
from utils.episode_paths import episode_relative_path
from utils.time import utc_now

bootstrap('direct_feed_', secret_key='direct-feed-secret', passphrase='direct-feed-passphrase')

import database  # noqa: E402
import main_app.background as background  # noqa: E402
import main_app.feeds as feeds_mod  # noqa: E402
import main_app.processing as processing  # noqa: E402
import main_app.routes as routes_mod  # noqa: E402
from api import limiter  # noqa: E402
from api.feeds import _DIRECT_SUBSCRIBED_ONLY  # noqa: E402
from client_api.playback import show_key  # noqa: E402
from config import LANE_MAIN, PROCESSING_MODE_COLUMN_UPDATES  # noqa: E402
from database.podcasts import direct_mode_allowed  # noqa: E402
from main_app import app, db as app_db  # noqa: E402
from status_service import StatusService  # noqa: E402

DIRECT = 'direct-example'
STANDARD = 'standard-example'
IDS = ['dddddddddd01', 'dddddddddd02', 'dddddddddd03']
PROCESSED = 'dddddddddd09'
PUBLISHER = 'https://cdn.example.com/audio/{}.mp3'
AUDIO = b'ID3' + bytes(range(256)) * 8
GLOBAL_KEY = 'c' * 64
BASE = '/api/v1/client'
RFC822 = '%a, %d %b %Y %H:%M:%S +0000'

pytestmark = pytest.mark.usefixtures('no_feed_fetch')


def _rss(ages_hours, slug=DIRECT):
    now = utc_now()
    items = ''.join(
        f'<item><title>Episode {i}</title><guid>guid-{i}</guid>'
        f'<pubDate>{(now - timedelta(hours=age)).strftime(RFC822)}</pubDate>'
        f'<enclosure url="https://cdn.example.com/{slug}/ep-{i}.mp3?a=1&amp;b=2" length="{1000 + i}" type="audio/mpeg"/></item>'
        for i, age in enumerate(ages_hours))
    return (f'<?xml version="1.0"?><rss version="2.0"><channel><title>Show</title>'
            f'<link>https://example.com/show</link><description>d</description>{items}</channel></rss>')


def _refresh(slug, body):
    with patch.object(feeds_mod.rss_parser, 'fetch_feed_conditional', return_value=(body, None, None)), \
            patch.object(feeds_mod.storage, 'download_artwork'):
        return feeds_mod.refresh_rss_feed(slug, f'https://example.com/{slug}.xml', force=True)


def _queue(db):
    return [tuple(r) for r in db.get_connection().execute(
        'SELECT p.slug, q.episode_id, q.status FROM auto_process_queue q JOIN podcasts p ON p.id = q.podcast_id')]


def _ledger(db):
    return [dict(r) for r in db.get_connection().execute('SELECT * FROM client_processing_requests')]


def _clean(conn):
    for table in ('auto_process_queue', 'client_processing_requests', 'device_tokens', 'auth_failures', 'api_tokens'):
        conn.execute(f'DELETE FROM {table}')  # noqa: S608
    conn.execute("DELETE FROM profiles WHERE username != 'owner'")
    conn.commit()


@pytest.fixture
def db(preserve_setting):
    database.Database._instance = app_db
    d = app_db
    for key in ('auto_process_enabled', 'dormant_feed_days', 'feed_add_backfill_count', 'feed_auth_enabled',
                'feed_auth_key', 'app_password', 'client_requests_per_day'):
        preserve_setting(key)
    d.set_setting('auto_process_enabled', 'true', is_default=False)
    d.set_setting('dormant_feed_days', '0', is_default=False)
    d.set_setting('feed_add_backfill_count', '0', is_default=False)
    d.set_setting('feed_auth_enabled', 'false', is_default=False)
    d.set_setting('client_requests_per_day', '50', is_default=False)
    d.set_setting('app_password', '')
    _clean(d.get_connection())
    for slug in (DIRECT, STANDARD):
        if d.get_podcast_row(slug):
            d.delete_podcast(slug)
        d.create_podcast(slug, f'https://example.com/{slug}.xml', 'Example', backfill_pending=True)
        for i, ident in enumerate(IDS):
            d.upsert_episode(slug, ident, title=f'Episode {ident}', original_url=PUBLISHER.format(ident),
                             published_at=f'2026-03-{10 - i:02d}T00:00:00Z', status='discovered')
    d.update_podcast(DIRECT, **PROCESSING_MODE_COLUMN_UPDATES['direct'])
    feeds_mod.invalidate_feed_cache()
    app.config['TESTING'] = True
    limiter.enabled = False
    yield d
    limiter.enabled = True
    limiter.reset()
    _clean(d.get_connection())
    for slug in (DIRECT, STANDARD):
        d.delete_podcast(slug)
        StatusService().remove_feed_from_queue(slug)
    feeds_mod.invalidate_feed_cache()


@pytest.fixture
def client():
    return app.test_client()


@pytest.fixture
def admin(client):
    with client.session_transaction() as sess:
        sess['authenticated'] = True
    client.get('/api/v1/auth/status')
    cookie = client.get_cookie('minuspod_csrf')
    client.csrf = {'X-CSRF-Token': cookie.value} if cookie else {}
    return client


# --- refresh and queueing ----------------------------------------------------------

def test_a_refresh_lists_the_episodes_and_queues_nothing(db):
    db.update_podcast(DIRECT, auto_process_override='true')
    outcome = _refresh(DIRECT, _rss([1, 2]))
    assert outcome.success
    assert {e['episode_id'] for e in db.get_episodes(DIRECT)[0]} >= set(IDS)
    assert len(db.get_episodes(DIRECT)[0]) == 5
    assert _queue(db) == []
    assert db.get_podcast_row(DIRECT)['backfill_pending'] == 1


def test_the_same_refresh_queues_on_a_standard_feed(db):
    _refresh(STANDARD, _rss([1, 2], STANDARD))
    assert {row[0] for row in _queue(db)} == {STANDARD}


def test_a_direct_feed_has_no_auto_process(db):
    db.update_podcast(DIRECT, auto_process_override='true')
    assert db.auto_process_block(DIRECT) == 'direct'
    assert not db.is_auto_process_enabled_for_podcast(DIRECT)


def test_every_queue_insert_refuses_a_direct_feed(db):
    episode = {'episode_id': IDS[0], 'original_url': PUBLISHER.format(IDS[0]), 'title': 'T', 'published_at': None,
               'description': None, 'priority': 0}
    assert db.queue_episode_for_processing(DIRECT, IDS[0], PUBLISHER.format(IDS[0])) is None
    assert db.queue_episodes_for_processing(DIRECT, [episode]) == set()
    assert db.upsert_episode_for_processing(DIRECT, IDS[0], PUBLISHER.format(IDS[0])) is None
    assert _queue(db) == []
    assert db.queue_episode_for_processing(STANDARD, IDS[0], PUBLISHER.format(IDS[0])) is not None


def test_a_row_queued_before_the_switch_is_closed_unrun_and_its_episode_reset(db):
    db.update_podcast(DIRECT, **PROCESSING_MODE_COLUMN_UPDATES['standard'])
    db.upsert_episode_for_processing(DIRECT, IDS[0], PUBLISHER.format(IDS[0]))
    db.upsert_episode(DIRECT, IDS[0], status='pending', reprocess_requested_at='2026-03-10T00:00:00Z')
    db.update_podcast(DIRECT, **PROCESSING_MODE_COLUMN_UPDATES['direct'])
    db.get_connection().execute("UPDATE auto_process_queue SET status = 'processing'")
    db.get_connection().commit()
    claim = {'id': _queue_id(db), 'podcast_slug': DIRECT, 'episode_id': IDS[0],
             'original_url': PUBLISHER.format(IDS[0]), 'title': 'T'}
    with patch('main_app.processing.start_background_processing') as start:
        assert background._run_claimed_episode(claim, set(), LANE_MAIN) == 'skipped'
    start.assert_not_called()
    assert db.get_episode(DIRECT, IDS[0])['status'] == 'discovered'
    assert _queue(db) == [(DIRECT, IDS[0], 'completed')]


def _queue_id(db):
    return db.get_connection().execute('SELECT id FROM auto_process_queue').fetchone()['id']


def test_starting_a_run_for_a_direct_feed_is_refused_before_any_queue_is_touched(db):
    with patch.object(processing, 'ProcessingQueue') as queue:
        started, reason = processing.start_background_processing(
            DIRECT, IDS[0], PUBLISHER.format(IDS[0]), 'T', 'Example', None, None)
    assert (started, reason) == (False, 'direct_feed')
    queue.return_value.acquire.assert_not_called()


# --- actions a mode does not allow ----------------------------------------------------

def _post(client, path, body=None):
    return client.post(f'/api/v1{path}', json=body if body is not None else {}, headers=client.csrf)


REFUSED = [
    ('reprocess', lambda s: (f'/feeds/{s}/episodes/{IDS[0]}/reprocess', {})),
    ('reprocess-full', lambda s: (f'/episodes/{s}/{IDS[0]}/reprocess', {'mode': 'full'})),
    ('reprocess-llm', lambda s: (f'/episodes/{s}/{IDS[0]}/reprocess', {'mode': 'llm'})),
    ('reprocess-recut', lambda s: (f'/episodes/{s}/{IDS[0]}/reprocess', {'mode': 'recut'})),
    ('reprocess-streaming', lambda s: (f'/episodes/{s}/{IDS[0]}/reprocess', {'mode': 'streaming'})),
    ('reprocess-all', lambda s: (f'/feeds/{s}/reprocess-all', {})),
    ('bulk-process', lambda s: (f'/feeds/{s}/episodes/bulk', {'action': 'process', 'episodeIds': IDS})),
    ('bulk-reprocess', lambda s: (f'/feeds/{s}/episodes/bulk', {'action': 'reprocess', 'episodeIds': IDS})),
    ('bulk-reprocess-full', lambda s: (f'/feeds/{s}/episodes/bulk', {'action': 'reprocess_full', 'episodeIds': IDS})),
    ('bulk-reprocess-llm', lambda s: (f'/feeds/{s}/episodes/bulk', {'action': 'reprocess_llm', 'episodeIds': IDS})),
    ('passthrough-on', lambda s: (f'/feeds/{s}/episodes/passthrough', {'enabled': True, 'episodeIds': IDS})),
    ('retry-ad-detection', lambda s: (f'/feeds/{s}/episodes/{IDS[0]}/retry-ad-detection', {})),
    ('rerender-segments', lambda s: (f'/feeds/{s}/rerender-segments', {})),
]


@pytest.mark.parametrize('name,build', REFUSED, ids=[n for n, _ in REFUSED])
def test_a_processing_action_on_a_direct_feed_is_a_409_that_queues_nothing(db, admin, name, build):
    path, body = build(DIRECT)
    response = _post(admin, path, body)
    assert response.status_code == 409, response.get_json()
    assert 'direct' in response.get_json()['error']
    assert _queue(db) == []
    assert {db.get_episode(DIRECT, i)['status'] for i in IDS} == {'discovered'}


@pytest.mark.parametrize('name,build', [r for r in REFUSED if r[0] not in ('retry-ad-detection', 'rerender-segments')],
                         ids=[n for n, _ in REFUSED if n not in ('retry-ad-detection', 'rerender-segments')])
def test_the_same_action_on_a_standard_feed_is_not_refused_for_its_mode(db, admin, name, build):
    path, body = build(STANDARD)
    with patch('main_app.processing.start_background_processing', return_value=(False, 'queue_busy')):
        response = _post(admin, path, body)
    assert 'direct' not in str((response.get_json() or {}).get('error', ''))


def test_deleting_and_clearing_the_passthrough_flag_stay_open_on_a_direct_feed(db, admin):
    assert _post(admin, f'/feeds/{DIRECT}/episodes/passthrough', {'enabled': False, 'episodeIds': IDS}).status_code == 200
    assert _post(admin, f'/feeds/{DIRECT}/episodes/bulk', {'action': 'delete', 'episodeIds': IDS[:1]}).status_code == 200


# --- the mode through the admin API ------------------------------------------------------

def test_the_preset_writes_the_columns_and_any_other_preset_undoes_it(db, admin):
    db.update_podcast(STANDARD, passthrough_enabled=1)
    with patch('main_app.feeds.refresh_rss_feed') as refresh:
        response = admin.patch(f'/api/v1/feeds/{STANDARD}', json={'processingMode': 'direct'}, headers=admin.csrf)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()['processingMode'] == 'direct'
    row = db.get_podcast_row(STANDARD)
    assert (row['direct_enabled'], row['passthrough_enabled'], row['skip_ad_detection'], row['detection_mode']) == (1, 0, 0, None)
    assert refresh.call_args.kwargs['force'] is True
    assert admin.get(f'/api/v1/feeds/{STANDARD}').get_json()['processingMode'] == 'direct'
    with patch('main_app.feeds.refresh_rss_feed') as refresh:
        back = admin.patch(f'/api/v1/feeds/{STANDARD}', json={'processingMode': 'keep_content'}, headers=admin.csrf)
    assert back.get_json()['processingMode'] == 'keep_content'
    assert db.get_podcast_row(STANDARD)['direct_enabled'] == 0
    refresh.assert_called_once()


def test_a_change_between_two_processing_modes_does_not_rerender(db, admin):
    with patch('main_app.feeds.refresh_rss_feed') as refresh:
        admin.patch(f'/api/v1/feeds/{STANDARD}', json={'processingMode': 'skip_detection'}, headers=admin.csrf)
    refresh.assert_not_called()


def test_the_legacy_per_field_writes_keep_working_on_a_standard_feed(db, admin):
    response = admin.patch(f'/api/v1/feeds/{STANDARD}', json={'passthroughEnabled': True}, headers=admin.csrf)
    assert response.status_code == 200
    assert response.get_json()['processingMode'] == 'passthrough'


def test_direct_is_for_subscribed_feeds_only(db, admin):
    db.create_podcast('direct-local', 'local://direct-local', 'Archive', feed_type='local')
    try:
        response = admin.patch('/api/v1/feeds/direct-local', json={'processingMode': 'direct'}, headers=admin.csrf)
        assert response.status_code == 400
        assert db.get_podcast_row('direct-local')['direct_enabled'] in (0, None)
    finally:
        db.delete_podcast('direct-local')


@pytest.mark.parametrize('feed_type,allowed', [('subscribed', True), ('local', False), ('recents', False), ('youtube', False)])
def test_direct_mode_allowed_is_reported_for_each_feed_kind_and_matches_the_patch(db, admin, feed_type, allowed):
    slug = f'kind-{feed_type}'
    db.create_podcast(slug, f'https://example.com/{slug}.xml', 'Kind', feed_type=feed_type, follow=False)
    try:
        listed = next(f for f in admin.get('/api/v1/feeds', headers=admin.csrf).get_json()['feeds'] if f['slug'] == slug)
        detail = admin.get(f'/api/v1/feeds/{slug}', headers=admin.csrf).get_json()
        assert listed['directModeAllowed'] is allowed and detail['directModeAllowed'] is allowed
        assert direct_mode_allowed(db.get_podcast_row(slug)) is allowed
        response = admin.patch(f'/api/v1/feeds/{slug}', json={'processingMode': 'direct'}, headers=admin.csrf)
        assert (response.status_code == 200) is allowed
        if not allowed and feed_type != 'recents':
            assert response.get_json()['error'] == _DIRECT_SUBSCRIBED_ONLY
    finally:
        db.delete_podcast(slug)


def test_a_feed_can_be_added_as_direct(db, admin):
    with patch('api.feeds.validate_feed_source_url'), patch('main_app.feeds.refresh_rss_feed'):
        response = admin.post('/api/v1/feeds', json={'sourceUrl': 'https://feeds.example.com/new.xml', 'slug': 'added-direct',
                                                     'processingMode': 'direct'}, headers=admin.csrf)
    try:
        assert response.status_code == 201, response.get_json()
        assert db.get_podcast_row('added-direct')['direct_enabled'] == 1
    finally:
        db.delete_podcast('added-direct')


def test_a_youtube_feed_cannot_be_added_as_direct(db, admin):
    db.set_setting('youtube_enabled', 'true', is_default=False)
    response = admin.post('/api/v1/feeds', json={
        'feedType': 'youtube', 'sourceKind': 'playlist', 'sourceId': 'PLbh0Jamvptwfp_qc439PLuyKJ-tWUt555',
        'title': 'Direct Playlist', 'processingMode': 'direct'}, headers=admin.csrf)
    assert response.status_code == 400
    assert db.get_podcast_by_slug('direct-playlist') is None


# --- the served feed ----------------------------------------------------------------------

def _served(slug, *, direct):
    """The cached feed for `slug` rendered from one canned upstream body."""
    body = _rss([1, 2, 3], 'shared')
    db = feeds_mod.db
    db.update_podcast(slug, **PROCESSING_MODE_COLUMN_UPDATES['direct' if direct else 'standard'])
    podcast = db.get_podcast_by_slug(slug)
    feeds_mod._render_and_save_served_rss(slug, body, feeds_mod.rss_parser.parse_feed(body, source=slug), podcast)
    return feeds_mod.storage.get_rss(slug)


ENCLOSURE = re.compile(r'^\s*<enclosure [^>]*/>$', re.M)


def test_the_served_feed_differs_only_in_its_enclosures(db):
    standard = _served(DIRECT, direct=False)
    direct = _served(DIRECT, direct=True)
    assert ENCLOSURE.sub('', standard) == ENCLOSURE.sub('', direct.replace(' mode=direct', ''))
    assert len(ENCLOSURE.findall(direct)) == len(ENCLOSURE.findall(standard)) == 3


def test_direct_enclosures_keep_the_publishers_url_type_and_length(db):
    standard = _served(DIRECT, direct=False)
    direct = _served(DIRECT, direct=True)
    for i in range(3):
        assert (f'<enclosure url="https://cdn.example.com/shared/ep-{i}.mp3?a=1&amp;b=2" type="audio/mpeg" '
                f'length="{1000 + i}" />') in direct
    assert '/episodes/' not in ' '.join(ENCLOSURE.findall(direct))
    assert 'key=' not in ' '.join(ENCLOSURE.findall(direct))
    assert all(f'/episodes/{DIRECT}/' in line for line in ENCLOSURE.findall(standard))


def test_a_direct_render_keeps_a_publishers_enclosure_type(db):
    body = _rss([1], 'shared').replace('type="audio/mpeg"', 'type="audio/x-m4a"')
    db_ = feeds_mod.db
    podcast = db_.get_podcast_by_slug(DIRECT)
    feeds_mod._render_and_save_served_rss(DIRECT, body, feeds_mod.rss_parser.parse_feed(body, source=DIRECT), podcast)
    assert 'type="audio/x-m4a"' in feeds_mod.storage.get_rss(DIRECT)


def test_processed_audio_left_on_disk_is_not_listed_by_a_direct_feed(db):
    _processed(db, PROCESSED)
    direct = _served(DIRECT, direct=True)
    assert PROCESSED not in direct
    assert f'/episodes/{DIRECT}/' not in ' '.join(ENCLOSURE.findall(direct))


def test_switching_to_direct_rerenders_the_cached_feed(db, admin):
    _served(STANDARD, direct=False)
    feeds_mod.storage.get_rss(STANDARD)
    with patch('main_app.feeds.refresh_rss_feed') as refresh:
        admin.patch(f'/api/v1/feeds/{STANDARD}', json={'processingMode': 'direct'}, headers=admin.csrf)
    assert refresh.call_args.args[0] == STANDARD and refresh.call_args.kwargs['force'] is True


# --- the audio route ----------------------------------------------------------------------

def _processed(db, ident):
    db.upsert_episode(DIRECT, ident, title='Old cut', original_url=PUBLISHER.format(ident), status='discovered')
    db.upsert_episode(DIRECT, ident, status='processed', processed_version=1, processed_file=episode_relative_path(ident, 1),
                      new_duration=100.0, published_at='2026-01-01T00:00:00Z')


def _audio(client, slug, episode_id, method='get', **kwargs):
    feed_map = {slug: {'in': f'https://example.com/{slug}.xml', 'out': slug}}
    with patch('main_app.routes.get_feed_map', return_value=feed_map), patch('utils.url.resolve_and_check'):
        return getattr(client, method)(f'/episodes/{slug}/{episode_id}.mp3', **kwargs)


@pytest.mark.parametrize('method', ['get', 'head'])
def test_the_audio_route_answers_302_to_the_publisher_and_starts_nothing(db, client, method):
    with patch('main_app.processing.start_background_processing') as start:
        response = _audio(client, DIRECT, IDS[0], method)
    assert response.status_code == 302
    assert response.headers['Location'] == PUBLISHER.format(IDS[0])
    start.assert_not_called()
    assert _queue(db) == []
    assert db.get_episode(DIRECT, IDS[0])['status'] == 'discovered'


def test_processed_audio_on_disk_is_not_served_from_a_direct_feed(db, client):
    _processed(db, PROCESSED)
    path = routes_mod.storage.get_episode_path(DIRECT, PROCESSED, version=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(AUDIO)
    response = _audio(client, DIRECT, PROCESSED)
    assert response.status_code == 302 and response.headers['Location'] == PUBLISHER.format(PROCESSED)
    assert path.read_bytes() == AUDIO
    db.update_podcast(DIRECT, **PROCESSING_MODE_COLUMN_UPDATES['standard'])
    assert _audio(client, DIRECT, PROCESSED).get_data() == AUDIO
    assert _queue(db) == []


def test_an_episode_the_server_has_not_listed_yet_still_redirects_from_the_feed_map(db, client):
    ep = {'url': PUBLISHER.format('eeeeeeeeeeee'), 'title': 'New', 'description': '', 'artwork_url': None, 'published': None}
    feed_map = {DIRECT: {'in': 'https://example.com/direct.xml', 'out': DIRECT}}
    with patch('main_app.routes.get_feed_map', return_value=feed_map), patch('utils.url.resolve_and_check'), \
            patch('main_app.routes._lookup_episode', return_value=(ep, 'Show')):
        response = client.get(f'/episodes/{DIRECT}/eeeeeeeeeeee.mp3')
    assert response.status_code == 302 and response.headers['Location'] == ep['url']


@pytest.mark.parametrize('target', [
    'file:///etc/passwd', 'ftp://example.com/a.mp3', 'javascript:alert(1)', 'http://127.0.0.1/a.mp3',
    'http://192.168.1.5/a.mp3', 'http://localhost/a.mp3', 'https://example.com/a b.mp3', '', 'data:audio/mp3;base64,AAAA',
])
def test_a_publisher_url_that_fails_validation_is_never_redirected_to(db, client, target):
    db.get_connection().execute('UPDATE episodes SET original_url = ? WHERE episode_id = ?', (target, IDS[0]))
    db.get_connection().commit()
    feed_map = {DIRECT: {'in': 'https://example.com/direct.xml', 'out': DIRECT}}
    with patch('main_app.routes.get_feed_map', return_value=feed_map), \
            patch('main_app.routes._lookup_episode', return_value=(None, 'Show')), \
            patch('main_app.processing.start_background_processing') as start:
        response = client.get(f'/episodes/{DIRECT}/{IDS[0]}.mp3')
    assert response.status_code == 404
    assert 'Location' not in response.headers
    start.assert_not_called()


def test_a_direct_audio_request_leaves_the_daily_request_ledger_alone(db, client):
    db.set_setting('feed_auth_enabled', 'true', is_default=False)
    db.set_setting('feed_auth_key', GLOBAL_KEY, is_default=False)
    key = issue_device(db, db.first_profile_id(), 'phone')['feed_key']
    with patch('main_app.processing.start_background_processing', return_value=(True, None)) as start:
        response = _audio(client, DIRECT, IDS[0], query_string={'key': key})
        assert response.status_code == 302
        assert _ledger(db) == []
        start.assert_not_called()
        control = _audio(client, STANDARD, IDS[0], query_string={'key': key})
    assert control.status_code == 503
    assert [r['counted'] for r in _ledger(db)] == [1]
    assert db.requests_used_today(db.first_profile_id()) == 1


def test_transcript_and_chapters_answer_as_for_any_unprocessed_episode(db, client):
    for suffix in (f'{IDS[0]}.vtt', f'{IDS[0]}/chapters.json'):
        direct = client.get(f'/episodes/{DIRECT}/{suffix}')
        standard = client.get(f'/episodes/{STANDARD}/{suffix}')
        assert direct.status_code == standard.status_code == 404


# --- the client playback object -----------------------------------------------------------

@pytest.fixture
def headers(db):
    return {'Authorization': f"Bearer {issue_device(db, db.first_profile_id(), 'phone', app_id='app.example.player')['token']}"}


def test_the_playback_object_reports_direct_with_the_publisher_address_only(db, client, headers):
    db.upsert_episode(DIRECT, IDS[1], status='processed', processed_version=2,
                      processed_file=episode_relative_path(IDS[1], 2), new_duration=90.0, original_duration=100.0)
    response = client.get(f'{BASE}/feeds/{DIRECT}/episodes', headers=headers)
    assert response.status_code == 200
    by_id = {e['episodeId']: e['playback'] for e in response.get_json()['episodes']}
    assert set(by_id) == set(IDS)
    for ident, playback in by_id.items():
        assert playback['state'] == 'direct'
        assert playback['publisherAudioUrl'] == PUBLISHER.format(ident)
        assert not playback.get('audioUrl')
        assert 'mediaVersion' not in playback and 'durationSeconds' not in playback
    single = client.get(f'{BASE}/feeds/{DIRECT}/episodes/{IDS[0]}/playback', headers=headers)
    assert single.status_code == 200 and single.get_json()['playback']['state'] == 'direct'


def test_a_standard_feed_still_reports_its_own_state(db, client, headers):
    response = client.get(f'{BASE}/feeds/{STANDARD}/episodes', headers=headers)
    assert {e['playback']['state'] for e in response.get_json()['episodes']} == {'not_requested'}


def test_the_prepare_route_does_not_queue_or_count_a_direct_episode(db, client, headers):
    key = show_key(db.get_podcast_row(DIRECT))
    response = client.post(f'{BASE}/episodes/prepare', headers=headers, json={
        'episodes': [{'showKey': key, 'episodeId': IDS[0]}]})
    assert response.status_code == 202
    assert response.get_json()['episodes'][0]['playback']['state'] == 'direct'
    assert response.get_json()['requestsRemainingToday'] == 50
    assert _queue(db) == [] and _ledger(db) == []
    assert db.get_episode(DIRECT, IDS[0])['status'] == 'discovered'
    latest = client.post(f'{BASE}/episodes/prepare', headers=headers, json={'showKey': key, 'latest': 2})
    assert {e['playback']['state'] for e in latest.get_json()['episodes']} == {'direct'}
    assert _queue(db) == [] and _ledger(db) == []


def test_streaming_is_never_offered_for_a_direct_feed(db):
    import streaming_jit
    row = db.get_podcast_by_slug(DIRECT)
    episode = db.get_episode(DIRECT, IDS[0])
    with patch.object(streaming_jit, 'resolve_stream_slots', return_value=2), \
            patch.object(streaming_jit, '_llm_is_disabled', return_value=False), \
            patch.object(streaming_jit, 'streaming_enabled', return_value=True):
        assert streaming_jit.stream_eligible(db, row, episode, relay=False) is False
        assert streaming_jit.stream_eligible(db, {**row, 'direct_enabled': 0}, episode, relay=False) is True


