"""Original-timeline listening positions: validation, storage, conversion on read, and the backfill before a cut map goes."""
import json

import pytest

import listening_position
import listening_sync
from database import Database
from listening_position import convert_progress, keep_in_chapter, to_cut, to_original

NOW = 1_800_000_000_000
SLUG = 'example-podcast'
EP = 'a1b2c3d4e5f0'


def cut(start, end):
    return {'start': start, 'end': end, 'replacement_duration': 0.0}


def beep_cut(start, end, beep=2.0):
    return {'start': start, 'end': end, 'replacement_duration': beep}


def chapters(*starts):
    return {'version': '1.2.0', 'chapters': [{'startTime': s, 'title': f'c{s}'} for s in starts]}


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.create_podcast(SLUG, 'https://example.com/a.xml', 'Example Podcast')
    instance.upsert_episode(SLUG, EP, title='Episode', status='processed', processed_version=1,
                            processed_file=f'episodes/{EP}.mp3')
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def set_cut(db, version, cuts, chapter_list=None):
    """Publish a cut the way finalize does: assets first, then the new version."""
    assets = {'applied_cuts': cuts}
    if chapter_list is not None:
        assets['chapters'] = chapter_list
    db.save_processing_assets(SLUG, EP, assets)
    db.upsert_episode(SLUG, EP, processed_version=version, processed_file=f'episodes/{EP}-v{version}.mp3')
    db.listening_version_changed(SLUG, EP, version)


def push(db, device='phone', position=10.0, at=NOW, profile=1, **extra):
    body = {'deviceId': device, 'clientTime': NOW, 'progress': [
        {'slug': SLUG, 'episodeId': EP, 'positionSeconds': position, 'played': False, 'changedAt': at, **extra}]}
    return listening_sync.sync(db, listening_sync.validate_request(body), NOW, profile_id=profile)


def pull(db, device='tablet', since=0, profile=1):
    body = {'deviceId': device, 'clientTime': NOW, 'since': since}
    rows = listening_sync.sync(db, listening_sync.validate_request(body), NOW, profile_id=profile)['progress']
    return rows[0] if rows else None


def row(position=50.0, version=1, original=None, audio=None, chapter=None):
    return {'position_seconds': position, 'processed_version': version, 'original_position_seconds': original,
            'audio': audio, 'chapter_original_start': chapter}


CONTEXT = (json.dumps([cut(100, 160), cut(300, 330)]), json.dumps(chapters(0, 100, 240)))


@pytest.mark.parametrize('original,expected', [
    (50, 50), (100, 100), (120, 100), (160, 100), (200, 140), (300, 240), (310, 240), (330, 240), (350, 260), (1000, 910)])
def test_to_cut_table_with_several_cuts(original, expected):
    assert to_cut(original, [cut(100, 160), cut(300, 330)]) == expected


@pytest.mark.parametrize('original,expected', [(0, 0), (10, 0), (30, 0), (40, 10), (1000, 970)])
def test_to_cut_with_a_cut_at_zero(original, expected):
    assert to_cut(original, [cut(0, 30)]) == expected


@pytest.mark.parametrize('original,expected', [
    (99.9, 99.9), (100, 102), (101, 102), (130, 102), (159.9, 102), (160, 102), (160.1, 102.1), (200, 142),
    (299.9, 241.9), (300, 244), (315, 244), (330, 244), (331, 245), (1000, 914)])
def test_a_point_inside_a_cut_maps_to_the_end_of_its_replacement(original, expected):
    assert to_cut(original, [beep_cut(100, 160), beep_cut(300, 330)]) == pytest.approx(expected)


@pytest.mark.parametrize('original,expected', [(99.9, 99.9), (100, 100), (130, 100), (160, 100), (160.1, 100.1)])
def test_a_point_inside_a_cut_without_a_replacement_maps_to_where_the_cut_was(original, expected):
    assert to_cut(original, [cut(100, 160)]) == pytest.approx(expected)


def test_a_point_inside_merged_overlapping_cuts_maps_past_every_replacement():
    cuts = [beep_cut(100, 160), beep_cut(150, 200, 3.0)]
    assert to_cut(155, cuts) == pytest.approx(105) and to_cut(200, cuts) == pytest.approx(105)


def test_to_cut_with_no_cuts_is_unchanged():
    assert to_cut(123.5, []) == 123.5 and to_original(123.5, []) == 123.5


def test_to_original_inverts_to_cut_outside_a_cut():
    cuts = [cut(100, 160), cut(300, 330)]
    for original in (5, 99, 170, 299, 340, 900):
        assert to_original(to_cut(original, cuts), cuts) == pytest.approx(original)


def test_a_span_without_its_own_replacement_uses_the_beep_length(monkeypatch):
    monkeypatch.setattr('audio_processor.get_replacement_duration', lambda: 2.0)
    assert to_cut(200, [{'start': 100, 'end': 160}]) == 142


def test_position_on_the_current_version_is_returned_as_stored():
    done = convert_progress(row(version=3), 3, CONTEXT)
    assert done == {'positionSeconds': 50.0, 'processedVersion': 3, 'converted': True, 'approximate': False}


def test_position_on_an_earlier_version_converts_through_the_original():
    done = convert_progress(row(position=80.0, version=1, original=200.0), 2, CONTEXT)
    assert done == {'positionSeconds': 140.0, 'processedVersion': 2, 'converted': True, 'approximate': False}


def test_a_point_inside_a_cut_lands_where_the_cut_was():
    assert convert_progress(row(version=1, original=120.0), 2, CONTEXT)['positionSeconds'] == 100.0


def test_a_point_inside_a_cut_with_a_replacement_lands_after_it():
    beeped = (json.dumps([beep_cut(100, 160)]), None)
    assert convert_progress(row(version=1, original=120.0), 2, beeped)['positionSeconds'] == 102.0


def test_the_chapter_rule_still_applies_after_a_point_inside_a_cut_moves_past_the_replacement():
    beeped = (json.dumps([beep_cut(100, 160)]), json.dumps(chapters(0, 50, 102)))
    done = convert_progress(row(version=1, original=120.0, chapter=30.0), 2, beeped)
    assert done['positionSeconds'] == 0.0
    done = convert_progress(row(version=1, original=120.0, chapter=120.0), 2, beeped)
    assert done['positionSeconds'] == 102.0


def test_earlier_version_without_an_original_position_cannot_convert():
    done = convert_progress(row(position=77.0, version=1), 2, CONTEXT)
    assert done == {'positionSeconds': 77.0, 'processedVersion': 1, 'converted': False, 'approximate': False}


def test_no_stored_cut_map_cannot_convert():
    assert convert_progress(row(version=1, original=200.0), 2, None)['converted'] is False


def test_publisher_audio_always_converts_best_effort_and_approximate():
    done = convert_progress(row(position=900.0, version=2, original=200.0, audio='publisher'), 2, CONTEXT)
    assert done['converted'] is True and done['approximate'] is True and done['positionSeconds'] == 140.0


def test_publisher_audio_without_an_original_position_is_unconverted_and_approximate():
    done = convert_progress(row(position=900.0, version=2, audio='publisher'), 2, CONTEXT)
    assert done['converted'] is False and done['approximate'] is True and done['positionSeconds'] == 900.0


def test_chapter_rule_keeps_the_position_in_the_saved_chapter():
    # original 200 -> cut 140, inside the chapter that starts at original 100 (cut 100), which ends at cut 180
    done = convert_progress(row(version=2, original=200.0, audio='publisher', chapter=100.0), 2, CONTEXT)
    assert done['positionSeconds'] == 140.0


def test_chapter_rule_moves_a_position_in_another_chapter_to_the_saved_chapter_start():
    # original 400 -> cut 310, past the chapter at cut 240; the saved chapter began at original 100 (cut 100)
    done = convert_progress(row(version=2, original=400.0, audio='publisher', chapter=100.0), 2, CONTEXT)
    assert done['positionSeconds'] == 100.0


def test_without_chapters_or_a_saved_chapter_the_position_converts_as_it_is():
    no_chapters = (CONTEXT[0], None)
    assert convert_progress(row(version=2, original=400.0, audio='publisher', chapter=100.0), 2, no_chapters)['positionSeconds'] == 310.0
    assert convert_progress(row(version=2, original=400.0, audio='publisher'), 2, CONTEXT)['positionSeconds'] == 310.0
    assert keep_in_chapter(5.0, 1.0, []) == 5.0


def test_validation_accepts_and_normalises_the_three_fields():
    item = listening_sync.validate_progress_item({
        'slug': SLUG, 'episodeId': EP, 'positionSeconds': 1, 'played': False, 'changedAt': 5,
        'originalPositionSeconds': 9.5, 'audio': 'publisher', 'chapterOriginalStartSeconds': 3})
    assert (item['originalPositionSeconds'], item['audio'], item['chapterOriginalStartSeconds']) == (9.5, 'publisher', 3.0)
    plain = listening_sync.validate_progress_item({
        'slug': SLUG, 'episodeId': EP, 'positionSeconds': 1, 'played': False, 'changedAt': 5})
    assert (plain['originalPositionSeconds'], plain['audio'], plain['chapterOriginalStartSeconds']) == (None, None, None)


@pytest.mark.parametrize('extra', [
    {'originalPositionSeconds': -1}, {'originalPositionSeconds': 'x'}, {'originalPositionSeconds': True},
    {'originalPositionSeconds': float('inf')}, {'audio': 'server_original'}, {'audio': 3},
    {'chapterOriginalStartSeconds': -0.5}, {'chapterOriginalStartSeconds': 'a'}])
def test_validation_refuses_bad_values(extra):
    with pytest.raises(ValueError):
        listening_sync.validate_progress_item({
            'slug': SLUG, 'episodeId': EP, 'positionSeconds': 1, 'played': False, 'changedAt': 5, **extra})


def test_sync_stores_and_returns_the_original_position(db):
    set_cut(db, 2, [cut(100, 160)])
    push(db, position=140.0, originalPositionSeconds=200.0, processedVersion=2)
    got = pull(db)
    assert got['positionSeconds'] == 140.0 and got['originalPositionSeconds'] == 200.0
    assert got['converted'] is True and got['approximate'] is False and got['processedVersion'] == 2


def test_a_2x_request_is_unchanged(db):
    push(db, position=42.0)
    got = pull(db)
    assert got['positionSeconds'] == 42.0 and got['stale'] is False
    assert 'originalPositionSeconds' not in got and got['converted'] is True


def test_recut_backfills_every_profile_and_reads_back_converted(db):
    second = db.create_profile('second-user', 'Second')['id']
    set_cut(db, 1, [cut(100, 160)])
    push(db, position=150.0)                       # cut 150 = original 210 on v1
    push(db, device='other', position=30.0, profile=second)
    set_cut(db, 2, [cut(100, 160), cut(200, 260)])  # the recut drops the v1 map
    rows = {r['profile_id']: r for r in db.get_connection().execute(
        'SELECT profile_id, original_position_seconds FROM listening_progress')}
    assert rows[1]['original_position_seconds'] == 210.0 and rows[second]['original_position_seconds'] == 30.0
    got = pull(db)
    assert got['processedVersion'] == 2 and got['converted'] is True
    assert got['positionSeconds'] == to_cut(210.0, [cut(100, 160), cut(200, 260)])
    assert got['originalPositionSeconds'] == 210.0 and got['stale'] is False
    assert pull(db, profile=second, device='x')['positionSeconds'] == 30.0


def test_rows_with_an_original_position_are_untouched_by_the_backfill(db):
    set_cut(db, 1, [cut(100, 160)])
    push(db, position=150.0, originalPositionSeconds=999.0)
    set_cut(db, 2, [])
    assert db.get_connection().execute(
        'SELECT original_position_seconds FROM listening_progress').fetchone()[0] == 999.0


def test_rows_on_another_version_or_publisher_audio_are_not_backfilled(db):
    set_cut(db, 1, [cut(100, 160)])
    push(db, device='a', position=150.0, processedVersion=0)
    push(db, device='b', position=150.0, at=NOW + 1, audio='publisher')
    db.save_processing_assets(SLUG, EP, {'applied_cuts': []})
    assert db.get_connection().execute(
        'SELECT original_position_seconds FROM listening_progress').fetchone()[0] is None


def test_full_reprocess_clear_backfills_before_the_details_go(db):
    set_cut(db, 1, [cut(100, 160)])
    push(db, position=150.0)
    db.clear_episode_details(SLUG, EP)
    assert db.get_connection().execute(
        'SELECT original_position_seconds FROM listening_progress').fetchone()[0] == 210.0


@pytest.mark.parametrize('clear', ['clear_episode_ad_data', 'batch_clear_episode_details', 'batch_clear_episode_ad_data'])
def test_every_clearing_path_backfills(db, clear):
    set_cut(db, 1, [cut(100, 160)])
    push(db, position=150.0)
    method = getattr(db, clear)
    method(SLUG, [EP]) if clear.startswith('batch') else method(SLUG, EP)
    assert db.get_connection().execute(
        'SELECT original_position_seconds FROM listening_progress').fetchone()[0] == 210.0


def test_a_backfill_failure_does_not_fail_the_run(db, monkeypatch):
    set_cut(db, 1, [cut(100, 160)])
    push(db, position=150.0)

    def boom(*_args):
        raise RuntimeError('boom')

    monkeypatch.setattr('database.listening.to_original', boom)
    db.save_processing_assets(SLUG, EP, {'applied_cuts': [cut(0, 5)]})
    assert json.loads(db.get_connection().execute(
        'SELECT applied_cuts_json FROM episode_details').fetchone()[0]) == [{'start': 0.0, 'end': 5.0, 'replacement_duration': 0.0}]


def test_a_late_position_on_the_old_version_is_returned_unconverted_to_every_device(db):
    set_cut(db, 1, [cut(100, 160)])
    set_cut(db, 2, [])
    push(db, device='phone', position=77.0, processedVersion=1)
    for device in ('tablet', 'watch'):
        got = pull(db, device=device)
        assert got['converted'] is False and got['positionSeconds'] == 77.0 and got['processedVersion'] == 1


def test_a_new_version_gives_stale_rows_a_new_seq_so_other_devices_read_them_converted(db):
    set_cut(db, 1, [cut(100, 160)])
    push(db, position=150.0)
    before = db.get_connection().execute('SELECT seq FROM listening_progress').fetchone()[0]
    first = listening_sync.sync(db, listening_sync.validate_request(
        {'deviceId': 'tablet', 'clientTime': NOW, 'since': 0}), NOW, profile_id=1)
    set_cut(db, 2, [])
    after = db.get_connection().execute('SELECT seq FROM listening_progress').fetchone()[0]
    assert after > before
    second = listening_sync.sync(db, listening_sync.validate_request(
        {'deviceId': 'tablet', 'clientTime': NOW, 'since': first['cursor']}), NOW, profile_id=1)
    assert second['progress'][0]['positionSeconds'] == 210.0 and second['progress'][0]['processedVersion'] == 2


def test_saved_chapter_rule_applies_on_read(db):
    set_cut(db, 1, [cut(100, 160)], chapters(0, 100, 240))
    push(db, position=900.0, audio='publisher', originalPositionSeconds=400.0, chapterOriginalStartSeconds=100.0)
    got = pull(db)
    assert got['approximate'] is True and got['positionSeconds'] == 100.0


def test_export_and_import_keep_the_three_fields(db):
    push(db, position=5.0, audio='publisher', originalPositionSeconds=7.0, chapterOriginalStartSeconds=2.0)
    exported = db.listening_export(profile_id=1)['progress'][0]
    assert (exported['originalPositionSeconds'], exported['audio'], exported['chapterOriginalStartSeconds']) == (7.0, 'publisher', 2.0)
    again = listening_sync.validate_progress_item(exported)
    assert again['originalPositionSeconds'] == 7.0 and again['audio'] == 'publisher'


def test_export_of_a_2x_row_has_no_new_keys(db):
    push(db, position=5.0)
    assert not {'originalPositionSeconds', 'audio', 'chapterOriginalStartSeconds'} & set(
        db.listening_export(profile_id=1)['progress'][0])


def test_module_exposes_the_tolerance():
    assert listening_position.CHAPTER_TOLERANCE > 0


def test_a_database_without_the_columns_gains_them_and_keeps_its_rows(db):
    push(db, position=5.0)
    conn = db.get_connection()
    for column in ('original_position_seconds', 'audio', 'chapter_original_start'):
        conn.execute(f'ALTER TABLE listening_progress DROP COLUMN {column}')
    conn.commit()
    db._run_schema_migrations()
    row = conn.execute('SELECT position_seconds, original_position_seconds, audio, chapter_original_start '
                       'FROM listening_progress').fetchone()
    assert tuple(row) == (5.0, None, None, None)


def test_one_batch_backfills_every_episode_with_its_own_cut_map_and_skips_an_unreadable_one(db):
    others = ['b1b1b1b1b1b1', 'c2c2c2c2c2c2', 'd3d3d3d3d3d3']
    for ident in others:
        db.upsert_episode(SLUG, ident, title=ident, status='processed', processed_file=f'episodes/{ident}.mp3')
        db.upsert_episode(SLUG, ident, processed_version=1)
    db.upsert_episode(SLUG, EP, processed_version=1)
    cuts = {EP: [cut(100, 160)], others[0]: [cut(10, 20)], others[1]: [cut(50, 80)]}
    for ident, cut_list in cuts.items():
        db.save_processing_assets(SLUG, ident, {'applied_cuts': cut_list})
    db.save_processing_assets(SLUG, others[2], {'applied_cuts': []})
    conn = db.get_connection()
    conn.execute("UPDATE episode_details SET applied_cuts_json = 'not json' "
                 "WHERE episode_id = (SELECT id FROM episodes WHERE episode_id = ?)", (others[2],))
    conn.commit()
    pid = db.get_podcast_row(SLUG)['id']
    conn.executemany(
        "INSERT INTO listening_progress (profile_id, podcast_id, episode_id, position_seconds, duration_seconds, played, "
        "processed_version, changed_at, device_id, seq, deleted) VALUES (1, ?, ?, 150.0, NULL, 0, 1, ?, 'phone', 0, 0)",
        [(pid, ident, NOW) for ident in (EP, *others)])
    conn.commit()
    db.batch_clear_episode_details(SLUG, [EP, *others])
    found = {r['episode_id']: r['original_position_seconds'] for r in conn.execute(
        'SELECT episode_id, original_position_seconds FROM listening_progress')}
    assert found == {EP: 210.0, others[0]: to_original(150.0, [cut(10, 20)]),
                     others[1]: to_original(150.0, [cut(50, 80)]), others[2]: None}
