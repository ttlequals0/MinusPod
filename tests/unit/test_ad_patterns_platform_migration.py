"""The one-shot rebuild of ad_patterns that adds the 'platform' scope to its CHECK."""
import json
import sqlite3

import pytest

from database import Database
from database.schema.tables import TABLE_DDL

GATE = 'ad_patterns_platform_scope_v1'
REFERENCING = ('audio_fingerprints', 'audio_fingerprint_matches', 'pattern_cleanup_suggestions',
               'pattern_corrections')


def _downgrade(conn):
    """Give ad_patterns the pre-platform CHECK, as a database built by the previous release has."""
    old = TABLE_DDL['ad_patterns'].replace(", 'platform'", '').replace('IF NOT EXISTS ', '')
    conn.commit()
    conn.execute('PRAGMA foreign_keys = OFF')
    conn.execute('BEGIN IMMEDIATE')
    triggers = [r['sql'] for r in conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND (tbl_name = 'ad_patterns' "
        "OR sql LIKE '%ad_patterns%')")]
    indexes = [r['sql'] for r in conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'ad_patterns' AND sql IS NOT NULL")]
    for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger' AND "
                          "(tbl_name = 'ad_patterns' OR sql LIKE '%ad_patterns%')").fetchall():
        conn.execute(f'DROP TRIGGER "{r["name"]}"')
    seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'ad_patterns'").fetchone()[0]
    conn.execute(old.replace('TABLE ad_patterns', 'TABLE ad_patterns_old', 1))
    conn.execute('INSERT INTO ad_patterns_old SELECT * FROM ad_patterns')
    conn.execute('DROP TABLE ad_patterns')
    conn.execute('ALTER TABLE ad_patterns_old RENAME TO ad_patterns')
    conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'ad_patterns'", (seq,))
    for sql in indexes + triggers:
        conn.execute(sql)
    conn.execute('DELETE FROM schema_migrations WHERE name = ?', (GATE,))
    conn.commit()
    conn.execute('PRAGMA foreign_keys = ON')


def _seed(db):
    conn = db.get_connection()
    sponsor = db.create_known_sponsor(name='Acme', aliases=[], category=None)
    ids = []
    rows = [
        dict(scope='global', text_template='g one', sponsor_id=sponsor, intro_variants=['a', 'b'],
             outro_variants=['c'], duration=31.5),
        dict(scope='network', text_template='n one', network_id='net', category='sponsor'),
        dict(scope='podcast', text_template='p one', podcast_id='show', created_by='user'),
        dict(scope='podcast', text_template=None, podcast_id=None),
        dict(scope='global', text_template='community', source='community', community_id='cid-1',
             version=3, protected_from_sync=1, submitted_app_version='2.103.5', content_hash='h',
             source_language='en', community_last_confirmed_at='2026-01-01T00:00:00Z'),
        dict(scope='global', text_template='disabled', dai_platform='megaphone'),
        dict(scope='podcast', text_template='x' * 50, podcast_id='show', source='imported'),
    ]
    for row in rows:
        ids.append(db.create_ad_pattern(**row))
    db.update_ad_pattern(ids[5], is_active=0, disabled_reason='bulk')
    db.update_ad_pattern(ids[0], confirmation_count=4, false_positive_count=1,
                         last_matched_at='2026-02-02T00:00:00Z')
    conn.execute("UPDATE ad_patterns SET audio_removed = 1, cleanup_reviewed_at = 'r', "
                 "cleanup_reviewed_hash = 'h', cleanup_stats_reviewed = '{}' WHERE id = ?", (ids[2],))
    db.create_audio_fingerprint(ids[0], b'fp-bytes', 12.5)
    db.create_audio_fingerprint(ids[1], b'\x00\x01\x02', 8.0)
    conn.execute("INSERT INTO audio_fingerprint_matches (pattern_id, episode_id, podcast_slug, match_start, "
                 "match_end, similarity) VALUES (?, 'e', 'show', 1.0, 2.0, 0.9)", (ids[0],))
    conn.execute("INSERT INTO pattern_cleanup_suggestions (pattern_id, kind) VALUES (?, 'trim')", (ids[1],))
    conn.execute("INSERT INTO pattern_corrections (pattern_id, correction_type, text_snippet) "
                 "VALUES (?, 'confirm', 'snip')", (ids[2],))
    conn.commit()
    return ids


def _dump(conn, table):
    return [tuple(r) for r in conn.execute(f'SELECT * FROM "{table}" ORDER BY id')]  # noqa: S608


def _snapshot(conn):
    return {t: _dump(conn, t) for t in ('ad_patterns', *REFERENCING)}


def _schema(conn):
    """sqlite_master rows keyed by name, with the CHECK text and quoting removed."""
    out = {}
    for r in conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"):
        sql = ' '.join((r['sql'] or '').replace('"', '').replace(", 'platform'", '').split())
        out[r['name']] = (r['type'], r['tbl_name'], sql)
    return out


def _fk_targets(conn):
    return {t: sorted((r['table'], r['from'], r['on_delete']) for r in conn.execute(f'PRAGMA foreign_key_list("{t}")'))
            for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()}


@pytest.fixture
def legacy(temp_db):
    ids = _seed(temp_db)
    # An id that was used and deleted: the next insert must still go past it.
    spent = temp_db.create_ad_pattern(scope='global', text_template='spent')
    temp_db.delete_ad_pattern(spent)
    conn = temp_db.get_connection()
    reference = _schema(conn)
    reference_fks = _fk_targets(conn)
    _downgrade(conn)
    assert "'platform'" not in conn.execute("SELECT sql FROM sqlite_master WHERE name = 'ad_patterns'").fetchone()[0]
    return temp_db, ids, spent, reference, reference_fks


def _run(db):
    db._run_ad_patterns_platform_scope(db.get_connection())


def test_rows_of_every_table_survive_byte_for_byte(legacy):
    db, ids, *_ = legacy
    conn = db.get_connection()
    before = _snapshot(conn)
    _run(db)
    assert _snapshot(conn) == before
    assert len(before['ad_patterns']) == 7 and all(before[t] for t in REFERENCING)
    assert conn.execute('SELECT 1 FROM schema_migrations WHERE name = ?', (GATE,)).fetchone()


def test_sequence_keeps_ids_past_every_id_ever_used(legacy):
    db, ids, spent, *_ = legacy
    conn = db.get_connection()
    seq_before = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'ad_patterns'").fetchone()[0]
    _run(db)
    assert conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'ad_patterns'").fetchone()[0] == seq_before
    assert db.create_ad_pattern(scope='global', text_template='after') > spent


def test_indexes_triggers_and_foreign_keys_match_a_fresh_database(legacy):
    db, _, _, reference, reference_fks = legacy
    conn = db.get_connection()
    _run(db)
    assert _schema(conn) == reference
    assert _fk_targets(conn) == reference_fks
    assert conn.execute('PRAGMA foreign_key_check').fetchall() == []
    assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert "'platform'" in conn.execute("SELECT sql FROM sqlite_master WHERE name = 'ad_patterns'").fetchone()[0]


def test_catalog_counter_moves_after_the_rebuild(legacy):
    db, ids, *_ = legacy
    _run(db)
    last = db.get_pattern_catalog_version()
    new = db.create_ad_pattern(scope='global', text_template='counter')
    assert db.get_pattern_catalog_version() == last + 1
    db.update_ad_pattern(new, text_template='counter two')
    assert db.get_pattern_catalog_version() == last + 2
    db.delete_ad_pattern(new)
    assert db.get_pattern_catalog_version() == last + 3


def test_search_triggers_still_queue_changes(legacy):
    db, *_ = legacy
    _run(db)
    conn = db.get_connection()
    conn.execute('DELETE FROM search_index_changes')
    new = db.create_ad_pattern(scope='global', text_template='searchable')
    assert conn.execute("SELECT COUNT(*) FROM search_index_changes WHERE content_type = 'pattern' AND content_id = ?",
                        (str(new),)).fetchone()[0] >= 1


def test_platform_scope_is_accepted_and_junk_is_refused(legacy):
    db, *_ = legacy
    _run(db)
    assert db.create_ad_pattern(scope='platform', text_template='ok', dai_platform='acast')
    with pytest.raises(sqlite3.IntegrityError):
        db.create_ad_pattern(scope='bogus', text_template='no')


def test_cascades_still_work_after_the_rebuild(legacy):
    db, ids, *_ = legacy
    _run(db)
    conn = db.get_connection()
    conn.execute('DELETE FROM ad_patterns WHERE id = ?', (ids[0],))
    conn.commit()
    assert conn.execute('SELECT COUNT(*) FROM audio_fingerprints WHERE pattern_id = ?', (ids[0],)).fetchone()[0] == 0


def test_second_run_and_fresh_database_do_nothing(legacy, monkeypatch):
    db, *_ = legacy
    _run(db)
    conn = db.get_connection()
    after_first = _snapshot(conn)
    monkeypatch.setattr(Database, '_rebuild_ad_patterns',
                        lambda *a: pytest.fail('rebuilt again'))
    _run(db)
    assert _snapshot(conn) == after_first


def test_fresh_database_records_the_gate_without_a_rebuild(temp_db):
    conn = temp_db.get_connection()
    assert conn.execute('SELECT 1 FROM schema_migrations WHERE name = ?', (GATE,)).fetchone()


def test_failure_mid_copy_rolls_back_and_the_next_start_recovers(legacy, monkeypatch):
    db, *_ = legacy
    conn = db.get_connection()
    before = _snapshot(conn)
    schema_before = _schema(conn)
    real = Database._copy_table_rows

    def half_copy(c, source, target, columns):
        real(c, source, target, columns)
        raise sqlite3.OperationalError('disk I/O error')
    monkeypatch.setattr(Database, '_copy_table_rows', staticmethod(half_copy))
    _run(db)
    assert _snapshot(conn) == before
    assert _schema(conn) == schema_before
    assert not conn.execute('SELECT 1 FROM schema_migrations WHERE name = ?', (GATE,)).fetchone()
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'ad_patterns_new'").fetchone() is None
    assert conn.execute('PRAGMA foreign_keys').fetchone()[0] == 1
    monkeypatch.setattr(Database, '_copy_table_rows', staticmethod(real))
    _run(db)
    assert _snapshot(conn) == before


def test_leftover_temp_table_does_not_block_the_rebuild(legacy):
    db, *_ = legacy
    conn = db.get_connection()
    conn.execute('CREATE TABLE ad_patterns_new (junk TEXT)')
    conn.commit()
    before = _snapshot(conn)
    _run(db)
    assert _snapshot(conn) == before
    assert conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'ad_patterns_new'").fetchone() is None


def test_a_live_column_missing_from_the_new_definition_aborts(legacy):
    db, *_ = legacy
    conn = db.get_connection()
    conn.execute('ALTER TABLE ad_patterns ADD COLUMN legacy_extra TEXT')
    conn.execute("UPDATE ad_patterns SET legacy_extra = 'keep me'")
    conn.commit()
    _run(db)
    assert not conn.execute('SELECT 1 FROM schema_migrations WHERE name = ?', (GATE,)).fetchone()
    assert [r[0] for r in conn.execute('SELECT legacy_extra FROM ad_patterns')] == ['keep me'] * 7
    assert "'platform'" not in conn.execute("SELECT sql FROM sqlite_master WHERE name = 'ad_patterns'").fetchone()[0]


def test_columns_in_a_different_order_are_copied_by_name(legacy):
    db, ids, *_ = legacy
    conn = db.get_connection()
    cols = [r['name'] for r in conn.execute('PRAGMA table_info(ad_patterns)')]
    before = {r['id']: dict(r) for r in conn.execute('SELECT * FROM ad_patterns')}
    conn.execute('ALTER TABLE ad_patterns RENAME COLUMN category TO category_tmp')
    conn.execute('ALTER TABLE ad_patterns DROP COLUMN category_tmp')
    conn.execute('ALTER TABLE ad_patterns ADD COLUMN category TEXT')
    conn.execute('UPDATE ad_patterns SET category = ?', ('sponsor',))
    conn.commit()
    assert [r['name'] for r in conn.execute('PRAGMA table_info(ad_patterns)')][-1] == 'category'
    _run(db)
    after = {r['id']: dict(r) for r in conn.execute('SELECT * FROM ad_patterns')}
    assert set(after) == set(before)
    assert all(after[i]['category'] == 'sponsor' for i in after)
    assert all({k: v for k, v in after[i].items() if k != 'category'}
               == {k: v for k, v in before[i].items() if k != 'category'} for i in after)
    assert [r['name'] for r in conn.execute('PRAGMA table_info(ad_patterns)')] == cols
    json.dumps(after[ids[0]]['intro_variants'])


def test_update_trigger_carries_dai_platform_after_a_start_on_an_old_database(legacy):
    db, *_ = legacy
    conn = db.get_connection()
    conn.execute('DROP TRIGGER pattern_catalog_patterns_update')
    conn.execute('CREATE TRIGGER pattern_catalog_patterns_update AFTER UPDATE OF id, scope, network_id '
                 'ON ad_patterns BEGIN UPDATE pattern_catalog_version SET version = version + 1 WHERE id = 1; END')
    conn.commit()
    db._init_schema_inner()
    sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'pattern_catalog_patterns_update'").fetchone()[0]
    assert 'dai_platform' in sql
    version = db.get_pattern_catalog_version()
    conn.execute("UPDATE ad_patterns SET dai_platform = 'acast' WHERE id = 1")
    conn.commit()
    assert db.get_pattern_catalog_version() == version + 1


@pytest.mark.parametrize('error, expect_words', [
    (sqlite3.OperationalError('database or disk is full'), 'free disk space'),
    (sqlite3.OperationalError('disk I/O error'), 'rolled back'),
])
def test_failure_log_names_the_cause(legacy, monkeypatch, caplog, error, expect_words):
    db, *_ = legacy
    monkeypatch.setattr(Database, '_copy_table_rows', staticmethod(lambda *a: (_ for _ in ()).throw(error)))
    with caplog.at_level('ERROR'):
        _run(db)
    text = ' '.join(r.getMessage() for r in caplog.records).lower()
    assert expect_words in text
    assert ('retry' in text) or ('restart' in text)
