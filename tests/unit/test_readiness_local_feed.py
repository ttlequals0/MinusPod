"""A pattern that belongs to a local feed is never offered for sharing to AdSieve; file export is unaffected."""
import pytest

import community_export
import community_outbox
from community_submit_queue import OUTCOME_QUEUED, OUTCOME_REFUSED, queue_items
from tests.unit.community_submit_support import adsieve_row, close_db, edit_row, make_db, own_row


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setattr(community_outbox, 'outbox_tick', lambda db_, *a, **k: None)  # no real sender thread
    instance = make_db(tmp_path, monkeypatch, tag='localfeed')
    instance.create_podcast('local-show', 'local://local-show', 'Local show', feed_type='local')
    instance.create_podcast('example-podcast', 'https://example.com/feed.xml', 'The Daily Tech Show')
    yield instance
    close_db()


def check(db, pid, band=True):
    return community_export.check_readiness([pid], db, unused_days=3650, band=band)


def test_pattern_on_a_local_feed_is_rejected(db):
    pid = own_row(db, scope='podcast', podcast_id='local-show')
    result = check(db, pid)
    assert result.ready == [] and result.tiers == []
    assert result.rejected[0]['reasons'] == [community_export.REASON_LOCAL_FEED]
    assert result.rejected[0]['code'] == community_export.REJECT_LOCAL_FEED


def test_missing_pattern_is_rejected_with_its_own_code(db):
    assert community_export.check_readiness([987654], db, unused_days=3650).rejected[0]['code'] == community_export.REJECT_NOT_FOUND


def test_pattern_learned_from_a_local_feed_episode_is_rejected(db):
    db.upsert_episode('local-show', 'a1b2c3d4e5f6', title='Episode')
    pid = own_row(db, created_from_episode_id='a1b2c3d4e5f6')
    assert check(db, pid).rejected[0]['reasons'] == [community_export.REASON_LOCAL_FEED]


def test_edited_adsieve_pattern_on_a_local_feed_is_rejected(db):
    pid = adsieve_row(db)
    edit_row(db, pid)
    db.update_ad_pattern(pid, podcast_id='local-show')
    assert check(db, pid).rejected[0]['reasons'] == [community_export.REASON_LOCAL_FEED]


def test_file_export_of_a_local_feed_pattern_is_unchanged(db):
    pid = own_row(db, scope='podcast', podcast_id='local-show')
    result = check(db, pid, band=False)
    assert result.rejected == [] and result.ready[0]['text_template'] and 'dedupe_band' not in result.ready[0]


def test_submitted_local_feed_pattern_is_omitted_not_rejected(db):
    pid = own_row(db, scope='podcast', podcast_id='local-show')
    db.update_ad_pattern(pid, community_submit_result='created')
    result = check(db, pid)
    assert result.rejected == [] and result.omitted == [{'id': pid, 'reason': 'submitted'}]


def test_pattern_on_a_subscribed_feed_is_unchanged(db):
    pid = own_row(db, scope='podcast', podcast_id='example-podcast')
    result = check(db, pid)
    assert result.rejected == [] and result.ready[0]['text_template']


def test_global_pattern_with_no_feed_is_unchanged(db):
    pid = own_row(db)
    result = check(db, pid)
    assert result.rejected == [] and result.tiers[0]['allowed'] == ['all']


def test_submit_refuses_a_local_feed_pattern_without_the_readiness_call(db):
    local = own_row(db, scope='podcast', podcast_id='local-show')
    other = own_row(db, text='Another sponsor read for Acme. Visit example.com/other for a discount today.')
    outcomes = {o['id']: o for o in queue_items(db, [{'id': local, 'tier': 'all', 'overrides': None},
                                                      {'id': other, 'tier': 'all', 'overrides': None}])}
    assert outcomes[local]['outcome'] == OUTCOME_REFUSED
    assert outcomes[local]['reasons'] == [community_export.REASON_LOCAL_FEED]
    assert outcomes[other]['outcome'] == OUTCOME_QUEUED


def test_name_rule_failure_has_the_invalid_code(db):
    pid = own_row(db, scope='podcast', podcast_id='example-podcast')
    result = community_export.check_readiness([pid], db, overrides={pid: {'sponsor': 'Zzyzx Unrelated'}}, unused_days=3650, band=True)
    assert result.ready == [] and result.rejected[0]['code'] == community_export.REJECT_INVALID
