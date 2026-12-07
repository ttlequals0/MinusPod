"""The new_sponsor warning is dropped once AdSieve accepted a submission for the same sponsor."""
import pytest

import community_export
from tests.unit.community_submit_support import OTHER, TEXT, close_db, make_db, own_row


@pytest.fixture
def db(tmp_path, monkeypatch):
    instance = make_db(tmp_path, monkeypatch, tag='newsponsor')
    yield instance
    close_db()


def codes(db, pid):
    result = community_export.check_readiness([pid], db, unused_days=3650)
    assert result.rejected == []
    return [w['code'] for entry in result.warnings for w in entry['warnings']], result.ready[0]


def submitted_row(db, result):
    pid = own_row(db, text=OTHER)
    db.update_ad_pattern(pid, community_submit_result=result, community_submitted_at='2026-01-01T00:00:00Z')
    return pid


def test_first_submission_for_an_unknown_sponsor_warns(db):
    found, _ = codes(db, own_row(db))
    assert found == ['new_sponsor']


@pytest.mark.parametrize('result', ['created', 'variant'])
def test_an_accepted_submission_suppresses_the_warning_and_keeps_sponsor_match(db, result):
    submitted_row(db, result)
    found, payload = codes(db, own_row(db))
    assert 'new_sponsor' not in found
    assert payload['sponsor_match'] == 'unknown'


@pytest.mark.parametrize('result', ['rejected', 'duplicate', 'confirmed_existing', 'queued', None])
def test_other_results_do_not_suppress_the_warning(db, result):
    submitted_row(db, result)
    found, _ = codes(db, own_row(db))
    assert found == ['new_sponsor']


def test_name_comparison_is_case_insensitive(db):
    submitted_row(db, 'created')
    sid = db.get_known_sponsor_by_name('Acme')['id']
    db.update_known_sponsor(sid, name='ACME')
    found, _ = codes(db, own_row(db))
    assert 'new_sponsor' not in found


def test_an_alias_on_the_accepted_sponsor_row_matches(db):
    other = db.create_known_sponsor('Example Co', aliases=['Acme'])
    pid = db.create_ad_pattern(text_template=OTHER, sponsor_id=other, scope='global', source_language='en')
    db.update_ad_pattern(pid, community_submit_result='created')
    found, _ = codes(db, own_row(db))
    assert 'new_sponsor' not in found


def test_a_seed_sponsor_never_warns(db):
    sid = (db.get_known_sponsor_by_name('Squarespace') or {}).get('id') or db.create_known_sponsor('Squarespace')
    text = TEXT.replace('Acme', 'Squarespace')
    pid = db.create_ad_pattern(text_template=text, sponsor_id=sid, scope='global', source_language='en')
    found, payload = codes(db, pid)
    assert found == [] and payload['sponsor_match'] == 'exact'
