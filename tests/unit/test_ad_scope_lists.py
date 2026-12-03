"""Network and DAI platform lists live in tables; the seed dictionaries are not read at runtime."""
import hashlib
import json
import sqlite3

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('ad_scope_lists_test_')

import ad_scope_seed
from database.ad_scope import seed_ad_scope_tables, seed_ad_scope_tables_once
from pattern_service import PatternService
from utils.app_version import APP_VERSION

NETWORKS = dict(ad_scope_seed.SEED_NETWORKS)
PLATFORMS = dict(ad_scope_seed.SEED_PLATFORMS)


def old_platform(feed_url, feed_content=None):
    url = feed_url.lower()
    for platform, sigs in PLATFORMS.items():
        if any(sig in url for sig in sigs):
            return platform
    if feed_content:
        content = feed_content.lower()
        for platform, sigs in PLATFORMS.items():
            if any(sig in content for sig in sigs):
                return platform
    return None


def old_network(feed_url, feed_title=None, feed_description=None, feed_author=None):
    searchable = ' '.join(filter(None, [
        feed_url.lower(), (feed_title or '').lower(),
        (feed_description or '').lower()[:500], (feed_author or '').lower()]))
    for network, sigs in NETWORKS.items():
        if any(sig in searchable for sig in sigs):
            return network
    return None


def network_cases():
    cases = []
    for network, sigs in NETWORKS.items():
        for sig in sigs:
            cases.append(('https://feeds.example.com/a.xml', 'Show', sig, None))
            cases.append(('https://feeds.example.com/a.xml', sig.upper(), None, None))
            cases.append(('https://feeds.example.com/a.xml', None, None, f'Hosted by {sig}'))
            cases.append((f'https://{sig.replace(" ", "")}/feed', None, None, None))
    cases += [
        ('https://example.com/f.xml', 'Plain Show', 'Nothing here', 'Someone'),
        ('https://example.com/f.xml', None, None, None),
        ('https://example.com/f.xml', 'x', ('y' * 500) + ' npr.org', None),
        ('https://example.com/f.xml', 'x', ('y' * 499) + ' npr.org', None),
        ('https://example.com/f.xml', 'NPR and Vox and iheart', None, None),
        ('https://example.com/f.xml', 'slate podcasts', 'relay fm', None),
    ]
    return cases


def platform_cases():
    cases = []
    for platform, sigs in PLATFORMS.items():
        for sig in sigs:
            cases.append((f'https://{sig}/rss/1', None))
            cases.append(('https://example.com/f.xml', f'<enclosure url="https://{sig.upper()}/a.mp3"/>'))
    cases += [
        ('https://example.com/f.xml', None),
        ('https://example.com/f.xml', '<rss>plain</rss>'),
        ('https://feeds.megaphone.fm/x', '<a href="https://acast.com">'),
        ('https://example.com/f.xml', '<a href="https://acast.com"> https://megaphone.fm'),
    ]
    return cases


@pytest.fixture
def service(temp_db):
    return PatternService(temp_db)


def test_seed_covers_every_builtin(temp_db):
    conn = temp_db.get_connection()
    assert len(NETWORKS) == 16 and len(PLATFORMS) == 10
    for table, seed in (('ad_scope_networks', NETWORKS), ('ad_scope_platforms', PLATFORMS)):
        rows = conn.execute(f'SELECT * FROM {table} ORDER BY position').fetchall()  # noqa: S608
        assert [r['id'] for r in rows] == list(seed)
        assert all(json.loads(r['signatures']) == seed[r['id']] for r in rows)
        assert all(r['source'] == 'builtin' and r['retired'] == 0
                   and r['added_in_version'] == APP_VERSION for r in rows)


def test_detection_matches_the_dictionary_logic(service):
    for args in network_cases():
        assert service.detect_network(*args) == old_network(*args), args
    for args in platform_cases():
        assert service.detect_dai_platform(*args) == old_platform(*args), args
    assert {old_network(*a) for a in network_cases()} >= set(NETWORKS)
    assert {old_platform(*a) for a in platform_cases()} >= set(PLATFORMS)


def test_dictionaries_are_not_read_at_runtime(service, monkeypatch):
    expected_n = [old_network(*a) for a in network_cases()]
    expected_p = [old_platform(*a) for a in platform_cases()]
    monkeypatch.setattr(ad_scope_seed, 'SEED_NETWORKS', {})
    monkeypatch.setattr(ad_scope_seed, 'SEED_PLATFORMS', {})
    assert [service.detect_network(*a) for a in network_cases()] == expected_n
    assert [service.detect_dai_platform(*a) for a in platform_cases()] == expected_p


def test_reseed_is_idempotent_and_never_overwrites(temp_db):
    conn = temp_db.get_connection()
    conn.execute("UPDATE ad_scope_networks SET signatures = '[\"edited\"]', retired = 1, "
                 "added_in_version = '0.0.1' WHERE id = 'twit'")
    conn.execute("DELETE FROM ad_scope_platforms WHERE id = 'acast'")
    conn.commit()
    seed_ad_scope_tables(conn)
    seed_ad_scope_tables(conn)
    row = conn.execute("SELECT * FROM ad_scope_networks WHERE id = 'twit'").fetchone()
    assert (row['signatures'], row['retired'], row['added_in_version']) == ('["edited"]', 1, '0.0.1')
    assert conn.execute('SELECT COUNT(*) FROM ad_scope_networks').fetchone()[0] == 16
    assert conn.execute("SELECT COUNT(*) FROM ad_scope_platforms WHERE id = 'acast'").fetchone()[0] == 1


def test_new_builtin_is_added_on_next_start(temp_db, monkeypatch):
    monkeypatch.setitem(ad_scope_seed.SEED_NETWORKS, 'acme_net', ['acme.example'])
    seed_ad_scope_tables(temp_db.get_connection())
    temp_db.get_connection().commit()
    assert PatternService(temp_db).detect_network('https://acme.example/f') == 'acme_net'


def test_retired_and_server_rows_follow_the_table(temp_db, service):
    conn = temp_db.get_connection()
    conn.execute("UPDATE ad_scope_networks SET retired = 1 WHERE id = 'npr'")
    conn.execute("INSERT INTO ad_scope_platforms (id, name, signatures, position, source) "
                 "VALUES ('newhost', 'Newhost', '[\"newhost.example\"]', 99, 'server')")
    conn.commit()
    assert service.detect_network('https://npr.org/f') is None
    assert service.detect_dai_platform('https://newhost.example/f') == 'newhost'
    conn.execute("UPDATE ad_scope_networks SET retired = 0 WHERE id = 'npr'")
    conn.commit()
    assert service.detect_network('https://npr.org/f') == 'npr'


def test_change_by_another_connection_is_seen(temp_db, service):
    assert service.detect_network('https://npr.org/f') == 'npr'
    other = sqlite3.connect(str(temp_db.db_path))
    other.execute("UPDATE ad_scope_networks SET retired = 1 WHERE id = 'npr'")
    other.commit()
    other.close()
    assert service.detect_network('https://npr.org/f') is None


def test_cached_read_does_not_requery_the_table(temp_db, service):
    service.detect_network('https://npr.org/f')
    conn = temp_db.get_connection()
    seen = []
    conn.set_trace_callback(seen.append)
    service.detect_network('https://npr.org/f')
    conn.set_trace_callback(None)
    assert not any('FROM ad_scope_networks' in s for s in seen)


def test_operator_override_is_never_written_to_the_lists(temp_db):
    temp_db.create_podcast('show-a', 'https://example.com/a.xml', 'A')
    temp_db.update_podcast('show-a', network_id_override='My Private Net')
    PatternService(temp_db).update_podcast_metadata('show-a', 'https://example.com/a.xml')
    ids = [r[0] for r in temp_db.get_connection().execute('SELECT id FROM ad_scope_networks')]
    assert sorted(ids) == sorted(NETWORKS)


CORRECTED = {'networks': {'twit': 'TWiT', 'relay_fm': 'Relay FM', 'npr': 'NPR', 'nyt': 'NYT', 'iheart': 'iHeart'},
             'platforms': {'art19': 'ART19'}}


def test_builtin_names_are_the_proper_display_names(temp_db):
    for kind, seed in (('networks', NETWORKS), ('platforms', PLATFORMS)):
        expected = {n: n.replace('_', ' ').title() for n in seed} | CORRECTED[kind]
        assert dict(temp_db.get_ad_scope_names(kind)) == expected


def test_existing_databases_get_corrected_names_unless_the_operator_changed_them(temp_db):
    conn = temp_db.get_connection()
    conn.execute("UPDATE ad_scope_networks SET name = 'Nyt' WHERE id = 'nyt'")
    conn.execute("UPDATE ad_scope_networks SET name = 'National Public Radio' WHERE id = 'npr'")
    conn.execute("UPDATE ad_scope_platforms SET name = 'Art19' WHERE id = 'art19'")
    conn.execute("UPDATE ad_scope_platforms SET name = 'Art19', source = 'server' WHERE id = 'omny'")
    conn.commit()
    seed_ad_scope_tables(conn)
    names = dict(temp_db.get_ad_scope_names('networks')) | dict(temp_db.get_ad_scope_names('platforms'))
    assert names['nyt'] == 'NYT' and names['art19'] == 'ART19'
    assert names['npr'] == 'National Public Radio' and names['omny'] == 'Art19'


def test_platforms_route_lists_active_platforms_with_display_names(app_client):
    import api
    conn = api.get_database().get_connection()
    conn.execute("UPDATE ad_scope_platforms SET retired = 1 WHERE id = 'megaphone'")
    conn.commit()
    try:
        body = app_client.get('/api/v1/platforms').get_json()
    finally:
        conn.execute("UPDATE ad_scope_platforms SET retired = 0 WHERE id = 'megaphone'")
        conn.commit()
    ids = [p['id'] for p in body['platforms']]
    assert 'acast' in ids and 'megaphone' not in ids
    assert {'id': 'acast', 'name': 'Acast'} in body['platforms']
    names = [p['name'] for p in body['platforms']]
    assert names == sorted(names)


# Changing a seed list changes the hash: bump SEED_VERSION and update both values here.
PINNED_SEED = ('58d037691444b1421b6cd60de47ce8a4c0ca77f62e00c6e98b9ee6e51c7e5f1e', 1)


def test_seed_version_moves_with_the_seed_data():
    data = json.dumps([ad_scope_seed.SEED_PLATFORMS, ad_scope_seed.SEED_NETWORKS, ad_scope_seed.SEED_DISPLAY_NAMES],
                      sort_keys=True)
    assert (hashlib.sha256(data.encode()).hexdigest(), ad_scope_seed.SEED_VERSION) == PINNED_SEED


def test_startup_seeding_runs_once_per_seed_version(temp_db):
    conn = temp_db.get_connection()
    conn.execute("DELETE FROM ad_scope_platforms WHERE id = 'acast'")
    seed_ad_scope_tables_once(conn)
    assert conn.execute("SELECT COUNT(*) FROM ad_scope_platforms WHERE id = 'acast'").fetchone()[0] == 0
    conn.execute("DELETE FROM schema_migrations WHERE name = ?", (f'ad_scope_seed_v{ad_scope_seed.SEED_VERSION}',))
    seed_ad_scope_tables_once(conn)
    assert conn.execute("SELECT COUNT(*) FROM ad_scope_platforms WHERE id = 'acast'").fetchone()[0] == 1
