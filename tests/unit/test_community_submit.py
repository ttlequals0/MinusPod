"""Submission bodies and dedupe bands for AdSieve (src/community_submit.py)."""
import json
from pathlib import Path

import pytest

import community_export
import community_submit
from tests.unit.community_submit_support import (
    EDITED, OTHER, PARENT_ID, TEXT, adsieve_row, close_db, make_db, own_row,
)

@pytest.fixture
def db(tmp_path, monkeypatch):
    instance = make_db(tmp_path, monkeypatch)
    yield instance
    close_db()


FIXTURES = Path(__file__).resolve().parent.parent / 'fixtures' / 'adsieve' / 'submit_pattern'
CONTRACT_KEYS = set(json.loads((FIXTURES / '201_created.request.json').read_text())['body'])
OPTIONAL_KEYS = {'network_id', 'ad_platform_id', 'show_guid', 'variant_of', 'canonical_hash', 'submitted_app_version'}


def ready_payload(db, pid, tier=None):
    result = community_export.check_readiness([pid], db, unused_days=3650, tier_choices={pid: tier} if tier else None)
    assert result.ready, result.rejected
    return result.ready[0]


def test_body_has_only_contract_fields(db):
    body = community_submit.body_from_payload(ready_payload(db, own_row(db)))
    assert set(body) <= CONTRACT_KEYS | OPTIONAL_KEYS
    assert body['tier'] == 'all' and body['sponsor'] == 'Acme' and body['source_language'] == 'en'
    assert 'sponsor_match' not in body and 'tier_limit' not in body


def test_body_never_carries_feed_or_episode_identifiers(db):
    db.create_podcast('example-podcast', 'https://example.com/feed.xml', 'The Daily Tech Show')
    pid = own_row(db, podcast_id='example-podcast', created_from_episode_id='a1b2c3d4e5f6')
    db.get_connection().execute('UPDATE podcasts SET source_guid = ? WHERE slug = ?',
                                ('3b6f0c1e-8a52-4d27-9c41-6e0b7a1d2f53', 'example-podcast'))
    db.get_connection().commit()
    body = community_submit.body_from_payload(ready_payload(db, pid, 'show'))
    text = json.dumps(body)
    for leaked in ('The Daily Tech Show', 'example.com/feed.xml', 'a1b2c3d4e5f6', 'example-podcast', f'"id": {pid}'):
        assert leaked not in text
    assert 'podcast_id' not in body and 'id' not in body


def test_show_tier_uses_the_source_guid(db):
    db.create_podcast('example-podcast', 'https://example.com/feed.xml', 'The Daily Tech Show')
    db.get_connection().execute(
        'UPDATE podcasts SET source_guid = ?, source_guid_status = ? WHERE slug = ?',
        ('3b6f0c1e-8a52-4d27-9c41-6e0b7a1d2f53', 'upstream', 'example-podcast'))
    db.get_connection().commit()
    pid = own_row(db, podcast_id='example-podcast', scope='podcast')
    body = community_submit.body_from_payload(ready_payload(db, pid, 'show'))
    assert body['tier'] == 'show' and body['show_guid'] == '3b6f0c1e-8a52-4d27-9c41-6e0b7a1d2f53'


def test_dedupe_bands_95_and_75(db):
    adsieve_row(db)
    exact = ready_payload(db, own_row(db, text=TEXT + ' '))
    assert community_submit.dedupe(db, exact)['band'] == 'duplicate'
    near = {**exact, 'text_template': EDITED}
    verdict = community_submit.dedupe(db, near)
    assert verdict['band'] == 'variant' and verdict['communityId'] == PARENT_ID
    assert community_submit.dedupe(db, {**exact, 'text_template': OTHER})['band'] == 'new'


def test_dedupe_match_carries_the_local_row_and_a_capped_excerpt(db):
    local_id = adsieve_row(db)
    payload = ready_payload(db, own_row(db, text=TEXT + ' '))
    verdict = community_submit.dedupe(db, payload)
    assert verdict['matchPatternId'] == local_id
    assert verdict['matchSponsor'] == 'Acme'
    assert verdict['matchExcerpt'] == community_submit._excerpt(TEXT) and len(verdict['matchExcerpt']) <= 120
    assert 'matchPatternId' not in community_submit.dedupe(db, {**payload, 'text_template': OTHER})


def test_excerpt_cuts_on_a_word_boundary():
    assert community_submit._excerpt('  short   text ') == 'short text'
    cut = community_submit._excerpt('word ' * 40)
    assert cut == ('word ' * 23).rstrip() + '...' and len(cut) <= 120
    assert community_submit._excerpt('x' * 200) == 'x' * 117 + '...'


def test_review_body_includes_the_variant_link_used_by_submission(db):
    adsieve_row(db)
    pid = own_row(db, text=EDITED)
    payload = community_export.check_readiness([pid], db, unused_days=3650, band=True).ready[0]
    assert payload['dedupe_band']['band'] == 'variant'
    assert community_submit.body_from_payload(payload)['variant_of'] == PARENT_ID


def test_dedupe_ignores_other_language_and_sponsor(db):
    adsieve_row(db)
    payload = ready_payload(db, own_row(db))
    assert community_submit.dedupe(db, {**payload, 'source_language': 'de'})['band'] == 'new'
    assert community_submit.dedupe(db, {**payload, 'sponsor': 'Globex'})['band'] == 'new'
    assert community_submit.dedupe(db, {**payload, 'source_language': 'EN-us'})['band'] == 'duplicate'


def test_submitted_rows_omitted(db):
    pid = own_row(db)
    assert community_export.check_readiness([pid], db, unused_days=3650).ready
    db.update_ad_pattern(pid, community_submitted_at='2026-12-02T00:00:00Z', community_submit_result='created')
    result = community_export.check_readiness([pid], db, unused_days=3650)
    assert result.ready == [] and result.omitted == [{'id': pid, 'reason': 'submitted'}]


def test_a_rejected_submission_can_be_sent_again(db):
    pid = own_row(db)
    db.update_ad_pattern(pid, community_submitted_at='2026-12-02T00:00:00Z', community_submit_result='rejected')
    assert community_export.check_readiness([pid], db, unused_days=3650).ready


def test_a_tier_the_pattern_cannot_use_is_refused(db):
    pid = own_row(db)
    result = community_export.check_readiness([pid], db, unused_days=3650, tier_choices={pid: 'show'})
    assert result.ready == [] and result.rejected[0]['reasons'] == [community_export.REASON_TIER_NOT_ALLOWED]


@pytest.mark.parametrize('outcome, field', [('created', 'community_id'), ('variant', 'community_id')])
def test_record_result_stores_the_returned_id_on_an_own_row(db, outcome, field):
    pid = own_row(db)
    community_submit.record_result(db, {'pattern_id': pid}, outcome, {'community_id': PARENT_ID})
    row = db.get_ad_pattern_by_id(pid)
    assert row[field] == PARENT_ID and row['community_submit_result'] == outcome and row['community_submitted_at']
