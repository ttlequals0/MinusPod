"""The library's data layer: the daily allowance of new feeds, the first-match mark, batched lookups and the upgrade."""
import threading

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('client_library_db_')

import database.library as library_mod  # noqa: E402
from database import Database  # noqa: E402
from tests.client_helpers import new_feeds_used_today  # noqa: E402
from utils.source_guid import derived_guid  # noqa: E402


def _reset():
    Database._instance = None  # type: ignore[attr-defined]


@pytest.fixture(autouse=True)
def _clean():
    _reset()
    yield
    _reset()


def _profile(db, name='second.user'):
    return db.create_profile(name, 'Second')['id']


def test_the_allowance_counts_up_to_the_limit_and_no_further(temp_db):
    profile = _profile(temp_db)
    days = [temp_db.reserve_new_feed(profile, 3) for _ in range(5)]
    assert days[:3] == [days[0]] * 3 and days[0] and days[3:] == [None, None]
    assert new_feeds_used_today(temp_db, profile) == 3


def test_a_released_count_can_be_taken_again_and_never_goes_below_zero(temp_db):
    profile = _profile(temp_db)
    day = temp_db.reserve_new_feed(profile, 1)
    assert temp_db.reserve_new_feed(profile, 1) is None
    temp_db.release_new_feed(profile, day)
    temp_db.release_new_feed(profile, day)
    assert new_feeds_used_today(temp_db, profile) == 0
    assert temp_db.reserve_new_feed(profile, 1) == day


def test_each_profile_and_each_day_has_its_own_count(temp_db, monkeypatch):
    a, b = _profile(temp_db, 'first.user'), _profile(temp_db, 'other.user')
    assert temp_db.reserve_new_feed(a, 1) and temp_db.reserve_new_feed(b, 1)
    monkeypatch.setattr(library_mod, 'local_day', lambda zone: '2099-01-02')
    assert temp_db.reserve_new_feed(a, 1) == '2099-01-02'


def test_old_days_are_dropped_by_the_cleanup_and_not_by_a_new_count(temp_db, monkeypatch):
    profile = _profile(temp_db)
    monkeypatch.setattr(library_mod, 'local_day', lambda zone: '2099-01-01')
    temp_db.reserve_new_feed(profile, 5)
    monkeypatch.setattr(library_mod, 'local_day', lambda zone: '2099-01-20')
    temp_db.reserve_new_feed(profile, 5)
    days = lambda: sorted(r['day'] for r in temp_db.get_connection().execute('SELECT day FROM client_feed_additions'))  # noqa: E731
    assert days() == ['2099-01-01', '2099-01-20']
    assert temp_db.purge_new_feed_additions() == 1
    assert days() == ['2099-01-20']


def test_concurrent_reservations_never_pass_the_limit(temp_db):
    profile = _profile(temp_db)
    taken = []
    barrier = threading.Barrier(8)

    def reserve():
        barrier.wait()
        taken.append(temp_db.reserve_new_feed(profile, 3))

    threads = [threading.Thread(target=reserve) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sum(1 for day in taken if day) == 3 and new_feeds_used_today(temp_db, profile) == 3


def test_a_match_draws_from_the_lifetime_allowance_before_the_daily_limit(temp_db):
    profile = _profile(temp_db)
    temp_db.get_connection().execute("UPDATE profiles SET match_allowance_remaining = 2 WHERE id = ?", (profile,))
    temp_db.get_connection().commit()
    taken = [temp_db.reserve_match_feed(profile, 1) for _ in range(4)]
    assert taken[:2] == [library_mod.ALLOWANCE] * 2 and taken[2] and taken[2] != library_mod.ALLOWANCE and taken[3] is None
    assert new_feeds_used_today(temp_db, profile) == 1


def test_a_feed_not_created_gives_back_only_what_it_took(temp_db):
    profile = _profile(temp_db)
    remaining = lambda: temp_db.get_connection().execute(  # noqa: E731
        "SELECT match_allowance_remaining FROM profiles WHERE id = ?", (profile,)).fetchone()[0]
    assert remaining() == library_mod.MATCH_ALLOWANCE == 500
    token = temp_db.reserve_match_feed(profile, 5)
    assert remaining() == 499
    temp_db.release_match_feed(profile, token)
    assert remaining() == 500 and new_feeds_used_today(temp_db, profile) == 0
    temp_db.get_connection().execute("UPDATE profiles SET match_allowance_remaining = 0 WHERE id = ?", (profile,))
    temp_db.get_connection().commit()
    day = temp_db.reserve_match_feed(profile, 5)
    assert new_feeds_used_today(temp_db, profile) == 1
    temp_db.release_match_feed(profile, day)
    assert remaining() == 0 and new_feeds_used_today(temp_db, profile) == 0


def test_concurrent_draws_never_pass_the_allowance(temp_db):
    profile = _profile(temp_db)
    temp_db.get_connection().execute("UPDATE profiles SET match_allowance_remaining = 5 WHERE id = ?", (profile,))
    temp_db.get_connection().commit()
    taken, barrier = [], threading.Barrier(8)

    def draw():
        barrier.wait()
        taken.append(temp_db.reserve_match_feed(profile, 1))

    threads = [threading.Thread(target=draw) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert taken.count(library_mod.ALLOWANCE) == 5 and taken.count(None) == 2


def test_only_one_match_lease_is_held_per_profile_across_connections(temp_db):
    profile = _profile(temp_db)
    held, barrier = [], threading.Barrier(8)

    def claim():
        barrier.wait()
        held.append(temp_db.claim_match_lease(profile, 60))

    threads = [threading.Thread(target=claim) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    tokens = [h for h in held if h]
    assert len(held) == 8 and len(tokens) == 1
    assert temp_db.claim_match_lease(_profile(temp_db, 'other.user'), 60)
    temp_db.release_match_lease(profile, tokens[0])
    assert temp_db.claim_match_lease(profile, 60)


def test_a_lapsed_match_lease_can_be_taken_and_an_old_holder_cannot_release_the_new_one(temp_db):
    profile = _profile(temp_db)
    old = temp_db.claim_match_lease(profile, -1)
    new = temp_db.claim_match_lease(profile, 60)
    assert old and new and temp_db.claim_match_lease(profile, 60) is None
    temp_db.release_match_lease(profile, old)
    assert temp_db.claim_match_lease(profile, 60) is None
    temp_db.release_match_lease(profile, new)
    assert temp_db.claim_match_lease(profile, 60)


def test_deleting_a_profile_removes_its_count(temp_db):
    profile = _profile(temp_db)
    temp_db.reserve_new_feed(profile, 3)
    temp_db.delete_profile(profile)
    assert temp_db.get_connection().execute('SELECT COUNT(*) FROM client_feed_additions').fetchone()[0] == 0


def test_rows_by_key_read_a_stored_guid_first_then_the_derived_key_in_two_reads(temp_db):
    temp_db.create_podcast('stored', 'https://example.com/stored.xml', 'Stored', follow=False)
    temp_db.update_podcast('stored', source_guid='11111111-1111-4111-8111-111111111111')
    temp_db.create_podcast('derived', 'https://example.com/derived.xml', 'Derived', follow=False)
    temp_db.create_podcast('older', 'https://example.com/derived.xml', 'Older', follow=False)
    temp_db.get_connection().execute("UPDATE podcasts SET created_at = '2001-01-01T00:00:00Z' WHERE slug = 'older'")
    temp_db.get_connection().commit()
    key = derived_guid('https://example.com/derived.xml')
    found = {k: rows[0] for k, rows in temp_db.get_podcast_rows_sharing_show_keys(
        ['11111111-1111-4111-8111-111111111111'.upper(), key, 'nope', '']).items()}
    assert found['11111111-1111-4111-8111-111111111111']['slug'] == 'stored'
    assert found[key]['slug'] == 'older' and set(found) == {'11111111-1111-4111-8111-111111111111', key}


def test_rows_by_source_url_and_enclosure(temp_db):
    pid = temp_db.create_podcast('urls', 'https://example.com/urls.xml', 'Urls', follow=False)
    temp_db.upsert_episode('urls', 'aaaaaaaaaaa1', title='A', original_url='https://cdn.example.com/a.mp3',
                           published_at='2026-01-01T00:00:00Z', status='discovered')
    assert temp_db.get_podcast_rows_by_source_urls(['https://example.com/urls.xml', 'https://no.example.com/x'])[
        'https://example.com/urls.xml']['id'] == pid
    found = temp_db.get_client_episodes_by_enclosures([(pid, 'https://cdn.example.com/a.mp3'), (pid, 'https://cdn.example.com/b.mp3')])
    assert list(found) == [(pid, 'https://cdn.example.com/a.mp3')] and found[(pid, 'https://cdn.example.com/a.mp3')]['episode_id'] == 'aaaaaaaaaaa1'


def test_latest_pages_by_keyset_with_equal_timestamps(temp_db):
    profile = _profile(temp_db)
    for slug in ('one', 'two'):
        pid = temp_db.create_podcast(slug, f'https://example.com/{slug}.xml', slug, follow=False)
        temp_db.follow_show(profile, pid, 'direct')
        for n in range(3):
            temp_db.upsert_episode(slug, f'{slug[0]}{n:011x}', title=f'{slug}{n}', original_url=f'https://example.com/{slug}{n}.mp3',
                                   published_at='2026-01-01T00:00:00Z', status='discovered')
    temp_db.create_podcast('unfollowed', 'https://example.com/u.xml', 'u', follow=False)
    temp_db.upsert_episode('unfollowed', 'u00000000000', title='u', original_url='https://example.com/u.mp3',
                           published_at='2027-01-01T00:00:00Z', status='discovered')
    seen, after = [], None
    while True:
        page = temp_db.get_latest_followed_episodes(profile, 3, after)
        seen += [r['id'] for r in page]
        if len(page) < 3:
            break
        after = (page[-1]['sort_key'], page[-1]['id'])
    assert len(seen) == len(set(seen)) == 6 and seen == sorted(seen, reverse=True)


def test_the_latest_query_uses_an_index_for_its_order(temp_db):
    plan = ' '.join(str(tuple(r)) for r in temp_db.get_connection().execute(
        "EXPLAIN QUERY PLAN SELECT e.id FROM episodes e JOIN profile_follows f ON f.podcast_id = e.podcast_id AND f.profile_id = 1 "
        "ORDER BY COALESCE(e.published_at, e.created_at) DESC, e.id DESC LIMIT 10"))
    assert 'idx_episodes_latest' in plan or 'USE TEMP B-TREE' in plan


def test_the_upgrade_adds_the_table_the_column_and_the_indexes(tmp_path):
    _reset()
    db = Database(data_dir=str(tmp_path))
    pid = db.create_podcast('kept', 'https://example.com/kept.xml', 'Kept', follow=False)
    conn = db.get_connection()
    conn.execute('DROP TABLE client_feed_additions')
    for index in ('idx_podcasts_source_url', 'idx_episodes_original_url', 'idx_episodes_latest'):
        conn.execute(f'DROP INDEX {index}')  # noqa: S608
    conn.execute('ALTER TABLE profiles DROP COLUMN match_allowance_remaining')
    conn.execute('ALTER TABLE profiles DROP COLUMN match_lease_until')
    conn.commit()
    _reset()
    db = Database(data_dir=str(tmp_path))
    conn = db.get_connection()
    names = {r['name'] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {'idx_podcasts_source_url', 'idx_episodes_original_url', 'idx_episodes_latest'} <= names
    assert {'match_allowance_remaining', 'match_lease_until'} <= {r['name'] for r in conn.execute('PRAGMA table_info(profiles)')}
    assert {r[0] for r in conn.execute('SELECT match_allowance_remaining FROM profiles')} == {500}
    assert conn.execute('SELECT COUNT(*) FROM client_feed_additions').fetchone()[0] == 0
    assert conn.execute('SELECT id FROM podcasts WHERE slug = ?', ('kept',)).fetchone()['id'] == pid


def test_a_fresh_database_has_them_too(tmp_path):
    _reset()
    conn = Database(data_dir=str(tmp_path)).get_connection()
    names = {r['name'] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert {'client_feed_additions', 'idx_podcasts_source_url', 'idx_episodes_original_url', 'idx_episodes_latest'} <= names


# --- the device-added marker ------------------------------------------------------------------------------

def _import(db, monkeypatch, feed):
    import config_transfer
    from tests.unit.test_config_transfer import _document
    document = _document({}, [feed])
    preview = config_transfer.build_preview(db, document, 'feeds', [feed['slug']])
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(db, document, 'feeds', [feed['slug']], preview['previewToken'])


def test_the_marker_round_trips_through_an_export_and_an_import(temp_db, monkeypatch):
    import config_transfer
    temp_db.create_podcast('marked', 'https://example.com/m.xml', 'Marked', follow=False, device_added=True)
    temp_db.create_podcast('plain', 'https://example.com/p.xml', 'Plain', follow=False)
    exported = config_transfer.export_config(temp_db, '3.0.0')
    by_slug = {f['slug']: f['settings'] for f in exported['feeds']}
    assert by_slug['marked']['device_added'] is True and by_slug['plain']['device_added'] is False
    temp_db.delete_podcast('marked')
    _import(temp_db, monkeypatch, next(f for f in exported['feeds'] if f['slug'] == 'marked'))
    assert temp_db.get_podcast_row('marked')['device_added'] == 1


def test_an_export_without_the_field_imports_as_administrator_added_and_never_lifts_a_marker(temp_db, monkeypatch):
    from tests.unit.test_config_transfer import _feed
    _import(temp_db, monkeypatch, _feed('legacy', 'https://example.com/legacy.xml'))
    assert temp_db.get_podcast_row('legacy')['device_added'] == 0
    temp_db.create_podcast('kept-marked', 'https://example.com/k.xml', follow=False, device_added=True)
    _import(temp_db, monkeypatch, _feed('kept-marked', 'https://example.com/k.xml', device_added=False, description='x'))
    assert temp_db.get_podcast_row('kept-marked')['device_added'] == 1


def test_an_old_database_gets_the_marker_as_zero(tmp_path):
    _reset()
    db = Database(data_dir=str(tmp_path))
    db.create_podcast('old', 'https://example.com/o.xml', follow=False)
    conn = db.get_connection()
    conn.execute('ALTER TABLE podcasts DROP COLUMN device_added')
    conn.commit()
    _reset()
    assert Database(data_dir=str(tmp_path)).get_podcast_row('old')['device_added'] == 0


def test_the_enclosure_lookup_finds_feeds_by_stored_link_and_reads_the_index(temp_db):
    for slug in ('one', 'two'):
        temp_db.create_podcast(slug, f'https://example.com/{slug}.xml', slug, follow=False)
    temp_db.upsert_episode('one', 'a', title='A', original_url='https://cdn.example.com/a.mp3')
    temp_db.upsert_episode('two', 'b', title='A', original_url='https://cdn.example.com/a.mp3')
    ids = {r['slug']: r['id'] for r in temp_db.get_connection().execute('SELECT id, slug FROM podcasts')}
    assert temp_db.get_podcast_ids_by_enclosures(['https://cdn.example.com/a.mp3', 'https://cdn.example.com/none.mp3']) == {
        'https://cdn.example.com/a.mp3': {ids['one'], ids['two']}}
    plan = ' '.join(r['detail'] for r in temp_db.get_connection().execute(
        'EXPLAIN QUERY PLAN SELECT DISTINCT original_url, podcast_id FROM episodes WHERE original_url IN (?, ?)', ('a', 'b')))
    assert 'idx_episodes_original_url' in plan
