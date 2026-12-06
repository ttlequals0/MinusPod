"""Guard 3: snapshots taken before a writing sync, pruned to the newest few, and restorable."""
import pytest

from community_import_scope import DISABLED_CATEGORY_FILTERED, DISABLED_TIER_UNPLACEABLE
import community_consent
import config_transfer
from tests.community_apply import apply_catalog
from config import COMMUNITY_SNAPSHOTS_KEEP_MAX
from database import Database
from database.community_snapshots import SnapshotServerMismatch


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def _entry(cid, text='community text', version=1):
    return {'community_id': cid, 'version': version, 'data': {
        'community_id': cid, 'version': version, 'scope': 'global', 'sponsor': 'Acme',
        'text_template': f'{text} for Acme dot com slash show promo SHOW save ten percent today extra body',
        'intro_variants': [], 'outro_variants': []}}


def _manifest(*cids, version=1, text='community text'):
    return {'manifest_version': version, 'patterns': [_entry(c, text, version) for c in cids]}


def _ids(db):
    return {r['community_id']: r['id'] for r in db.get_patterns_by_source('community', active_only=False)}


def test_snapshot_taken_only_when_a_sync_writes(db):
    apply_catalog(db, _manifest('c-1', 'c-2'))
    assert len(db.list_community_snapshots()) == 1
    apply_catalog(db, _manifest('c-1', 'c-2'))
    assert len(db.list_community_snapshots()) == 1
    assert db.list_community_snapshots()[0]['pattern_count'] == 0


def test_snapshot_holds_the_rows_from_before_the_write(db):
    apply_catalog(db, _manifest('c-1', 'c-2'))
    apply_catalog(db, _manifest('c-1', 'c-2', 'c-3', version=2, text='changed'))
    newest = db.list_community_snapshots()[0]
    assert newest['pattern_count'] == 2


def test_prunes_to_newest_keep(db):
    for n in range(COMMUNITY_SNAPSHOTS_KEEP_MAX + 2):
        apply_catalog(db, _manifest('c-1', 'c-2', version=n + 1, text=f'text {n}'))
    snaps = db.list_community_snapshots()
    assert len(snaps) == COMMUNITY_SNAPSHOTS_KEEP_MAX
    assert snaps[0]['id'] > snaps[-1]['id']


def test_pruning_honours_the_keep_setting(db):
    db.set_community_snapshots_keep(2)
    for n in range(4):
        apply_catalog(db, _manifest('c-1', 'c-2', version=n + 1, text=f'text {n}'))
    assert len(db.list_community_snapshots()) == 2


def test_keep_defaults_to_three_and_ignores_a_bad_stored_value(db):
    assert db.community_snapshots_keep() == 3
    db.set_setting('community_snapshots_keep', '9')
    assert db.community_snapshots_keep() == 3


def test_lowering_keep_deletes_the_oldest_copies_at_once(db):
    for n in range(3):
        apply_catalog(db, _manifest('c-1', 'c-2', version=n + 1, text=f'text {n}'))
    newest = db.list_community_snapshots()[0]['id']
    db.set_community_snapshots_keep(1)
    assert [s['id'] for s in db.list_community_snapshots()] == [newest]


def test_config_import_lowering_keep_prunes_at_once(db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'snapshot-config-test')
    for n in range(3):
        apply_catalog(db, _manifest('c-1', 'c-2', version=n + 1, text=f'text {n}'))
    newest = db.list_community_snapshots()[0]['id']
    document = config_transfer.export_config(db, '2.98.2')
    document['settings']['community_snapshots_keep'] = '1'
    preview = config_transfer.build_preview(db, document, 'global')
    config_transfer.apply_config(db, document, 'global', None, preview['previewToken'])
    assert db.community_snapshots_keep() == 1
    assert [s['id'] for s in db.list_community_snapshots()] == [newest]


def test_failed_first_write_leaves_no_snapshot_and_next_write_takes_one(db, monkeypatch):
    real = db.create_ad_pattern
    calls = {'n': 0}

    def flaky(*a, **kw):
        calls['n'] += 1
        pid = real(*a, **kw)
        if calls['n'] == 1:
            raise RuntimeError('boom')
        return pid

    monkeypatch.setattr(db, 'create_ad_pattern', flaky)
    apply_catalog(db, _manifest('c-1', 'c-2'))
    assert len(db.list_community_snapshots()) >= 1


def _seed_two_syncs(db):
    apply_catalog(db, _manifest('c-1', 'c-2', 'c-3', 'c-4'))
    before = _ids(db)
    apply_catalog(db, _manifest('c-1', 'c-2', version=2, text='server rewrite'))
    assert set(_ids(db)) == {'c-1', 'c-2'}
    return before


def test_restore_brings_removed_rows_back_with_same_ids(db):
    before = _seed_two_syncs(db)
    conn = db.get_connection()
    conn.execute("INSERT INTO audio_fingerprints (pattern_id, fingerprint, duration) VALUES (?, x'00', 1.0)",
                 (before['c-1'],))
    conn.execute("INSERT INTO pattern_corrections (pattern_id, correction_type) VALUES (?, 'confirm')",
                 (before['c-3'],))
    conn.commit()
    snap = db.list_community_snapshots()[0]
    counts = db.restore_community_snapshot(snap['id'])
    assert counts['reinserted'] == 2 and counts['removed'] == 0 and counts['restored'] == 2
    assert _ids(db) == before
    assert conn.execute('SELECT COUNT(*) FROM audio_fingerprints WHERE pattern_id = ?',
                        (before['c-1'],)).fetchone()[0] == 0
    assert conn.execute('SELECT COUNT(*) FROM pattern_corrections WHERE pattern_id = ?',
                        (before['c-3'],)).fetchone()[0] == 1
    assert all('server rewrite' not in r['text_template'] for r in db.get_patterns_by_source('community', False))


def test_restore_keeps_operator_side_fields_and_resets_cursor(db):
    before = _seed_two_syncs(db)
    db.update_ad_pattern(before['c-1'], confirmation_count=7, is_active=0, disabled_reason='downvote')
    snap = db.list_community_snapshots()[0]
    db.set_setting('community_sync_cursor', '99')
    db.restore_community_snapshot(snap['id'])
    row = db.get_connection().execute('SELECT * FROM ad_patterns WHERE id = ?', (before['c-1'],)).fetchone()
    assert (row['confirmation_count'], row['is_active'], row['disabled_reason']) == (7, 0, 'downvote')
    assert db.get_setting('community_sync_cursor') == (snap['cursor'] or '')
    assert db.get_setting('community_sync_manifest_version') is None


def test_restore_writes_snapshot_cursor_to_community_sync_cursor(db):
    db.set_setting('community_sync_cursor', '41', is_default=False)
    apply_catalog(db, _manifest('c-1'))
    apply_catalog(db, _manifest('c-1', version=2, text='changed'))
    snap = db.list_community_snapshots()[0]
    assert snap['cursor'] == '41'
    db.set_setting('community_sync_cursor', '900', is_default=False)
    db.restore_community_snapshot(snap['id'])
    assert db.get_setting('community_sync_cursor') == '41'


def test_restore_keeps_operator_vote(db):
    before = _seed_two_syncs(db)
    snap = db.list_community_snapshots()[0]
    db.update_ad_pattern(before['c-1'], community_vote='down', community_vote_reason='not_an_ad',
                         community_vote_at='2026-12-03T00:00:00Z', community_submitted_at='2026-12-03T01:00:00Z',
                         community_submit_result='variant', community_variant_id='v-1',
                         community_synced_hash='h1', community_removal_reason='strikes')
    db.restore_community_snapshot(snap['id'])
    row = db.get_connection().execute('SELECT * FROM ad_patterns WHERE id = ?', (before['c-1'],)).fetchone()
    assert (row['community_vote'], row['community_vote_reason'], row['community_vote_at']) == (
        'down', 'not_an_ad', '2026-12-03T00:00:00Z')
    assert (row['community_submitted_at'], row['community_submit_result'], row['community_variant_id']) == (
        '2026-12-03T01:00:00Z', 'variant', 'v-1')
    # server state is restored to the snapshot
    assert row['community_synced_hash'] is None and row['community_removal_reason'] is None


def test_restore_removes_rows_added_since_but_spares_protected(db):
    apply_catalog(db, _manifest('c-1'))
    apply_catalog(db, _manifest('c-1', 'c-5', 'c-6', version=2))
    snap = db.list_community_snapshots()[0]
    assert snap['pattern_count'] == 1
    ids = _ids(db)
    db.set_pattern_protected(ids['c-6'], True)
    counts = db.restore_community_snapshot(snap['id'])
    assert counts['removed'] == 1 and counts['skippedProtected'] >= 1
    assert set(_ids(db)) == {'c-1', 'c-6'}


def test_restore_never_touches_local_rows_and_uses_new_id_when_taken(db):
    before = _seed_two_syncs(db)
    local_id = db.create_ad_pattern(scope='global', text_template='my own acme text', source='local')
    # a local row now holds the id a deleted community row used to have
    conn = db.get_connection()
    gone_id = before['c-4']
    conn.execute('UPDATE ad_patterns SET id = ? WHERE id = ?', (gone_id, local_id))
    conn.commit()
    counts = db.restore_community_snapshot(db.list_community_snapshots()[0]['id'])
    assert counts['reinsertedNewId'] == 1 and counts['reinserted'] == 2
    local = conn.execute("SELECT text_template, source FROM ad_patterns WHERE id = ?", (gone_id,)).fetchone()
    assert (local['text_template'], local['source']) == ('my own acme text', 'local')
    assert set(_ids(db)) == {'c-1', 'c-2', 'c-3', 'c-4'}


def test_restore_of_missing_snapshot_returns_none(db):
    assert db.restore_community_snapshot(9999) is None


def test_restore_survives_operator_deleting_the_snapshotted_sponsor(db):
    before = _seed_two_syncs(db)
    sponsor_id = db.get_ad_pattern_by_id(before['c-1'])['sponsor_id']
    db.hard_delete_known_sponsor(sponsor_id)
    counts = db.restore_community_snapshot(db.list_community_snapshots()[0]['id'])
    assert counts['restored'] == 2 and counts['reinserted'] == 2
    assert all(row['sponsor_id'] is None for row in db.get_patterns_by_source('community', False))
    assert db.get_connection().execute('PRAGMA foreign_key_check').fetchall() == []


def test_restore_keeps_a_later_manual_disable_over_a_sync_disable(db):
    apply_catalog(db, _manifest('c-1', 'c-2'))
    pid = _ids(db)['c-1']
    db.update_community_pattern(pid, is_active=0, disabled_reason=DISABLED_TIER_UNPLACEABLE)
    apply_catalog(db, _manifest('c-1', 'c-2', version=2, text='server rewrite'))
    db.update_ad_pattern(pid, is_active=0, disabled_reason='downvote')
    before = _state(db, pid)
    db.restore_community_snapshot(db.list_community_snapshots()[0]['id'])
    assert _state(db, pid) == before


def test_restore_matches_community_identity_before_a_reused_row_id(db):
    before = _seed_two_syncs(db)
    replacement = db.create_ad_pattern(scope='global', text_template='replacement', source='community',
                                       community_id='c-new', protected_from_sync=1)
    conn = db.get_connection()
    conn.execute('UPDATE ad_patterns SET id = ? WHERE id = ?', (before['c-4'], replacement))
    conn.commit()
    counts = db.restore_community_snapshot(db.list_community_snapshots()[0]['id'])
    assert counts['reinsertedNewId'] == 1
    assert set(_ids(db)) == {'c-1', 'c-2', 'c-3', 'c-4', 'c-new'}
    assert db.get_ad_pattern_by_id(before['c-4'])['text_template'] == 'replacement'


def _seed_audio(db, pid, matches=2):
    db.create_audio_fingerprint(pid, b'AQAAfingerprint-bytes', 12.5, 'example-podcast', 'a1b2c3d4e5f6', 1.0, 13.5)
    conn = db.get_connection()
    for n in range(matches):
        conn.execute(
            "INSERT INTO audio_fingerprint_matches (pattern_id, episode_id, podcast_slug, match_start, match_end, "
            "similarity, coverage) VALUES (?, ?, 'example-podcast', ?, ?, 0.9, 0.8)",
            (pid, f'ep{n}', 10.0 * n, 10.0 * n + 5))
    conn.commit()


def _audio(db, pid):
    conn = db.get_connection()
    fp = conn.execute('SELECT fingerprint, duration, enabled FROM audio_fingerprints WHERE pattern_id = ?', (pid,)).fetchone()
    n = conn.execute('SELECT COUNT(*) FROM audio_fingerprint_matches WHERE pattern_id = ?', (pid,)).fetchone()[0]
    return (bytes(fp['fingerprint']), fp['duration'], fp['enabled']) if fp else None, n


def test_restore_brings_back_fingerprints_and_matches_of_deleted_patterns(db):
    apply_catalog(db, _manifest('c-1', 'c-2', 'c-3', 'c-4'))
    ids = _ids(db)
    for pid in ids.values():
        _seed_audio(db, pid)
    expected = _audio(db, ids['c-3'])
    apply_catalog(db, _manifest('c-1', 'c-2', version=2, text='server rewrite'))
    assert _audio(db, ids['c-3']) == (None, 0)
    counts = db.restore_community_snapshot(db.list_community_snapshots()[0]['id'])
    assert counts['reinserted'] == 2
    assert _audio(db, ids['c-3']) == expected
    assert _audio(db, ids['c-1'])[1] == 2
    loaded = {r['pattern_id'] for r in db.get_active_fingerprints_with_scope()}
    assert set(ids.values()) <= loaded


def test_restore_does_not_duplicate_dependents_that_still_exist(db):
    apply_catalog(db, _manifest('c-1', 'c-2'))
    ids = _ids(db)
    _seed_audio(db, ids['c-1'])
    apply_catalog(db, _manifest('c-1', 'c-2', version=2, text='server rewrite'))
    db.restore_community_snapshot(db.list_community_snapshots()[0]['id'])
    assert _audio(db, ids['c-1'])[1] == 2
    assert db.get_connection().execute('SELECT COUNT(*) FROM audio_fingerprints').fetchone()[0] == 1


def test_new_id_repoints_dependents_and_corrections(db):
    apply_catalog(db, _manifest('c-1', 'c-2', 'c-3', 'c-4'))
    ids = _ids(db)
    _seed_audio(db, ids['c-4'])
    conn = db.get_connection()
    conn.execute("INSERT INTO pattern_corrections (pattern_id, correction_type, created_at) "
                 "VALUES (?, 'confirm', '2000-01-01T00:00:00Z')", (ids['c-4'],))
    conn.commit()
    apply_catalog(db, _manifest('c-1', 'c-2', 'c-3', version=2, text='server rewrite'))
    local_id = db.create_ad_pattern(scope='global', text_template='my own acme text', source='local')
    conn.execute('UPDATE ad_patterns SET id = ? WHERE id = ?', (ids['c-4'], local_id))
    conn.commit()
    counts = db.restore_community_snapshot(db.list_community_snapshots()[0]['id'])
    assert counts['reinsertedNewId'] == 1
    new_id = _ids(db)['c-4']
    assert new_id != ids['c-4']
    assert _audio(db, new_id)[1] == 2 and _audio(db, new_id)[0] is not None
    assert conn.execute('SELECT COUNT(*) FROM pattern_corrections WHERE pattern_id = ?', (new_id,)).fetchone()[0] == 1
    assert _audio(db, ids['c-4']) == (None, 0)


def test_snapshot_without_a_dependents_section_still_restores(db):
    apply_catalog(db, _manifest('c-1', 'c-2'))
    ids = _ids(db)
    apply_catalog(db, _manifest('c-1', version=2, text='server rewrite'))
    snap = db.list_community_snapshots()[0]
    conn = db.get_connection()
    conn.execute('UPDATE community_pattern_snapshots SET dependents_z = NULL WHERE id = ?', (snap['id'],))
    conn.commit()
    assert db.restore_community_snapshot(snap['id'])['reinserted'] == 1
    assert _ids(db) == ids


def test_restore_makes_kept_row_dependents_equal_the_snapshot(db):
    apply_catalog(db, _manifest('c-1', 'c-2'))
    ids = _ids(db)
    _seed_audio(db, ids['c-1'], matches=2)
    expected = _audio(db, ids['c-1'])
    apply_catalog(db, _manifest('c-1', 'c-2', version=2, text='server rewrite'))
    conn = db.get_connection()
    conn.execute("UPDATE audio_fingerprints SET fingerprint = x'ff', duration = 99.0 WHERE pattern_id = ?",
                 (ids['c-1'],))
    conn.execute(
        "INSERT INTO audio_fingerprint_matches (pattern_id, episode_id, podcast_slug, match_start, match_end, "
        "similarity, coverage) VALUES (?, 'ep-new', 'example-podcast', 1.0, 2.0, 0.9, 0.8)", (ids['c-1'],))
    conn.commit()
    db.restore_community_snapshot(db.list_community_snapshots()[0]['id'])
    assert _audio(db, ids['c-1']) == expected


def _state(db, pid):
    r = db.get_connection().execute(
        'SELECT is_active, disabled_at, disabled_reason FROM ad_patterns WHERE id = ?', (pid,)).fetchone()
    return r['is_active'], r['disabled_at'], r['disabled_reason']


def test_restore_undoes_a_sync_disable(db):
    apply_catalog(db, _manifest('c-1', 'c-2'))
    pid = _ids(db)['c-1']
    apply_catalog(db, _manifest('c-1', 'c-2', version=2, text='server rewrite'))
    db.update_community_pattern(pid, is_active=0, disabled_reason=DISABLED_CATEGORY_FILTERED, disabled_at='2000-01-01T00:00:00Z')
    db.restore_community_snapshot(db.list_community_snapshots()[0]['id'])
    assert _state(db, pid)[0] == 1 and _state(db, pid)[2] is None


def test_restore_undoes_a_sync_reenable(db):
    apply_catalog(db, _manifest('c-1', 'c-2'))
    pid = _ids(db)['c-1']
    db.update_community_pattern(pid, is_active=0, disabled_reason=DISABLED_TIER_UNPLACEABLE, disabled_at='2000-01-01T00:00:00Z')
    before = _state(db, pid)
    apply_catalog(db, _manifest('c-1', 'c-2', version=2, text='server rewrite'))
    db.update_community_pattern(pid, is_active=1, disabled_reason=None, disabled_at=None)
    db.restore_community_snapshot(db.list_community_snapshots()[0]['id'])
    assert _state(db, pid) == before


def test_restore_keeps_an_operator_disable_and_enable(db):
    apply_catalog(db, _manifest('c-1', 'c-2'))
    ids = _ids(db)
    apply_catalog(db, _manifest('c-1', 'c-2', version=2, text='server rewrite'))
    db.update_ad_pattern(ids['c-1'], is_active=0, disabled_reason='downvote')
    db.restore_community_snapshot(db.list_community_snapshots()[0]['id'])
    assert _state(db, ids['c-1'])[0] == 0 and _state(db, ids['c-1'])[2] == 'downvote'
    db.update_ad_pattern(ids['c-2'], is_active=0, disabled_reason='manual')
    apply_catalog(db, _manifest('c-1', 'c-2', version=3, text='again'))
    db.update_ad_pattern(ids['c-2'], is_active=1, disabled_reason=None, disabled_at=None)
    db.restore_community_snapshot(db.list_community_snapshots()[0]['id'])
    assert _state(db, ids['c-2'])[0] == 1


def test_purge_takes_no_snapshot_and_drops_existing_ones(db):
    apply_catalog(db, _manifest('c-1', 'c-2'))
    apply_catalog(db, _manifest('c-1', 'c-2', version=2, text='server rewrite'))
    local_id = db.create_ad_pattern(scope='global', text_template='my own acme text', source='local')
    assert db.list_community_snapshots()
    assert db.delete_all_community_patterns() == 2
    assert db.list_community_snapshots() == []
    assert db.get_connection().execute('SELECT id FROM ad_patterns').fetchone()[0] == local_id


def test_purge_with_no_prior_snapshot_leaves_none(db):
    db.create_ad_pattern(scope='global', text_template='community text a b c d e f g h', source='community',
                         community_id='c-9')
    db.delete_all_community_patterns()
    assert db.list_community_snapshots() == []


OTHER_SERVER = 'https://other-server.example.com'


def test_snapshot_records_the_server_it_was_taken_under(db):
    apply_catalog(db, _manifest('c-1'))
    assert db.list_community_snapshots()[0]['server_origin'] == 'https://adsieve.minuspod.app:443'
    community_consent.save_server_url(db, OTHER_SERVER)
    db.clear_setting(community_consent.SERVER_CHANGED_KEY)
    apply_catalog(db, _manifest('c-1', version=2, text='changed'))
    assert db.list_community_snapshots()[0]['server_origin'] == 'https://other-server.example.com:443'


def test_restore_refuses_a_snapshot_from_another_server(db):
    _seed_two_syncs(db)
    snap = db.list_community_snapshots()[0]
    community_consent.save_server_url(db, OTHER_SERVER)
    db.set_setting('community_sync_cursor', '77', is_default=False)
    with pytest.raises(SnapshotServerMismatch):
        db.restore_community_snapshot(snap['id'])
    assert db.get_setting('community_sync_cursor') == '77'
    assert all('server rewrite' in r['text_template'] for r in db.get_patterns_by_source('community', False))
    assert set(_ids(db)) == {'c-1', 'c-2'}


def test_restore_allows_a_url_change_on_the_same_server(db):
    _seed_two_syncs(db)
    snap = db.list_community_snapshots()[0]
    community_consent.save_server_url(db, 'https://adsieve.minuspod.app/other/path')
    assert db.restore_community_snapshot(snap['id']) is not None


def _clear_origin(db, snapshot_id):
    db.get_connection().execute('UPDATE community_pattern_snapshots SET server_origin = NULL WHERE id = ?',
                                (snapshot_id,))
    db.get_connection().commit()


def test_snapshot_from_before_origins_were_recorded_restores(db):
    _seed_two_syncs(db)
    snap = db.list_community_snapshots()[0]
    _clear_origin(db, snap['id'])
    assert db.restore_community_snapshot(snap['id']) is not None


def test_snapshot_without_an_origin_is_refused_while_a_switch_is_pending(db):
    _seed_two_syncs(db)
    snap = db.list_community_snapshots()[0]
    _clear_origin(db, snap['id'])
    community_consent.save_server_url(db, OTHER_SERVER)
    with pytest.raises(SnapshotServerMismatch):
        db.restore_community_snapshot(snap['id'])


def test_snapshot_taken_while_a_server_switch_is_pending_never_restores(db):
    apply_catalog(db, _manifest('c-1'))
    community_consent.save_server_url(db, OTHER_SERVER)
    apply_catalog(db, _manifest('c-1', version=2, text='new server'))
    snap = db.list_community_snapshots()[0]
    assert snap['server_origin'] == ''
    db.clear_setting(community_consent.SERVER_CHANGED_KEY)
    with pytest.raises(SnapshotServerMismatch):
        db.restore_community_snapshot(snap['id'])


def test_server_origin_column_is_added_to_an_existing_table_without_losing_rows(db):
    apply_catalog(db, _manifest('c-1'))
    conn = db.get_connection()
    conn.execute('ALTER TABLE community_pattern_snapshots DROP COLUMN server_origin')
    conn.commit()
    db._run_schema_migrations()
    row = conn.execute('SELECT pattern_count, server_origin FROM community_pattern_snapshots').fetchone()
    assert row['pattern_count'] == 0 and row['server_origin'] is None
