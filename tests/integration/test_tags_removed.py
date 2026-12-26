"""The pattern tag feature is gone: routes 404, old requests are tolerated, stored columns stay untouched."""
import json

import pytest
import yaml

import config_transfer
from tests.integration.fingerprint_helpers import csrf

TAG_COLUMNS = (('known_sponsors', 'tags'), ('podcasts', 'tags'), ('podcasts', 'user_tags'), ('episodes', 'tags'))
REMOVED_ROUTES = [
    ('get', '/api/v1/tags/vocabulary'),
    ('get', '/api/v1/feeds/tags-removed-feed/tags'),
    ('put', '/api/v1/feeds/tags-removed-feed/tags'),
    ('put', '/api/v1/sponsors/1/tags'),
]
REMOVED_SPEC_PATHS = ('/tags/vocabulary', '/feeds/{slug}/tags', '/sponsors/{sponsor_id}/tags')


def _headers(app_client):
    return csrf(app_client)


@pytest.mark.parametrize('method, path', REMOVED_ROUTES)
def test_removed_routes_answer_404(app_client, method, path):
    headers = _headers(app_client)
    response = getattr(app_client, method)(path, json={'tags': [], 'user_tags': []}, headers=headers)
    assert response.status_code == 404


def test_removed_routes_are_absent_from_the_spec(app_client):
    spec = yaml.safe_load(app_client.get('/api/v1/openapi.yaml', headers=_headers(app_client)).get_data(as_text=True))
    assert not set(REMOVED_SPEC_PATHS) & set(spec['paths'])
    sponsor = spec['components']['schemas']['Sponsor']['properties']
    assert 'tags' not in sponsor
    assert 'missing_tag' not in json.dumps(spec)


def _stored(db, table, column):
    # Episodes other tests leave in the shared database must not shift the compared rows.
    where = " WHERE podcast_id IN (SELECT id FROM podcasts WHERE slug = 'tags-removed-feed')" if table == 'episodes' else ''
    return [r[0] for r in db.get_connection().execute(f'SELECT {column} FROM {table}{where} ORDER BY id')]  # noqa: S608


def _tagged_database(db):
    db.create_podcast('tags-removed-feed', 'https://example.com/feed.xml', 'Example')
    db.bulk_upsert_discovered_episodes('tags-removed-feed', [{
        'id': 'a1b2c3d4e5f6', 'url': 'https://example.com/ep.mp3', 'title': 'One', 'published': '2026-01-02T00:00:00Z'}])
    conn = db.get_connection()
    conn.execute("UPDATE known_sponsors SET tags = '[\"gambling\",\"universal\"]'")
    conn.execute("UPDATE podcasts SET tags = '[\"kids_family\"]', user_tags = '[\"tech\"]'")
    conn.execute("UPDATE episodes SET tags = '[\"comedy\"]'")
    conn.commit()
    return {pair: _stored(db, *pair) for pair in TAG_COLUMNS}


def test_a_database_with_tag_values_migrates_and_runs_without_touching_them(app_client):
    from api import get_database
    db = get_database()
    before = _tagged_database(db)

    db._run_schema_migrations()
    sponsors = app_client.get('/api/v1/sponsors', headers=_headers(app_client)).get_json()['sponsors']
    assert sponsors and all('tags' not in s for s in sponsors)
    db.update_podcast('tags-removed-feed', title='Renamed')
    db.bulk_upsert_discovered_episodes('tags-removed-feed', [
        {'id': 'a1b2c3d4e5f6', 'url': 'https://example.com/ep.mp3', 'title': 'One', 'published': '2026-01-02T00:00:00Z',
         'tags': ['ignored']},
        {'id': 'b1b2c3d4e5f6', 'url': 'https://example.com/ep2.mp3', 'title': 'Two', 'published': '2026-01-03T00:00:00Z'}])
    exported = config_transfer.export_config(db, '2.98.2')

    feed = next(f for f in exported['feeds'] if f['slug'] == 'tags-removed-feed')
    assert 'user_tags' not in feed['settings']
    after = {pair: _stored(db, *pair) for pair in TAG_COLUMNS}
    assert after[('known_sponsors', 'tags')] == before[('known_sponsors', 'tags')]
    assert after[('podcasts', 'tags')] == before[('podcasts', 'tags')]
    assert after[('podcasts', 'user_tags')] == before[('podcasts', 'user_tags')]
    assert after[('episodes', 'tags')][0] == before[('episodes', 'tags')][0]
    assert after[('episodes', 'tags')][1] == '[]'
    conn = db.get_connection()
    conn.execute("UPDATE known_sponsors SET tags = '[]'")
    db.delete_podcast('tags-removed-feed')
    conn.commit()


def test_a_fresh_database_seeds_254_sponsors(temp_db):
    rows = temp_db.get_known_sponsors(active_only=False)
    assert len(rows) == 254
    assert {r['tags'] for r in rows} <= {'[]'}


def test_sponsor_requests_that_still_send_tags_are_tolerated(app_client):
    headers = _headers(app_client)
    created = app_client.post('/api/v1/sponsors', json={'name': 'Zorbix Test', 'tags': ['universal']}, headers=headers)
    assert created.status_code == 201
    sponsor_id = created.get_json()['id']
    updated = app_client.put(f'/api/v1/sponsors/{sponsor_id}', json={'category': 'tech', 'tags': ['gambling']},
                             headers=headers)
    assert updated.status_code == 200
    from api import get_database
    assert get_database().get_known_sponsor_by_id(sponsor_id)['tags'] == '[]'
    only_tags = app_client.put(f'/api/v1/sponsors/{sponsor_id}', json={'tags': ['gambling']}, headers=headers)
    assert only_tags.status_code == 400
    listed = app_client.get('/api/v1/sponsors?tag=gambling', headers=headers).get_json()['sponsors']
    assert len(listed) > 1


def _config_document(feed_settings):
    return {
        'format': config_transfer.FORMAT, 'formatVersion': config_transfer.FORMAT_VERSION, 'appVersion': '2.98.2',
        'exportedAt': '2026-10-08T00:00:00+00:00', 'containsSecrets': False, 'settings': {},
        'feeds': [{'slug': 'tags-removed-feed', 'feedType': 'subscribed',
                   'settings': {'source_url': 'https://example.com/feed.xml', **feed_settings}}],
    }


def test_a_config_exported_before_the_removal_still_imports(temp_db):
    plan = config_transfer._validate_document(_config_document({'user_tags': ['tech']}))
    assert 'user_tags' not in plan['feeds'][0]['settings']
    plan = config_transfer._validate_document(_config_document({'user_tags': None}))
    assert plan['feeds'][0]['settings'] == {'source_url': 'https://example.com/feed.xml'}


def test_import_preview_accepts_a_legacy_user_tags_feed_setting(temp_db):
    document = _config_document({'user_tags': ['tech'], 'title': 'Example'})
    preview = config_transfer.build_preview(temp_db, document, 'everything')
    assert 'user_tags' not in json.dumps(preview)
