"""Pattern server columns on ad_patterns and the outbox table: upgrade safety and queue rules."""
import sqlite3
import threading

import pytest

from database import Database

NEW_COLUMNS = (
    'community_vote', 'community_vote_reason', 'community_vote_at', 'community_removal_reason',
    'community_submitted_at', 'community_submit_result', 'community_synced_hash',
    'community_synced_sponsor', 'community_synced_language', 'community_synced_text', 'community_variant_id',
)
CID = 'a1b2c3d4-0000-4000-8000-000000000001'


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def _rows(db):
    return [dict(r) for r in db.get_connection().execute('SELECT * FROM ad_patterns ORDER BY id')]


def test_upgrade_adds_columns_and_keeps_every_pattern_row(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    db = Database(data_dir=str(tmp_path))
    for source, cid in (('local', None), ('imported', None), ('community', CID)):
        db.create_ad_pattern(scope='global', text_template=f'{source} pattern text for acme dot com promo',
                             source=source, community_id=cid, protected_from_sync=1 if source == 'community' else 0)
    conn = db.get_connection()
    for column in NEW_COLUMNS:
        conn.execute(f'ALTER TABLE ad_patterns DROP COLUMN {column}')
    conn.execute('DROP TABLE community_outbox')
    conn.commit()
    before = _rows(db)
    assert len(before) == 3 and not set(NEW_COLUMNS) & set(before[0])

    Database._instance = None  # type: ignore[attr-defined]
    upgraded = Database(data_dir=str(tmp_path))
    after = _rows(upgraded)

    assert len(after) == 3
    for old, new in zip(before, after, strict=True):
        assert {k: new[k] for k in old} == old
        assert all(new[c] is None for c in NEW_COLUMNS)
    tables = {r[0] for r in upgraded.get_connection().execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert 'community_outbox' in tables
    Database._instance = None  # type: ignore[attr-defined]
    assert _rows(Database(data_dir=str(tmp_path))) == after
    Database._instance = None  # type: ignore[attr-defined]


def test_fresh_database_has_the_columns_in_the_table_definition(db):
    columns = {r['name'] for r in db.get_connection().execute('PRAGMA table_info(ad_patterns)')}
    assert set(NEW_COLUMNS) <= columns


def test_new_columns_are_updatable(db):
    pid = db.create_ad_pattern(scope='global', text_template='x text for acme dot com promo body',
                               source='community', community_id=CID)
    db.update_ad_pattern(pid, **{c: f'v-{c}' for c in NEW_COLUMNS})
    row = db.get_connection().execute('SELECT * FROM ad_patterns WHERE id = ?', (pid,)).fetchone()
    assert all(row[c] == f'v-{c}' for c in NEW_COLUMNS)


def test_outbox_vote_replaces_pending_vote_for_same_pattern(db):
    first = db.enqueue_outbox('vote', '{"vote": "up"}', community_id=CID)
    other = db.enqueue_outbox('vote', '{"vote": "up"}', community_id='b' * 8)
    second = db.enqueue_outbox('vote', '{"vote": "down"}', community_id=CID)
    rows = {r['id']: r for r in db.list_outbox()}
    assert first not in rows and set(rows) == {other, second}
    assert rows[second]['body'] == '{"vote": "down"}' and rows[second]['status'] == 'pending'


def test_outbox_vote_does_not_replace_a_sent_vote(db):
    first = db.enqueue_outbox('vote', '{"vote": "up"}', community_id=CID)
    (claimed,) = db.claim_due_outbox('9999-01-01T00:00:00Z', 10)
    assert claimed['id'] == first
    second = db.enqueue_outbox('vote', '{"vote": "down"}', community_id=CID)
    assert {r['id'] for r in db.list_outbox()} == {first, second}


def test_outbox_submit_replaces_pending_submit_for_same_pattern(db):
    first = db.enqueue_outbox('submit', '{"a": 1}', pattern_id=7)
    keep = db.enqueue_outbox('submit', '{"a": 2}', pattern_id=8)
    second = db.enqueue_outbox('submit', '{"a": 3}', pattern_id=7)
    assert {r['id'] for r in db.list_outbox()} == {keep, second} and first not in {r['id'] for r in db.list_outbox()}


def test_outbox_rejects_unknown_kind(db):
    with pytest.raises(sqlite3.IntegrityError):
        db.enqueue_outbox('other', '{}')


def test_outbox_claim_is_exclusive_and_release_returns_sending_rows(db):
    ids = [db.enqueue_outbox('vote', '{}', community_id=f'c{i}') for i in range(4)]
    later = db.enqueue_outbox('vote', '{}', community_id='later')
    db.finish_outbox(later, 'pending', next_attempt_at='2999-01-01T00:00:00Z')
    now = '2026-12-03T00:00:00Z'
    first = db.claim_due_outbox(now, 3)
    second = db.claim_due_outbox(now, 3)
    assert [r['id'] for r in first] == ids[:3] and [r['id'] for r in second] == ids[3:]
    assert {r['status'] for r in db.list_outbox(ids=ids)} == {'sending'}
    assert db.claim_due_outbox(now, 3) == []
    assert db.release_sending_outbox() == 4
    assert {r['status'] for r in db.list_outbox(ids=ids)} == {'pending'}
    assert len(db.claim_due_outbox('3000-01-01T00:00:00Z', 10)) == 5


def test_outbox_claim_from_two_threads_never_shares_a_row(db):
    for i in range(20):
        db.enqueue_outbox('vote', '{}', community_id=f'c{i}')
    claimed, errors = [], []

    def worker():
        try:
            claimed.extend(r['id'] for r in db.claim_due_outbox('9999-01-01T00:00:00Z', 20))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors and len(claimed) == 20 == len(set(claimed))


def test_outbox_finish_discard_count_and_prune(db):
    a = db.enqueue_outbox('submit', '{}', pattern_id=1)
    b = db.enqueue_outbox('vote', '{}', community_id=CID)
    c = db.enqueue_outbox('vote', '{}', community_id='other')
    db.claim_due_outbox('9999-01-01T00:00:00Z', 1)
    db.finish_outbox(a, 'done', result={'result': 'created', 'community_id': CID})
    row = db.list_outbox(ids=[a])[0]
    assert row['status'] == 'done' and '"created"' in row['result']
    db.finish_outbox(b, 'failed', error='rejected')
    assert db.list_outbox(ids=[b])[0]['last_error'] == 'rejected'
    assert db.count_pending_outbox() == 1
    assert db.discard_pending_outbox() == 1
    assert db.count_pending_outbox() == 0 and [r['id'] for r in db.list_outbox(ids=[c])] == []
    conn = db.get_connection()
    conn.execute("UPDATE community_outbox SET updated_at = '2020-01-01T00:00:00Z' WHERE id = ?", (a,))
    conn.commit()
    db.prune_outbox('2026-11-01T00:00:00Z')
    assert [r['id'] for r in db.list_outbox()] == [b]


def test_outbox_list_limit_and_order(db):
    ids = [db.enqueue_outbox('submit', '{}', pattern_id=i) for i in range(5)]
    assert [r['id'] for r in db.list_outbox(limit=2)] == ids[::-1][:2]


def test_upgrade_creates_the_sponsor_cache_and_keeps_its_rows(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    db = Database(data_dir=str(tmp_path))
    db.replace_community_sponsors(
        [{'name': 'Acme', 'aliases': ['Acme Corp'], 'patterns': 2, 'seed': False, 'keys': ['acme']}],
        '2026-12-01T00:00:00Z')
    conn = db.get_connection()
    conn.execute('DROP TABLE community_sponsors')
    conn.commit()
    Database._instance = None  # type: ignore[attr-defined]
    upgraded = Database(data_dir=str(tmp_path))
    assert upgraded.get_community_sponsors() == []
    upgraded.replace_community_sponsors(
        [{'name': 'Acme', 'aliases': [], 'patterns': 1, 'seed': True, 'keys': ['acme']}],
        '2026-12-02T00:00:00Z')
    Database._instance = None  # type: ignore[attr-defined]
    again = Database(data_dir=str(tmp_path))
    assert [r['name'] for r in again.get_community_sponsors()] == ['Acme']
    Database._instance = None  # type: ignore[attr-defined]


def test_fresh_database_has_the_sponsor_cache_table(db):
    conn = db.get_connection()
    assert {r['name'] for r in conn.execute('PRAGMA table_info(community_sponsors)')} == {
        'id', 'name', 'aliases', 'patterns', 'seed', 'keys', 'fetched_at'}
