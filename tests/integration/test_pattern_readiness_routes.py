"""Readiness preview keeps its three lists; the bundle and per-pattern submit routes are gone."""
import pytest

from tests.integration.fingerprint_helpers import csrf

TEXT = (
    'This episode is brought to you by Zorbix. Go to zorbix.com and use code SHOW '
    'to start your free trial today. Zorbix makes everything easier.'
)


@pytest.fixture
def ready_pattern(app_client):
    from api import get_database
    db = get_database()
    sponsor_id = db.create_known_sponsor('Zorbix')
    pid = db.create_ad_pattern(scope='global', text_template=TEXT, sponsor_id=sponsor_id,
                             source_language='en')
    db.update_ad_pattern(pid, confirmation_count=1)
    yield pid
    db.delete_ad_pattern(pid)
    db.hard_delete_known_sponsor(sponsor_id)


def _preview(client, ids):
    return client.post('/api/v1/patterns/preview-export', json={'ids': ids}, headers=csrf(client))


@pytest.mark.parametrize('path', ['/api/v1/patterns/submit-bundle', '/api/v1/patterns/1/submit-to-community'])
def test_removed_submit_routes_are_404(app_client, path):
    resp = app_client.post(path, json={'ids': [1]}, headers=csrf(app_client))
    assert resp.status_code == 404


def test_preview_lists_a_missing_pattern_as_rejected(app_client):
    body = _preview(app_client, [987654]).get_json()
    assert body['ready'] == [] and body['warnings'] == []
    assert body['rejected_count'] == 1 and body['warning_count'] == 0


@pytest.mark.parametrize('ids', [[], 'x', ['abc'], None])
def test_preview_refuses_ids_that_are_not_integers(app_client, ids):
    assert _preview(app_client, ids).status_code == 400


def test_preview_carries_the_new_sponsor_warning_for_a_ready_pattern(app_client, ready_pattern):
    body = _preview(app_client, [ready_pattern]).get_json()
    assert body['ready'] == [ready_pattern] and body['ready_count'] == 1 and body['rejected'] == []
    assert body['warnings'] == [{'id': ready_pattern, 'sponsor': 'Zorbix', 'warnings': [
        {'code': 'new_sponsor', 'message': 'new sponsor, check the spelling'}]}]


def test_preview_warning_keeps_pattern_ready(app_client, ready_pattern, monkeypatch):
    import community_export
    warning = {'code': 'example_warning', 'message': 'Example message.'}
    monkeypatch.setattr(community_export, '_readiness_warnings', lambda pattern, payload, accepted: [warning])
    body = _preview(app_client, [ready_pattern]).get_json()
    assert body['ready'] == [ready_pattern] and body['warning_count'] == 1
    assert body['warnings'] == [{'id': ready_pattern, 'sponsor': 'Zorbix', 'warnings': [warning]}]


def test_preview_leaves_out_a_disabled_pattern_and_counts_it(app_client, ready_pattern):
    from api import get_database
    get_database().update_ad_pattern(ready_pattern, is_active=0)
    body = _preview(app_client, [ready_pattern]).get_json()
    assert body['ready'] == [] and body['rejected'] == []
    assert body['omitted_count'] == 1
    assert body['omitted_reasons'] == {'disabled': 1, 'unused': 0, 'submitted': 0, 'queued': 0}
    assert body['ready_count'] == 0 and body['rejected_count'] == 0


def test_preview_leaves_out_an_unused_pattern(app_client, ready_pattern):
    from api import get_database
    conn = get_database().get_connection()
    conn.execute("UPDATE ad_patterns SET created_at = '2020-01-01T00:00:00Z' WHERE id = ?", (ready_pattern,))
    conn.commit()
    body = _preview(app_client, [ready_pattern]).get_json()
    assert body['ready'] == [] and body['omitted_reasons'] == {'disabled': 0, 'unused': 1, 'submitted': 0, 'queued': 0}


def test_preview_reports_no_omissions_for_a_ready_pattern(app_client, ready_pattern):
    body = _preview(app_client, [ready_pattern]).get_json()
    assert body['omitted_count'] == 0 and body['omitted_reasons'] == {'disabled': 0, 'unused': 0, 'submitted': 0, 'queued': 0}


def test_preview_has_no_warnings_for_a_ready_seed_sponsor_pattern(app_client):
    from api import get_database
    db = get_database()
    sponsor_id = db.get_known_sponsor_by_name('Squarespace')['id']
    text = ('Squarespace builds your site. Go to squarespace.com slash show to start your free trial. '
            'Squarespace gives you every tool you need.')
    pid = db.create_ad_pattern(scope='global', text_template=text, sponsor_id=sponsor_id, source_language='en')
    try:
        body = _preview(app_client, [pid]).get_json()
        assert body['ready'] == [pid] and body['rejected'] == []
        assert body['warnings'] == [] and body['warning_count'] == 0
    finally:
        db.delete_ad_pattern(pid)


def test_preview_counts_a_repeated_id_once(app_client, ready_pattern):
    body = _preview(app_client, [ready_pattern, ready_pattern]).get_json()
    assert body['ready'] == [ready_pattern] and body['ready_count'] == 1 and body['warning_count'] == 1


GUID = 'aaaaaaaa-1111-4222-8333-444444444444'


def _feed(db, slug, **cols):
    db.create_podcast(slug, f'https://feeds.example.com/{slug}.xml', slug)
    db.update_podcast(slug, **cols)


def _tier_pattern(db, sponsor_id, **kw):
    pid = db.create_ad_pattern(scope=kw.pop('scope', 'podcast'), text_template=kw.pop('text', TEXT),
                               sponsor_id=sponsor_id, source_language='en', **kw)
    db.update_ad_pattern(pid, confirmation_count=1)
    return pid


def test_preview_carries_allowed_tiers_and_the_narrowest_fit(app_client):
    from api import get_database
    db = get_database()
    sponsor_id = db.create_known_sponsor('Zorbix')
    _feed(db, 'tier-full', source_guid=GUID, source_guid_status='declared', network_id='npr', dai_platform='acast')
    _feed(db, 'tier-typed', source_guid=GUID, source_guid_status='derived', network_id='npr',
          network_id_override='My Net', dai_platform='acast')
    _feed(db, 'tier-private', source_guid=None, source_guid_status='private')
    full = _tier_pattern(db, sponsor_id, podcast_id='tier-full')
    typed = _tier_pattern(db, sponsor_id, podcast_id='tier-typed')
    private_sponsor = _tier_pattern(db, sponsor_id, podcast_id='tier-private')
    private_intro = _tier_pattern(db, sponsor_id, podcast_id='tier-private', category='intro')
    orphan_global = _tier_pattern(db, sponsor_id, scope='global')
    ids = [full, typed, private_sponsor, private_intro, orphan_global]
    try:
        body = _preview(app_client, ids).get_json()
        tiers = {t['id']: t for t in body['tiers']}
        assert tiers[full] == {'id': full, 'allowed': ['show', 'network', 'ad_platform', 'all'], 'narrowest': 'show'}
        assert tiers[typed]['allowed'] == ['show', 'ad_platform', 'all']
        assert tiers[private_sponsor] == {'id': private_sponsor, 'allowed': ['all'], 'narrowest': 'all'}
        assert tiers[orphan_global] == {'id': orphan_global, 'allowed': ['all'], 'narrowest': 'all'}
        assert private_intro not in body['ready'] and private_intro not in tiers
        rejected = {r['id']: r for r in body['rejected']}
        assert "this show's feed is private" in rejected[private_intro]['reasons'][0]
        assert set(body['ready']) == set(tiers)
        assert body['ready_count'] + body['rejected_count'] == len(ids)
    finally:
        for pid in ids:
            db.delete_ad_pattern(pid)
        for slug in ('tier-full', 'tier-typed', 'tier-private'):
            db.delete_podcast(slug)
        db.hard_delete_known_sponsor(sponsor_id)


def _contribute(db):
    db.set_setting('community_consent', 'contribute', is_default=False)


def test_preview_carries_the_exact_body_and_dedupe_only_when_contributing(app_client, ready_pattern):
    from api import get_database
    db = get_database()
    db.set_setting('community_consent', 'receive', is_default=False)
    body = _preview(app_client, [ready_pattern]).get_json()
    assert body['submissions'] == [] and body['dedupe'] == []
    _contribute(db)
    try:
        body = _preview(app_client, [ready_pattern]).get_json()
    finally:
        db.set_setting('community_consent', 'neither', is_default=False)
    assert [s['id'] for s in body['submissions']] == [ready_pattern]
    sent = body['submissions'][0]['body']
    assert sent['tier'] == 'all' and sent['sponsor'] == 'Zorbix' and sent['text_template'] == TEXT
    assert not {'id', 'sponsor_match', 'tier_limit', 'podcast_id'} & set(sent)
    assert body['dedupe'] == [{'id': ready_pattern, 'band': 'new', 'communityId': None, 'similarity': None}]
    entry = body['submissions'][0]
    assert entry['base'] == {'sponsor': sent['sponsor'], 'aliases': sent['sponsor_aliases']}
    assert 'sponsor_tags' not in sent


def test_preview_base_ignores_an_override_and_tolerates_a_legacy_tags_key(app_client):
    from api import get_database
    db = get_database()
    text = TEXT.replace('Zorbix', 'Acorns').replace('zorbix', 'acorns')
    sponsor_id = db.get_known_sponsor_by_name('Acorns')['id']
    pid = db.create_ad_pattern(scope='global', text_template=text, sponsor_id=sponsor_id, source_language='en')
    db.update_ad_pattern(pid, confirmation_count=1)
    _contribute(db)
    try:
        plain = app_client.post('/api/v1/patterns/preview-export', json={'ids': [pid]}, headers=csrf(app_client)).get_json()
        edited = app_client.post(
            '/api/v1/patterns/preview-export',
            json={'ids': [pid], 'overrides': {str(pid): {'sponsor_tags': ['business'], 'sponsor_aliases': ['Acorn']}}},
            headers=csrf(app_client)).get_json()
    finally:
        db.set_setting('community_consent', 'neither', is_default=False)
        db.delete_ad_pattern(pid)
    base = plain['submissions'][0]['base']
    assert base == {'sponsor': 'Acorns', 'aliases': []}
    sent = edited['submissions'][0]
    assert 'sponsor_tags' not in sent['body'] and sent['body']['sponsor_aliases'] == ['Acorn']
    assert not any(w['code'] == 'missing_tag' for item in plain['warnings'] for w in item['warnings'])
    assert sent['base'] == base


def test_preview_rejects_a_tier_the_pattern_cannot_use(app_client, ready_pattern):
    body = app_client.post('/api/v1/patterns/preview-export', json={'ids': [ready_pattern], 'tiers': {str(ready_pattern): 'show'}},
                           headers=csrf(app_client)).get_json()
    assert body['ready'] == [] and body['rejected_count'] == 1


def test_preview_leaves_out_a_submitted_pattern(app_client, ready_pattern):
    from api import get_database
    get_database().update_ad_pattern(ready_pattern, community_submit_result='created',
                                     community_submitted_at='2026-12-02T00:00:00Z')
    body = _preview(app_client, [ready_pattern]).get_json()
    assert body['ready'] == [] and body['omitted_reasons']['submitted'] == 1


def test_preview_lists_an_edited_adsieve_row_as_a_variant(app_client):
    from api import get_database
    from tests.unit.community_submit_support import EDITED, PARENT_ID, TEXT, adsieve_row, edit_row
    db = get_database()
    db.set_setting('community_consent', 'contribute', is_default=False)
    pid = adsieve_row(db, text=TEXT, community_id='7c1d9a40-5e2b-4f63-8a17-b0d4c2e91f58')
    edit_row(db, pid, text=EDITED)
    try:
        body = _preview(app_client, [pid]).get_json()
    finally:
        db.set_setting('community_consent', 'neither', is_default=False)
        db.delete_ad_pattern(pid)
    assert body['ready'] == [pid]
    assert body['tiers'][0]['variantOf'] == '7c1d9a40-5e2b-4f63-8a17-b0d4c2e91f58' != PARENT_ID
    assert body['submissions'][0]['body']['variant_of'] == body['tiers'][0]['variantOf']
    assert body['dedupe'][0]['band'] == 'variant'
