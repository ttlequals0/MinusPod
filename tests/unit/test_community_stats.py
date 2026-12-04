"""AdSieve statistics: the cut log, the activity ledger, the upgrade backfill and the stats query."""
import json
import time

import pytest

import community_outbox as outbox
import community_submit
import secrets_crypto
from community_client import Result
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


def test_rewriting_markers_replaces_the_episode_rows(db):
    pid = _pattern(db, 'community', CID)
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[_marker(pid, 10, 40)])
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[_marker(pid, 10, 40), _marker(pid, 60, 80)])
    assert db.get_community_stats()['adsCut'] == 2
    db.save_episode_details('example-podcast', 'ep1', ad_markers=[_marker(pid, 10, 40, was_cut=False)])
    assert db.get_community_stats()['adsCut'] == 0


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


def test_sent_votes_and_results_are_counted_once_and_outlive_the_pattern(db):
    class Client:
        def vote(self, *a):
            return Result('ok', 200, {'vote': 'up'})

    pid = _pattern(db, 'community', CID)
    db.set_setting('community_consent', 'contribute', is_default=False)
    from community_consent import store_instance_id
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


def test_upgrade_keeps_every_row_and_seeds_the_ledger_from_pattern_rows(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    db = Database(data_dir=str(tmp_path))
    up = _pattern(db, 'community', CID)
    down = _pattern(db, 'community', '22222222-2222-4222-8222-222222222222')
    sent = _pattern(db, 'local')
    db.update_ad_pattern(up, community_vote='up', community_vote_at='2026-11-01T00:00:00Z')
    db.update_ad_pattern(down, community_vote='down', community_vote_reason='wrong_sponsor', community_vote_at='2026-11-02T00:00:00Z')
    db.update_ad_pattern(sent, community_submit_result='variant', community_submitted_at='2026-11-03T00:00:00Z')
    conn = db.get_connection()
    conn.execute('DROP TABLE community_activity')
    conn.execute('DROP TABLE pattern_cut_log')
    conn.execute('DELETE FROM schema_migrations WHERE name = ?', (COMMUNITY_ACTIVITY_GATE,))
    conn.commit()
    before = [dict(r) for r in conn.execute('SELECT * FROM ad_patterns ORDER BY id')]

    Database._instance = None  # type: ignore[attr-defined]
    upgraded = Database(data_dir=str(tmp_path))
    assert [dict(r) for r in upgraded.get_connection().execute('SELECT * FROM ad_patterns ORDER BY id')] == before
    stats = upgraded.get_community_stats()
    assert (stats['upvotesSent'], stats['downvotesSent'], stats['contributed']['variant']) == (1, 1, 1)
    assert stats['downvoteReasons'] == [{'reason': 'wrong_sponsor', 'votes': 1}]
    assert stats['since'] is not None
    Database._instance = None  # type: ignore[attr-defined]
    again = Database(data_dir=str(tmp_path))
    assert again.get_community_stats()['upvotesSent'] == 1
    Database._instance = None  # type: ignore[attr-defined]


def test_stats_query_is_fast_with_2000_patterns_and_50000_cut_rows(db):
    conn = db.get_connection()
    conn.executemany(
        "INSERT INTO ad_patterns (scope, text_template, source, community_id, category, confirmation_count, sponsor_id,"
        " community_synced_hash) VALUES ('global', ?, 'community', ?, ?, ?, NULL, 'h')",
        [(f'text {i} acme dot com', f'cid-{i}', ('sponsor', 'intro', 'outro')[i % 3], i % 4) for i in range(2000)])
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
