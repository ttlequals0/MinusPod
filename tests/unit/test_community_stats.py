"""AdSieve statistics: the cut log, the activity ledger, the upgrade backfill and the stats query."""
import json
import time
from unittest.mock import MagicMock

import pytest

import community_outbox as outbox
import community_submit
import secrets_crypto
from community_client import Result
from community_consent import store_instance_id
from database import Database
from database.community_stats import COMMUNITY_ACTIVITY_GATE, marker_pattern_ids

CID = '11111111-1111-4111-8111-111111111111'


@pytest.fixture
def db(tmp_path, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-stats')
    secrets_crypto.reset_cache()
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.create_podcast('example-podcast', 'https://example.com/feed.xml', 'The Daily Tech Show')
    instance.upsert_episode('example-podcast', 'ep1')
    yield instance
    Database._instance = None  # type: ignore[attr-defined]
    secrets_crypto.reset_cache()


def _pattern(db, source, community_id=None, **kw):
    return db.create_ad_pattern(scope='global', text_template=f'{source} pattern text for acme dot com promo', source=source,
                                community_id=community_id, **kw)


def _marker(pattern_id, start, end, sponsor='Acme', **kw):
    return {'start': start, 'end': end, 'detection_stage': 'text_pattern', 'pattern_id': pattern_id,
            'sponsor': sponsor, 'category': 'sponsor', 'was_cut': True, **kw}


def test_cut_log_records_source_at_cut_time_and_survives_pattern_removal(db):
    community = _pattern(db, 'community', CID)
    local = _pattern(db, 'local')
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[
        _marker(community, 10, 40), _marker(local, 100, 130), _marker(community, 200, 230, was_cut=False),
        {'start': 300, 'end': 330, 'detection_stage': 'first_pass', 'was_cut': True}])
    stats = db.get_community_stats()
    assert (stats['adsCut'], stats['secondsSaved'], stats['patternMatchedAds']) == (1, 30.0, 2)
    assert stats['topSponsors'] == [{'sponsor': 'Acme', 'ads': 1}]
    db.get_connection().execute('DELETE FROM ad_patterns WHERE id = ?', (community,))
    db.get_connection().commit()
    assert db.get_community_stats()['adsCut'] == 1


def _log(db):
    return [dict(r) for r in db.get_connection().execute('SELECT * FROM pattern_cut_log ORDER BY id')]


def test_rewriting_markers_adds_new_cuts_and_removes_gone_ones(db):
    pid = _pattern(db, 'community', CID)
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[_marker(pid, 10, 40)])
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[_marker(pid, 10, 40), _marker(pid, 60, 80)])
    assert db.get_community_stats()['adsCut'] == 2
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[_marker(pid, 10, 40, was_cut=False)])
    assert db.get_community_stats()['adsCut'] == 0


def test_a_stored_cut_keeps_its_row_across_later_saves_and_pattern_changes(db):
    pid = _pattern(db, 'community', CID)
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[_marker(pid, 10, 40)])
    before = _log(db)
    conn = db.get_connection()
    conn.execute('DELETE FROM ad_patterns WHERE id = ?', (pid,))
    conn.commit()
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[_marker(pid, 10.4, 40.3), _marker(pid, 90, 100, was_cut=False)])
    assert _log(db) == before
    local = _pattern(db, 'local')
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[_marker(pid, 10, 40), _marker(local, 200, 230)])
    rows = _log(db)
    assert rows[0] == before[0] and [r['source'] for r in rows] == ['community', 'local']


def test_a_pattern_whose_source_changed_is_not_retagged(db):
    pid = _pattern(db, 'community', CID)
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[_marker(pid, 10, 40)])
    db.update_ad_pattern(pid, source='local')
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[_marker(pid, 10, 40)])
    assert [r['source'] for r in _log(db)] == ['community']


def test_an_unchanged_save_writes_nothing(db):
    pid = _pattern(db, 'community', CID)
    markers = [_marker(pid, 10, 40)]
    db.save_episode_details('example-podcast', 'ep1', ad_markers=markers)
    conn = db.get_connection()
    changes = conn.total_changes
    db.replace_pattern_cuts(conn, 'example-podcast', 'ep1', markers)
    db.replace_pattern_cuts(conn, 'example-podcast', 'ep1', [{'start': 1, 'end': 2, 'was_cut': True}] + markers)
    assert conn.total_changes == changes


def test_a_failed_cut_log_write_is_rolled_back_and_the_markers_still_save(db):
    pid = _pattern(db, 'community', CID)
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[_marker(pid, 10, 40)])
    conn = db.get_connection()
    conn.execute("CREATE TRIGGER no_cut_insert BEFORE INSERT ON pattern_cut_log BEGIN SELECT RAISE(ABORT, 'x'); END")
    conn.commit()
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[_marker(pid, 60, 90)], first_pass_response='kept')
    assert [(r['start_s'], r['end_s']) for r in _log(db)] == [(10, 40)]
    assert conn.execute('SELECT first_pass_response FROM episode_details').fetchone()[0] == 'kept'


def _processed_episode(db, markers):
    db.upsert_episode('example-podcast', 'ep1', processed_file='ep1.mp3')
    db.save_episode_details('example-podcast', 'ep1', ad_markers=markers)


def _assert_detached(db, count=1):
    rows = _log(db)
    assert len(rows) == count and all(r['podcast_slug'] is None and r['episode_id'] is None for r in rows)
    assert db.get_community_stats()['adsCut'] == count


def test_deleting_episode_audio_keeps_the_counts_but_drops_the_link(db):
    pid = _pattern(db, 'community', CID)
    _processed_episode(db, [_marker(pid, 10, 40)])
    storage = MagicMock()
    storage.cleanup_episode_files.return_value = 0
    db.delete_episodes('example-podcast', ['ep1'], storage)
    _assert_detached(db)


def test_deleting_episode_rows_keeps_the_counts_but_drops_the_link(db):
    pid = _pattern(db, 'community', CID)
    _processed_episode(db, [_marker(pid, 10, 40)])
    db.delete_episode_rows('example-podcast', ['ep1'], MagicMock())
    _assert_detached(db)


def test_deleting_a_feed_keeps_the_counts_but_drops_the_link(db):
    pid = _pattern(db, 'community', CID)
    _processed_episode(db, [_marker(pid, 10, 40)])
    db.delete_podcast('example-podcast')
    _assert_detached(db)


def test_a_reprocess_reset_keeps_rows_and_the_rerun_does_not_double_count(db):
    pid = _pattern(db, 'community', CID)
    markers = [_marker(pid, 10, 40)]
    db.save_episode_details('example-podcast', 'ep1', ad_markers=markers)
    db.clear_episode_ad_data('example-podcast', 'ep1')
    assert db.get_community_stats()['adsCut'] == 1
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[_marker(pid, 10.2, 40.2)])
    assert db.get_community_stats()['adsCut'] == 1
    db.save_episode_details('example-podcast', 'ep1', ad_markers=markers)
    assert db.get_community_stats()['adsCut'] == 1


def test_a_merged_marker_credits_an_adsieve_member(db):
    community = _pattern(db, 'community', CID)
    local = _pattern(db, 'local')
    merged = {'start': 5, 'end': 50, 'detection_stage': 'first_pass', 'was_cut': True,
              'merged_member_spans': [{'start': 5, 'end': 20, 'stage': 'text_pattern', 'pattern_id': local},
                                      {'start': 20, 'end': 50, 'stage': 'fingerprint', 'pattern_id': community}]}
    assert marker_pattern_ids(merged) == [local, community]
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[merged])
    assert db.get_community_stats()['secondsSaved'] == 45.0


def test_pattern_counts_by_category_and_matched(db):
    a = _pattern(db, 'community', CID, category='sponsor')
    _pattern(db, 'community', '22222222-2222-4222-8222-222222222222', category='intro')
    _pattern(db, 'local')
    db.increment_pattern_match(a)
    stats = db.get_community_stats()
    assert stats['patternsHeld'] == 2 and (stats['patternsMatched'], stats['patternsNeverMatched']) == (1, 1)
    assert {c['category']: c['patterns'] for c in stats['patternsByCategory']} == {'sponsor': 1, 'intro': 1}


def _matched_at(db, pid, stamp):
    db.get_connection().execute('UPDATE ad_patterns SET confirmation_count = 1, last_matched_at = ? WHERE id = ?', (stamp, pid))
    db.get_connection().commit()


def test_matched_patterns_count_only_matches_since_the_log_started(db):
    since = db.get_community_stats()['since']
    before = _pattern(db, 'community', CID)
    after = _pattern(db, 'community', '22222222-2222-4222-8222-222222222222')
    local = _pattern(db, 'local')
    _matched_at(db, before, '2000-01-01T00:00:00Z')
    stats = db.get_community_stats()
    assert (stats['patternsMatched'], stats['patternsNeverMatched']) == (0, 1)
    _matched_at(db, after, since)
    _matched_at(db, local, since)
    stats = db.get_community_stats()
    assert (stats['patternsHeld'], stats['patternsMatched'], stats['patternsNeverMatched']) == (2, 1, 0)


def test_sent_votes_and_results_are_counted_once_and_outlive_the_pattern(db):
    class Client:
        def vote(self, *a):
            return Result('ok', 200, {'vote': 'up'})

    pid = _pattern(db, 'community', CID)
    db.set_setting('community_consent', 'contribute', is_default=False)
    store_instance_id(db, 'ab' * 32)
    db.enqueue_outbox('vote', json.dumps({'vote': 'down', 'reason': 'not_an_ad'}), pattern_id=pid, community_id=CID)
    outbox.drain(db, client=Client())
    db.record_community_activity('vote_up')
    community_submit.record_confirmed_existing(db, pid)
    db.get_connection().execute('DELETE FROM ad_patterns WHERE id = ?', (pid,))
    db.get_connection().commit()
    stats = db.get_community_stats()
    assert (stats['upvotesSent'], stats['downvotesSent']) == (1, 1)
    assert stats['downvoteReasons'] == [{'reason': 'not_an_ad', 'votes': 1}]
    assert stats['contributed'] == {'created': 0, 'variant': 0, 'duplicate': 1, 'rejected': 0}


def test_protected_edited_and_removed_counts(db):
    kept = _pattern(db, 'community', CID, protected_from_sync=1)
    db.update_ad_pattern(kept, community_removal_reason='absent')
    stats = db.get_community_stats()
    assert (stats['protectedPatterns'], stats['removedAfterKeeping']) == (1, 1)


@pytest.fixture
def secrets_env(monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-stats')
    secrets_crypto.reset_cache()
    yield
    secrets_crypto.reset_cache()


def _reopen(path):
    Database._instance = None  # type: ignore[attr-defined]
    return Database(data_dir=str(path))


def _drop_ledger(db):
    conn = db.get_connection()
    conn.execute('DROP TABLE community_activity')
    conn.execute('DROP TABLE pattern_cut_log')
    conn.execute('DELETE FROM schema_migrations WHERE name = ?', (COMMUNITY_ACTIVITY_GATE,))
    conn.commit()


class _Voter:
    def vote(self, *a):
        return Result('ok', 200, {'vote': 'up'})


def test_upgrade_keeps_every_row_and_seeds_the_ledger_from_pattern_rows(tmp_path):
    db = _reopen(tmp_path)
    up = _pattern(db, 'community', CID)
    down = _pattern(db, 'community', '22222222-2222-4222-8222-222222222222')
    sent = _pattern(db, 'local')
    db.update_ad_pattern(up, community_vote='up', community_vote_at='2026-11-01T00:00:00Z')
    db.update_ad_pattern(down, community_vote='down', community_vote_reason='wrong_sponsor', community_vote_at='2026-11-02T00:00:00Z')
    db.update_ad_pattern(sent, community_submit_result='variant', community_submitted_at='2026-11-03T00:00:00Z')
    _drop_ledger(db)
    before = [dict(r) for r in db.get_connection().execute('SELECT * FROM ad_patterns ORDER BY id')]

    upgraded = _reopen(tmp_path)
    assert [dict(r) for r in upgraded.get_connection().execute('SELECT * FROM ad_patterns ORDER BY id')] == before
    stats = upgraded.get_community_stats()
    assert (stats['upvotesSent'], stats['downvotesSent'], stats['contributed']['variant']) == (1, 1, 1)
    assert stats['downvoteReasons'] == [{'reason': 'wrong_sponsor', 'votes': 1}]
    assert stats['since'] is not None
    assert _reopen(tmp_path).get_community_stats()['upvotesSent'] == 1
    Database._instance = None  # type: ignore[attr-defined]


def test_a_vote_queued_before_the_upgrade_is_counted_once_when_it_sends(tmp_path, secrets_env):
    db = _reopen(tmp_path)
    pending = _pattern(db, 'community', CID)
    db.update_ad_pattern(pending, community_vote='up', community_vote_at='2026-11-01T00:00:00Z')
    db.enqueue_outbox('vote', json.dumps({'vote': 'up'}), pattern_id=pending, community_id=CID)
    pending_submit = _pattern(db, 'local')
    db.update_ad_pattern(pending_submit, community_submit_result='rejected', community_submitted_at='2026-11-01T00:00:00Z')
    db.enqueue_outbox('submit', json.dumps({'text_template': 'x'}), pattern_id=pending_submit)
    _drop_ledger(db)

    upgraded = _reopen(tmp_path)
    stats = upgraded.get_community_stats()
    assert (stats['upvotesSent'], stats['contributed']['rejected']) == (0, 0)
    upgraded.set_setting('community_consent', 'contribute', is_default=False)
    store_instance_id(upgraded, 'ab' * 32)
    outbox.drain(upgraded, client=_Voter())
    assert upgraded.get_community_stats()['upvotesSent'] == 1
    outbox.drain(upgraded, client=_Voter())
    assert upgraded.get_community_stats()['upvotesSent'] == 1
    Database._instance = None  # type: ignore[attr-defined]


def test_votes_count_sends_so_a_changed_vote_adds_to_the_other_side(tmp_path, secrets_env):
    db = _reopen(tmp_path)
    pid = _pattern(db, 'community', CID)
    db.update_ad_pattern(pid, community_vote='up', community_vote_at='2026-11-01T00:00:00Z')
    _drop_ledger(db)
    upgraded = _reopen(tmp_path)
    upgraded.set_setting('community_consent', 'contribute', is_default=False)
    store_instance_id(upgraded, 'ab' * 32)
    upgraded.apply_vote(pid, CID, {'community_vote': 'down'}, json.dumps({'vote': 'down', 'reason': 'not_an_ad'}))
    outbox.drain(upgraded, client=_Voter())
    stats = upgraded.get_community_stats()
    assert (stats['upvotesSent'], stats['downvotesSent']) == (1, 1)
    Database._instance = None  # type: ignore[attr-defined]


def test_a_ledger_fault_does_not_undo_the_settled_outbox_row(db):
    store_instance_id(db, 'ab' * 32)
    db.set_setting('community_consent', 'contribute', is_default=False)
    oid = db.enqueue_outbox('vote', json.dumps({'vote': 'up'}), community_id=CID)
    conn = db.get_connection()
    conn.execute("CREATE TRIGGER no_activity BEFORE INSERT ON community_activity BEGIN SELECT RAISE(ABORT, 'x'); END")
    conn.commit()
    assert outbox.drain(db, client=_Voter())['sent'] == 1
    assert db.list_outbox(ids=[oid])[0]['status'] == 'done'


def test_the_ledger_is_not_read_without_contribute_consent_and_patterns_not_without_receive(db):
    _pattern(db, 'community', CID)
    db.record_community_activity('vote_up')
    stats = db.get_community_stats(receiving=False, contributing=False)
    assert (stats['patternsHeld'], stats['upvotesSent']) == (0, 0)
    stats = db.get_community_stats(receiving=True, contributing=False)
    assert (stats['patternsHeld'], stats['upvotesSent']) == (1, 0)
    assert db.get_community_stats()['upvotesSent'] == 1


def test_stats_query_is_fast_with_2000_patterns_and_50000_cut_rows(db):
    conn = db.get_connection()
    conn.executemany(
        "INSERT INTO ad_patterns (scope, text_template, source, community_id, category, confirmation_count, sponsor_id,"
        " community_synced_hash, community_synced_text) VALUES ('global', ?, 'community', ?, ?, ?, NULL, 'h', ?)",
        [(f'text {i} acme dot com', f'cid-{i}', ('sponsor', 'intro', 'outro')[i % 3], i % 4, f'text {i} acme dot com')
         for i in range(2000)])
    conn.executemany(
        "INSERT INTO pattern_cut_log (podcast_slug, episode_id, start_s, end_s, duration_s, source, pattern_id, sponsor)"
        " VALUES ('example-podcast', ?, 0, 30, 30, ?, ?, ?)",
        [(f'e{i // 5}', 'community' if i % 3 == 0 else 'local', i % 2000, f'Sponsor {i % 40}') for i in range(50_000)])
    conn.commit()
    started = time.perf_counter()
    stats = db.get_community_stats()
    elapsed_ms = (time.perf_counter() - started) * 1000
    print(f'adsieve stats query: {elapsed_ms:.1f} ms')
    assert stats['patternMatchedAds'] == 50_000 and stats['patternsHeld'] == 2000 and len(stats['topSponsors']) == 5
    assert elapsed_ms < 500
