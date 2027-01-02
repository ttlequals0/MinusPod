"""Followed shows: the table, its queries, the upgrade step and the first profile's follow of every new feed."""
import io
import sqlite3
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('profile_follows_')

import config_transfer  # noqa: E402
from database import Database  # noqa: E402
from database.follows import ROUTE_DIRECT, ROUTE_MINUSPOD  # noqa: E402
from database.podcasts import RECENTS_SLUG  # noqa: E402
from tests.unit.test_config_transfer import _document, _feed  # noqa: E402

GATE = 'first_profile_follows_v1'


def _reset():
    Database._instance = None  # type: ignore[attr-defined]


@pytest.fixture(autouse=True)
def _clean():
    _reset()
    yield
    _reset()


def _second_profile(db, username='second.user'):
    return db.create_profile(username, 'Second')['id']


# --- the table and its queries ----------------------------------------------

def test_follow_is_idempotent_and_reports_whether_it_was_new(temp_db):
    db = temp_db
    pid = db.create_podcast('example-show', 'https://example.com/a.xml', 'Example', follow=False)
    profile = _second_profile(db)
    assert db.follow_show(profile, pid, ROUTE_DIRECT) is True
    assert db.follow_show(profile, pid, ROUTE_MINUSPOD) is False
    assert db.list_profile_follows(profile)[0]['route'] == ROUTE_DIRECT


def test_unfollow_and_is_following(temp_db):
    db = temp_db
    pid = db.create_podcast('example-show', 'https://example.com/a.xml', 'Example', follow=False)
    profile = _second_profile(db)
    assert not (db.get_profile_follow(profile, pid) is not None)
    db.follow_show(profile, pid)
    assert (db.get_profile_follow(profile, pid) is not None)
    assert db.unfollow_show(profile, pid) is True
    assert db.unfollow_show(profile, pid) is False
    assert not (db.get_profile_follow(profile, pid) is not None)


def test_set_route_changes_only_an_existing_follow(temp_db):
    db = temp_db
    pid = db.create_podcast('example-show', 'https://example.com/a.xml', 'Example', follow=False)
    profile = _second_profile(db)
    assert db.set_follow_route(profile, pid, ROUTE_DIRECT) is False
    db.follow_show(profile, pid, ROUTE_MINUSPOD)
    assert db.set_follow_route(profile, pid, ROUTE_DIRECT) is True
    assert db.list_profile_follows(profile)[0]['route'] == ROUTE_DIRECT


def test_an_unknown_route_is_refused_before_any_write(temp_db):
    db = temp_db
    pid = db.create_podcast('example-show', 'https://example.com/a.xml', 'Example', follow=False)
    profile = _second_profile(db)
    with pytest.raises(ValueError):
        db.follow_show(profile, pid, 'elsewhere')
    db.follow_show(profile, pid)
    with pytest.raises(ValueError):
        db.set_follow_route(profile, pid, 'elsewhere')
    with pytest.raises(sqlite3.IntegrityError):
        db.get_connection().execute(
            "INSERT INTO profile_follows (profile_id, podcast_id, route, created_at) VALUES (?, ?, 'x', 't')",
            (_second_profile(db, 'third.user'), pid))


def test_follower_counts_cover_every_id_in_one_query(temp_db):
    db = temp_db
    ids = [db.create_podcast(f'show-{n}', f'https://example.com/{n}.xml', follow=False) for n in range(3)]
    a, b = _second_profile(db), _second_profile(db, 'third.user')
    db.follow_show(a, ids[0])
    db.follow_show(b, ids[0])
    db.follow_show(a, ids[1])
    statements = []
    db.get_connection().set_trace_callback(statements.append)
    counts = db.get_follower_counts(ids + [ids[0], 999999])
    db.get_connection().set_trace_callback(None)
    assert counts == {ids[0]: 2, ids[1]: 1, ids[2]: 0, 999999: 0}
    assert len([s for s in statements if 'profile_follows' in s]) == 1


def test_unfollowed_ids(temp_db):
    db = temp_db
    followed = db.create_podcast('followed', 'https://example.com/a.xml', follow=False)
    lonely = db.create_podcast('lonely', 'https://example.com/b.xml', follow=False)
    db.follow_show(_second_profile(db), followed)
    assert db.get_unfollowed_podcast_ids() == {lonely}


def test_deleting_a_profile_or_a_feed_removes_its_follows(temp_db):
    db = temp_db
    pid = db.create_podcast('example-show', 'https://example.com/a.xml', follow=False)
    profile = _second_profile(db)
    db.follow_show(profile, pid)
    db.delete_profile(profile)
    assert db.get_follower_counts([pid]) == {pid: 0}
    other = _second_profile(db, 'third.user')
    db.follow_show(other, pid)
    db.delete_podcast('example-show')
    assert db.list_profile_follows(other) == []


def test_the_follower_index_exists(temp_db):
    names = {r['name'] for r in temp_db.get_connection().execute("PRAGMA index_list(profile_follows)")}
    assert 'idx_profile_follows_podcast' in names


# --- the upgrade step ---------------------------------------------------------

def _pre_change_database(tmp_path, feeds=4):
    """A database as the build before this one left it: no follows table, no direct column, no key index."""
    _reset()
    db = Database(data_dir=str(tmp_path))
    for n in range(feeds):
        db.create_podcast(f'feed-{n}', f'https://example.com/{n}.xml', f'Feed {n}', follow=False)
    db.create_profile('second.user', 'Second')
    conn = db.get_connection()
    conn.execute('DROP TABLE profile_follows')
    conn.execute('DROP INDEX idx_podcasts_source_guid')
    conn.execute('ALTER TABLE podcasts DROP COLUMN direct_enabled')
    conn.execute('DELETE FROM schema_migrations WHERE name = ?', (GATE,))
    conn.commit()
    podcasts = [tuple(r) for r in conn.execute('SELECT id, slug, source_url FROM podcasts ORDER BY id')]
    _reset()
    return podcasts


def test_first_profile_follows_every_existing_feed_through_minuspod(tmp_path):
    podcasts = _pre_change_database(tmp_path, feeds=4)
    db = Database(data_dir=str(tmp_path))
    first = db.first_profile_id()
    second = next(p['id'] for p in db.list_profiles() if p['username'] == 'second.user')
    assert first != second
    assert {(f['podcast_id'], f['route']) for f in db.list_profile_follows(first)} == {
        (pid, ROUTE_MINUSPOD) for pid, _, _ in podcasts}
    assert len(podcasts) == 4
    assert db.list_profile_follows(second) == []
    assert db.get_connection().execute('SELECT 1 FROM schema_migrations WHERE name = ?', (GATE,)).fetchone()
    assert [tuple(r) for r in db.get_connection().execute('SELECT id, slug, source_url FROM podcasts ORDER BY id')] == podcasts


def test_the_upgrade_adds_the_column_and_the_index_without_touching_rows(tmp_path):
    _pre_change_database(tmp_path)
    db = Database(data_dir=str(tmp_path))
    conn = db.get_connection()
    assert {r['direct_enabled'] for r in conn.execute('SELECT direct_enabled FROM podcasts')} == {0}
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'idx_podcasts_source_guid'").fetchone()


def test_the_upgrade_runs_once_and_keeps_a_later_unfollow(tmp_path):
    podcasts = _pre_change_database(tmp_path, feeds=2)
    db = Database(data_dir=str(tmp_path))
    first = db.first_profile_id()
    db.unfollow_show(first, podcasts[0][0])
    _reset()
    again = Database(data_dir=str(tmp_path))
    assert [f['podcast_id'] for f in again.list_profile_follows(first)] == [podcasts[1][0]]


def test_the_upgrade_does_not_duplicate_a_follow_made_before_it_ran(tmp_path):
    podcasts = _pre_change_database(tmp_path, feeds=2)
    conn = sqlite3.connect(str(tmp_path / 'podcast.db'))
    conn.execute("CREATE TABLE profile_follows (profile_id INTEGER NOT NULL, podcast_id INTEGER NOT NULL, "
                 "route TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (profile_id, podcast_id))")
    conn.execute("INSERT INTO profile_follows VALUES (1, ?, 'direct', 'earlier')", (podcasts[0][0],))
    conn.commit()
    conn.close()
    db = Database(data_dir=str(tmp_path))
    follows = {f['podcast_id']: f['route'] for f in db.list_profile_follows(1)}
    assert follows == {podcasts[0][0]: 'direct', podcasts[1][0]: ROUTE_MINUSPOD}


def test_a_fresh_database_gets_the_table_the_gate_and_no_rows(tmp_path):
    _reset()
    db = Database(data_dir=str(tmp_path))
    conn = db.get_connection()
    assert conn.execute('SELECT COUNT(*) FROM profile_follows').fetchone()[0] == 0
    assert conn.execute('SELECT 1 FROM schema_migrations WHERE name = ?', (GATE,)).fetchone()
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'idx_podcasts_source_guid'").fetchone()
    pid = db.create_podcast('first-feed', 'https://example.com/a.xml')
    assert [(f['podcast_id'], f['route']) for f in db.list_profile_follows(db.first_profile_id())] == [(pid, ROUTE_MINUSPOD)]


# --- the first profile follows every feed added outside the client API --------

def _follows(db, slug):
    row = db.get_podcast_row(slug)
    return None if row is None else [
        f['route'] for f in db.list_profile_follows(db.first_profile_id()) if f['podcast_id'] == row['id']]


def _authed(client):
    with client.session_transaction() as sess:
        sess['authenticated'] = True
    client.get('/api/v1/auth/status')


def _csrf(client):
    for cookie in client._cookies.values():
        if cookie.key == 'minuspod_csrf':
            return {'X-CSRF-Token': cookie.value}
    return {}


def _add_subscribed(client, db):
    with patch('api.feeds.validate_feed_source_url'), patch('main_app.feeds.refresh_rss_feed'):
        resp = client.post('/api/v1/feeds', json={'sourceUrl': 'https://feeds.example.com/new.xml', 'slug': 'follow-subscribed'},
                           headers=_csrf(client))
    return resp, 'follow-subscribed'


def _add_youtube(client, db):
    db.set_setting('youtube_enabled', 'true', is_default=False)
    with patch('main_app.feeds.refresh_single_feed', return_value=True), patch('api.feeds.get_storage') as storage:
        storage.return_value.download_artwork.return_value = True
        resp = client.post('/api/v1/feeds', json={
            'feedType': 'youtube', 'sourceKind': 'playlist', 'sourceId': 'PLbh0Jamvptwfp_qc439PLuyKJ-tWUt444',
            'title': 'Follow Playlist'}, headers=_csrf(client))
    return resp, resp.get_json().get('slug')


def _add_local(client, db):
    resp = client.post('/api/v1/feeds', json={'feedType': 'local', 'title': 'Follow Local'}, headers=_csrf(client))
    return resp, resp.get_json().get('slug')


def _add_recents(client, db):
    resp = client.post('/api/v1/feeds', json={'feedType': 'recents'}, headers=_csrf(client))
    return resp, RECENTS_SLUG


def _import_opml(client, db):
    opml = (b'<?xml version="1.0"?><opml version="2.0"><body>'
            b'<outline text="Follow Opml" xmlUrl="https://example.com/opml.xml"/></body></opml>')
    with patch('api.feeds.validate_feed_source_url'), patch('main_app.feeds.refresh_rss_feed'):
        resp = client.post('/api/v1/feeds/import-opml', data={'opml': (io.BytesIO(opml), 'feeds.opml')},
                           headers=_csrf(client), content_type='multipart/form-data')
    return resp, 'follow-opml'


def _add_oneoff(client, db):
    from youtube.discovery import _ids
    db.set_setting('youtube_enabled', 'true', is_default=False)
    video = {
        'id': _ids.generate_episode_id('https://www.youtube.com/watch?v=aaaaaaaaaaa', 'yt:aaaaaaaaaaa'),
        'video_id': 'aaaaaaaaaaa', 'url': 'https://www.youtube.com/watch?v=aaaaaaaaaaa', 'title': 'Video',
        'published': '2026-01-01T00:00:00Z', 'description': 'About', 'artwork_url': None, 'episode_number': None,
        'rss_duration': 600.0, 'upstream_chapters_url': None, 'upstream_transcript_url': None,
        'upstream_transcript_type': None, 'author': 'Example Channel'}
    with patch('api.youtube.discovery.fetch_one_off', return_value=video):
        resp = client.post('/api/v1/youtube/one-offs', json={'url': 'https://youtu.be/aaaaaaaaaaa'}, headers=_csrf(client))
    return resp, 'one-offs'


@pytest.mark.parametrize('add', [_add_subscribed, _add_youtube, _add_local, _add_recents, _import_opml, _add_oneoff],
                         ids=['subscribed', 'youtube', 'local', 'recents', 'opml', 'one-offs'])
def test_every_admin_creation_path_makes_the_first_profile_follow_through_minuspod(app_client, add):
    from api import get_database, limiter
    import local_feed_builder
    import main_app.feeds as main_feeds
    import recents_feed
    db = get_database()
    limiter.reset()
    _authed(app_client)
    rebinds = [(module, module.db, module.storage) for module in (main_feeds, local_feed_builder, recents_feed)]
    for module, _, _ in rebinds:
        module.db, module.storage = db, __import__('api').get_storage()
    slug = None
    try:
        resp, slug = add(app_client, db)
        assert resp.status_code in (200, 201), resp.get_json()
        assert _follows(db, slug) == [ROUTE_MINUSPOD]
    finally:
        for module, old_db, old_storage in rebinds:
            module.db, module.storage = old_db, old_storage
        if slug:
            db.delete_podcast(slug)
        limiter.reset()


def test_config_import_of_a_new_feed_makes_the_first_profile_follow(temp_db, monkeypatch):
    db = temp_db
    document = _document({}, [_feed('imported-feed', 'https://example.com/imported.xml')])
    preview = config_transfer.build_preview(db, document, 'feeds', ['imported-feed'])
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(db, document, 'feeds', ['imported-feed'], preview['previewToken'])
    assert _follows(db, 'imported-feed') == [ROUTE_MINUSPOD]


def test_importing_an_existing_feed_adds_no_follow(temp_db, monkeypatch):
    db = temp_db
    db.create_podcast('imported-feed', 'https://example.com/imported.xml', follow=False)
    document = _document({}, [_feed('imported-feed', 'https://example.com/imported.xml', description='New')])
    preview = config_transfer.build_preview(db, document, 'feeds', ['imported-feed'])
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(db, document, 'feeds', ['imported-feed'], preview['previewToken'])
    assert _follows(db, 'imported-feed') == []


def test_a_caller_can_opt_out_of_the_follow(temp_db):
    db = temp_db
    db.create_podcast('opted-out', 'https://example.com/a.xml', follow=False)
    db.create_podcast('opted-in', 'https://example.com/b.xml')
    assert _follows(db, 'opted-out') == []
    assert _follows(db, 'opted-in') == [ROUTE_MINUSPOD]


def test_a_follow_made_inside_a_caller_transaction_rolls_back_with_it(temp_db):
    db = temp_db
    conn = db.get_connection()
    conn.execute('BEGIN')
    db.create_podcast('in-transaction', 'https://example.com/a.xml', conn=conn)
    conn.rollback()
    assert db.get_podcast_row('in-transaction') is None
    assert db.get_connection().execute('SELECT COUNT(*) FROM profile_follows').fetchone()[0] == 0


# --- the show key lookup --------------------------------------------------------

def _row_by_key(db, key):
    """The preferred row of a show key, as the client path resolves it."""
    return (db.get_podcast_rows_sharing_show_keys([key]).get(key.strip().lower()) or [None])[0]


def test_lookup_prefers_a_stored_key_and_falls_back_to_the_derived_one(temp_db):
    from utils.source_guid import derived_guid
    db = temp_db
    declared = '11111111-2222-4333-8444-555555555555'
    db.create_podcast('declared-show', 'https://example.com/declared.xml', follow=False)
    db.update_podcast('declared-show', source_guid=declared.upper(), source_guid_status='declared')
    db.create_podcast('derived-show', 'https://example.com/derived.xml', follow=False)
    assert _row_by_key(db, declared)['slug'] == 'declared-show'
    assert _row_by_key(db, f' {declared.upper()} ')['slug'] == 'declared-show'
    assert _row_by_key(db, derived_guid('https://example.com/derived.xml'))['slug'] == 'derived-show'
    assert _row_by_key(db, '99999999-2222-4333-8444-555555555555') is None


def test_a_feed_with_a_stored_key_does_not_answer_to_its_derived_key(temp_db):
    from utils.source_guid import derived_guid
    db = temp_db
    db.create_podcast('keyed-show', 'https://example.com/keyed.xml', follow=False)
    db.update_podcast('keyed-show', source_guid='11111111-2222-4333-8444-555555555555', source_guid_status='declared')
    assert _row_by_key(db, derived_guid('https://example.com/keyed.xml')) is None


def test_the_oldest_feed_wins_a_shared_key_and_an_administrators_feed_beats_a_devices(temp_db):
    from utils.source_guid import derived_guid
    db = temp_db
    db.create_podcast('older', 'https://example.com/same.xml', follow=False, device_added=True)
    db.create_podcast('newer', 'https://example.com/same.xml', follow=False, device_added=True)
    conn = db.get_connection()
    conn.execute("UPDATE podcasts SET created_at = '2026-01-01T00:00:00Z' WHERE slug = 'older'")
    conn.execute("UPDATE podcasts SET created_at = '2026-02-01T00:00:00Z' WHERE slug = 'newer'")
    conn.commit()
    key = derived_guid('https://example.com/same.xml')
    assert _row_by_key(db, key)['slug'] == 'older'
    db.create_podcast('admin-added', 'https://example.com/same.xml', follow=False)
    conn.execute("UPDATE podcasts SET created_at = '2026-03-01T00:00:00Z' WHERE slug = 'admin-added'")
    conn.commit()
    assert _row_by_key(db, key)['slug'] == 'admin-added'


def test_the_stored_key_lookup_uses_the_index(temp_db):
    plan = ' '.join(str(tuple(r)) for r in temp_db.get_connection().execute(
        "EXPLAIN QUERY PLAN SELECT * FROM podcasts WHERE lower(source_guid) = ? ORDER BY created_at DESC LIMIT 1", ('x',)))
    assert 'idx_podcasts_source_guid' in plan
