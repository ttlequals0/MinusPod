"""Edited AdSieve patterns are checked as variants of their original."""
import json
from pathlib import Path

import pytest

import community_export
import community_submit
from tests.unit.community_submit_support import (
    EDITED, PARENT_ID, TEXT, adsieve_row, close_db, edit_row, make_db, own_row,
)

CONTRACT = Path(__file__).resolve().parent.parent / 'fixtures' / 'adsieve' / 'submit_pattern'


@pytest.fixture
def db(tmp_path, monkeypatch):
    instance = make_db(tmp_path, monkeypatch, tag='edited')
    yield instance
    close_db()


def check(db, pid):
    return community_export.check_readiness([pid], db, unused_days=3650)


def test_unedited_adsieve_row_rejected_with_reason(db):
    pid = adsieve_row(db)
    rejected = check(db, pid).rejected[0]
    assert rejected['reasons'] == [community_export.REASON_UNEDITED] and rejected['code'] == community_export.REJECT_ADSIEVE_STATE


def test_not_synced_adsieve_row_rejected_with_reason(db):
    pid = adsieve_row(db, synced=False)
    assert check(db, pid).rejected[0]['reasons'] == [community_export.REASON_NOT_SYNCED]


def test_removed_original_rejected(db):
    pid = adsieve_row(db)
    edit_row(db, pid)
    db.update_ad_pattern(pid, community_removal_reason='strikes')
    assert check(db, pid).rejected[0]['reasons'] == [community_export.REASON_ORIGINAL_REMOVED]


def test_edited_row_ready_with_variant_of_parent(db):
    pid = adsieve_row(db)
    edit_row(db, pid)
    result = check(db, pid)
    assert result.rejected == [] and result.ready[0]['variant_of'] == PARENT_ID
    assert result.tiers == [{'id': pid, 'allowed': ['all'], 'narrowest': 'all', 'variantOf': PARENT_ID}]


def test_edited_row_only_tier_is_its_own(db):
    db.create_podcast('example-podcast', 'https://example.com/feed.xml', 'The Daily Tech Show')
    pid = adsieve_row(db)
    edit_row(db, pid)
    db.update_ad_pattern(pid, scope='podcast', podcast_id='example-podcast')
    result = check(db, pid)
    assert result.ready == [] and 'source guid' in result.rejected[0]['reasons'][0]
    db.get_connection().execute("UPDATE podcasts SET source_guid = '3b6f0c1e-8a52-4d27-9c41-6e0b7a1d2f53', "
                                "source_guid_status = 'upstream' WHERE slug = 'example-podcast'")
    db.get_connection().commit()
    result = check(db, pid)
    assert result.tiers[0]['allowed'] == ['show'] and result.ready[0]['show_guid'].startswith('3b6f0c1e')


def test_changed_sponsor_rejected(db):
    pid = adsieve_row(db)
    edit_row(db, pid)
    db.update_ad_pattern(pid, community_synced_sponsor='Globex')
    assert check(db, pid).rejected[0]['reasons'] == [community_export.REASON_VARIANT_KEEPS_SPONSOR]


def test_too_small_edit_rejected(db):
    pid = adsieve_row(db)
    edit_row(db, pid, text=TEXT.replace('fifteen', 'sixteen'))
    assert check(db, pid).rejected[0]['reasons'] == [community_export.REASON_TOO_CLOSE]


def test_category_only_put_leaves_row_unedited(db):
    pid = adsieve_row(db)
    db.update_ad_pattern(pid, category='sponsor', protected_from_sync=1)
    assert check(db, pid).rejected[0]['reasons'] == [community_export.REASON_UNEDITED]


def test_body_for_edited_row_has_only_contract_fields(db):
    pid = adsieve_row(db)
    edit_row(db, pid)
    body = community_submit.body_from_payload(check(db, pid).ready[0])
    sent = json.loads((CONTRACT / '201_variant.request.json').read_text())['body']
    assert set(body) <= set(sent) | {'submitted_app_version'}
    assert body['variant_of'] == PARENT_ID and body['text_template'] == EDITED
    assert 'community_id' not in body and 'id' not in body


def test_an_edited_row_already_submitted_is_omitted(db):
    pid = adsieve_row(db)
    edit_row(db, pid)
    db.update_ad_pattern(pid, community_variant_id='2f6d0b81-c4a3-4e97-95b8-7a1e3d60c2f4')
    assert check(db, pid).omitted == [{'id': pid, 'reason': 'submitted'}]


def test_own_row_is_unaffected_by_the_variant_rules(db):
    pid = own_row(db)
    assert check(db, pid).ready and 'variant_of' not in check(db, pid).ready[0]
