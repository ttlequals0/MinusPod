"""Community pattern sync has ended: the route is 410, the setting reads false and refuses true."""
import ast
from pathlib import Path

from database import Database
from tests.integration.fingerprint_helpers import csrf

MESSAGE = 'Community pattern sync has ended. AdSieve sync comes in a later release.'
URL = '/api/v1/settings/community-sync'


def test_sync_route_is_gone(app_client):
    r = app_client.post('/api/v1/community-patterns/sync', headers=csrf(app_client))
    assert r.status_code == 410
    body = r.get_json()
    assert body['code'] == 'sync_retired' and body['error'] == MESSAGE


def test_setting_reads_false_even_when_a_stale_true_is_stored(app_client, fp_feed):
    fp_feed.set_setting('community_sync_enabled', 'true')
    assert app_client.get(URL).get_json()['enabled'] is False
    fp_feed.set_setting('community_sync_enabled', 'false')


def test_putting_true_is_a_409_and_changes_nothing(app_client, fp_feed):
    r = app_client.put(URL, json={'enabled': True, 'communitySnapshotsKeep': 1}, headers=csrf(app_client))
    assert r.status_code == 409
    assert r.get_json()['code'] == 'sync_retired' and r.get_json()['error'] == MESSAGE
    assert app_client.get(URL).get_json()['communitySnapshotsKeep'] == 3


def test_putting_false_is_accepted(app_client):
    r = app_client.put(URL, json={'enabled': False}, headers=csrf(app_client))
    assert r.status_code == 200 and r.get_json()['enabled'] is False


def test_migration_turns_a_stored_true_off_once(tmp_path):
    Database._instance = None
    db = Database(data_dir=str(tmp_path))
    db.set_setting('community_sync_enabled', 'true')
    conn = db.get_connection()
    conn.execute("DELETE FROM schema_migrations WHERE name = 'community_sync_retired_off_once'")
    conn.commit()
    db._run_schema_migrations()
    assert db.get_setting('community_sync_enabled') == 'false'
    db.set_setting('community_sync_enabled', 'true')
    db._run_schema_migrations()
    assert db.get_setting('community_sync_enabled') == 'true'
    Database._instance = None


def test_no_source_downloads_the_pattern_set():
    src = Path(__file__).resolve().parents[2] / 'src'
    for path in src.rglob('*.py'):
        if path.name == 'pricing_fetcher.py':
            continue
        text = path.read_text(encoding='utf-8')
        assert 'raw.githubusercontent.com' not in text, path
    names = {n.name for path in src.rglob('*.py') for n in ast.walk(ast.parse(path.read_text(encoding='utf-8')))
             if isinstance(n, ast.FunctionDef)}
    assert not names & {'sync_now', 'community_pattern_sync_tick', '_fetch_manifest', '_fetch_pattern_file'}
