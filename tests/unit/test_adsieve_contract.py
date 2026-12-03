import json
from pathlib import Path

import pytest

from community_export import build_export_payload
from pattern_service import PatternService


FIXTURES = Path(__file__).parents[1] / 'fixtures' / 'adsieve'


def _body(path):
    return json.loads((FIXTURES / path).read_text())['body']


@pytest.fixture
def catalog(temp_db):
    scopes = _body('get_ad_scopes/200_lists.response.json')
    with temp_db.transaction() as conn:
        for row in scopes['networks']:
            conn.execute(
                "INSERT INTO ad_scope_networks (id, name, signatures, retired, source) VALUES (?, ?, ?, ?, 'server')",
                (row['id'], row['name'], json.dumps(row['signatures']), row['retired']))
    return temp_db


def test_public_changes_import_with_the_server_scope_fields(catalog):
    changes = _body('get_changes/200_non_latin.response.json')['changes']
    service = PatternService(catalog)
    for change in changes:
        if change['op'] != 'upsert':
            continue
        incoming = change['pattern']
        pid = service.import_community_pattern(incoming)
        stored = catalog.get_ad_pattern_by_id(pid)
        assert stored['text_template'] == incoming['text_template']
        assert stored['source_language'] == incoming['source_language']
        assert stored['community_last_confirmed_at'] == incoming['last_confirmed_at']
        assert stored['network_id'] == incoming['network_id']
        assert stored['avg_duration'] == incoming['avg_duration']
        assert stored['scope'] == ('network' if incoming['tier'] == 'network' else 'global')


def test_public_show_intro_imports_without_creating_a_sponsor(catalog):
    incoming = _body('get_shows/200_bucket.response.json')['shows'][0]['patterns'][0]
    guid = _body('submit_pattern/201_created_japanese_show.request.json')['show_guid']
    catalog.create_podcast('daily-tech', 'https://example.com/feed.xml', 'Daily Tech')
    catalog.update_podcast('daily-tech', source_guid=guid)
    before = catalog.get_known_sponsors(active_only=False)
    # The future bucket client supplies the locally matched guid; public patterns omit it.
    pid = PatternService(catalog).import_community_pattern({**incoming, 'show_guid': guid})
    row = catalog.get_ad_pattern_by_id(pid)
    assert row['scope'] == 'podcast' and row['podcast_id'] == 'daily-tech'
    assert row['sponsor_id'] is None and row['category'] == 'intro'
    assert catalog.get_known_sponsors(active_only=False) == before


@pytest.mark.parametrize('fixture, field', [
    ('201_created_chinese_network', 'network_id'),
    ('201_created_japanese_show', 'show_guid'),
])
def test_readiness_emits_the_server_submission_scope_field(fixture, field):
    incoming = _body(f'submit_pattern/{fixture}.request.json')
    sponsor = {'id': 1, 'name': incoming['sponsor'], 'aliases': json.dumps(incoming['sponsor_aliases']),
               'tags': json.dumps(incoming['sponsor_tags'])}
    outgoing = build_export_payload(
        {**incoming, 'sponsor_id': 1}, [sponsor], tier=incoming['tier'], shared_id=incoming[field])
    assert outgoing[field] == incoming[field]
    assert 'tier_id' not in outgoing
    assert set(outgoing) - {'sponsor_match', 'tier_limit'} <= set(incoming)
