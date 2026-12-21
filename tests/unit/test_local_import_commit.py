"""Tests for the commit half of local_import.py: staging/import-dir moves, embedded artwork extraction,
and the cross-worker (file + flock) job state. Uses real tiny mp3s (requires_ffmpeg) and
thread_fakes.SyncThread to run the background commit worker synchronously."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
# local_feed_builder.rebuild_local_feed (mocked per-test) pulls in main_app at import time, which
# defaults its data dir to /app/data and fails outside a container without this.
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='local-import-commit-test-'))

# The app loads first so its singletons bind to the data dir set above.
import main_app  # noqa: E402,F401
import local_import  # noqa: E402
from embedded_chapters import probe_chapters
from id3_chapters import ChapterTagError
from local_import import build_import_plan  # noqa: E402
from tests.unit.thread_fakes import SyncThread  # noqa: E402
from tests.unit.test_id3_chapter_preservation import _fixture

requires_ffmpeg = pytest.mark.skipif(
    shutil.which('ffmpeg') is None or shutil.which('ffprobe') is None,
    reason='ffmpeg/ffprobe not available')

NOW_ISO = '2026-08-27T00:00:00Z'
NOW_ISO_2 = '2026-08-28T00:00:00Z'

# Smallest valid JPEG magic-number prefix (mirrors test_episode_artwork_cache.py).
JPEG_BYTES = b'\xff\xd8\xff\xe0' + b'\x00' * 64


@pytest.fixture
def db_storage(tmp_path):
    """Fresh Database + Storage singletons sharing one data dir: Storage.__init__ builds its own
    Database, which returns the singleton created below, so db and storage.db share one connection."""
    from database import Database
    from storage import Storage

    Database._instance = None
    Storage._instance = None
    db = Database(data_dir=str(tmp_path))
    storage = Storage(str(tmp_path))
    yield db, storage
    Database._instance = None
    Storage._instance = None


@pytest.fixture
def local_feed(db_storage):
    db, _storage = db_storage
    slug = 'local-import-commit-test'
    db.create_podcast(slug, f'local://{slug}', 'Commit Test', feed_type='local')
    return slug


@pytest.fixture(scope='session')
def real_mp3_bytes(tmp_path_factory):
    """A small, structurally valid mp3, generated once per test session (same command as
    test_local_episode_api.py's fixture)."""
    if shutil.which('ffmpeg') is None:
        pytest.skip('ffmpeg not available')
    mp3_path = tmp_path_factory.mktemp('audio') / 'fixture.mp3'
    subprocess.run(
        ['ffmpeg', '-y', '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=mono',
         '-t', '1', '-q:a', '9', str(mp3_path)],
        check=True, capture_output=True,
    )
    return mp3_path.read_bytes()


def _commit_synchronously(slug, plan, db, storage, rebuild_side_effect=None):
    """start_commit, forcing the spawned thread to run inline so the job
    is 'done'/'error' by the time this returns."""
    with patch('local_feed_builder.rebuild_local_feed',
               side_effect=rebuild_side_effect) as mock_rebuild, \
         patch.object(local_import.threading, 'Thread', SyncThread):
        started, reason = local_import.start_commit(slug, plan, db=db, storage=storage)
    return started, reason, mock_rebuild


def _committed_ids(report):
    return sorted(item['episodeId'] for item in report['committed'])


# ---------------------------------------------------------------------------
# Pure (no ffmpeg) coverage: job state, dir paths, free-space/concurrent-start/slug refusals, thread-start failure.
# ---------------------------------------------------------------------------

def test_get_import_status_idle_for_unknown_slug():
    assert local_import.get_import_status('never-started') == {
        'state': 'idle', 'processed': 0, 'total': 0, 'startedAt': None,
    }


def test_get_import_status_does_not_create_jobs_dir(db_storage, local_feed):
    """Status polls are a read path: they must not create <data>/.import-jobs/ for a feed that
    never committed anything."""
    db, storage = db_storage
    slug = local_feed
    jobs_dir = storage.data_dir / '.import-jobs'
    assert not jobs_dir.exists()

    status = local_import.get_import_status(slug, storage)

    assert status['state'] == 'idle'
    assert not jobs_dir.exists()


def test_storage_import_dirs_paths(db_storage):
    _db, storage = db_storage

    staging = storage.import_staging_dir('myshow')
    assert staging == storage.data_dir / 'import-staging' / 'myshow'
    assert not staging.exists()
    created = storage.import_staging_dir('myshow', create=True)
    assert created == staging
    assert created.exists()

    source = storage.import_source_dir('myshow')
    assert source == storage.data_dir / 'import' / 'myshow'
    assert not source.exists()


def test_free_space_refusal(db_storage, local_feed, monkeypatch):
    db, storage = db_storage
    slug = local_feed
    plan = {
        'slug': slug, 'overwrite': False, 'planHash': 'x', 'entries': [],
        'rejected': [],
        'totals': {'importable': 0, 'rejected': 0, 'errors': 0,
                    'bytes': 10_000_000_000},
    }

    class FakeUsage:
        free = 1000

    monkeypatch.setattr(local_import.shutil, 'disk_usage', lambda path: FakeUsage())

    started, reason = local_import.start_commit(slug, plan, db=db, storage=storage)
    assert started is False
    assert reason == 'insufficient free disk space'
    assert local_import.get_import_status(slug, storage)['state'] == 'idle'


def test_concurrent_start_commit_refused(db_storage, local_feed):
    """Two start_commits racing for the same feed: the second's flock acquire fails while the first
    (simulated by holding the lock directly) is in flight, so exactly one wins."""
    db, storage = db_storage
    slug = local_feed
    plan = {
        'slug': slug, 'overwrite': False, 'planHash': 'x', 'entries': [],
        'rejected': [],
        'totals': {'importable': 0, 'rejected': 0, 'errors': 0, 'bytes': 0},
    }

    lock_fh = local_import._try_acquire_import_lock(storage, slug)
    assert lock_fh is not None
    try:
        started, reason = local_import.start_commit(slug, plan, db=db, storage=storage)
        assert started is False
        assert reason == 'import already running'
    finally:
        local_import._release_import_lock(lock_fh)


def test_start_commit_refuses_plan_slug_mismatch(db_storage, local_feed):
    db, storage = db_storage
    slug = local_feed
    plan = {
        'slug': 'a-totally-different-slug', 'overwrite': False, 'planHash': 'x',
        'entries': [], 'rejected': [],
        'totals': {'importable': 0, 'rejected': 0, 'errors': 0, 'bytes': 0},
    }

    started, reason = local_import.start_commit(slug, plan, db=db, storage=storage)
    assert started is False
    assert reason == 'plan slug mismatch'
    assert local_import.get_import_status(slug, storage)['state'] == 'idle'


def test_start_commit_clears_registry_when_thread_start_fails(db_storage, local_feed):
    db, storage = db_storage
    slug = local_feed
    plan = {
        'slug': slug, 'overwrite': False, 'planHash': 'x', 'entries': [],
        'rejected': [],
        'totals': {'importable': 0, 'rejected': 0, 'errors': 0, 'bytes': 0},
    }

    class ExplodingThread:
        def __init__(self, target=None, args=(), daemon=None):
            pass

        def start(self):
            raise RuntimeError('cannot start thread')

    with patch.object(local_import.threading, 'Thread', ExplodingThread):
        with pytest.raises(RuntimeError):
            local_import.start_commit(slug, plan, db=db, storage=storage)

    # No phantom 'running' job left behind that would block every future
    # start_commit for this feed.
    assert local_import.get_import_status(slug, storage)['state'] == 'idle'
    # The lock was released too, not just the state file, or a future start_commit would be
    # refused forever even though status reads idle.
    lock_fh = local_import._try_acquire_import_lock(storage, slug)
    assert lock_fh is not None
    local_import._release_import_lock(lock_fh)


def test_get_import_status_reads_directly_from_file_no_registry(db_storage, local_feed):
    """Status must be readable straight from the state file (no in-process registry), so a job state
    written by hand, standing in for another worker process, is visible as if start_commit ran here."""
    db, storage = db_storage
    slug = local_feed

    jobs_dir = storage.data_dir / '.import-jobs'
    jobs_dir.mkdir(parents=True, exist_ok=True)
    report = {'committed': [{'episodeId': 's01e01', 'audioFile': 'a.mp3', 'warnings': []}],
              'skipped': [], 'failed': [], 'queued': []}
    (jobs_dir / f'{slug}.json').write_text(json.dumps({
        'state': 'done', 'processed': 1, 'total': 1,
        'startedAt': NOW_ISO, 'report': report,
    }))

    status = local_import.get_import_status(slug, storage)
    assert status['state'] == 'done'
    assert status['processed'] == 1
    assert status['total'] == 1
    assert status['report'] == report


def test_a_commit_finishing_during_a_status_read_is_not_reported_interrupted(db_storage, local_feed):
    """The commit thread writes its final state, then frees the lock; a poll that sees the free lock must see that state."""
    db, storage = db_storage
    slug = local_feed
    local_import._write_job_state(storage, slug, {
        'state': 'running', 'processed': 0, 'total': 1, 'startedAt': NOW_ISO, 'report': None})
    done = {'state': 'done', 'processed': 1, 'total': 1, 'startedAt': NOW_ISO, 'report': {'committed': []}}

    def thread_finishes_first(*args):
        local_import._write_job_state(storage, slug, done)
        return False

    with patch.object(local_import, '_lock_is_held', thread_finishes_first):
        assert local_import.get_import_status(slug, storage)['state'] == 'done'
    assert local_import.get_import_status(slug, storage)['state'] == 'done'


def test_an_interrupted_import_is_logged(db_storage, local_feed, caplog):
    db, storage = db_storage
    local_import._write_job_state(storage, local_feed, {
        'state': 'running', 'processed': 0, 'total': 1, 'startedAt': NOW_ISO, 'report': None})
    with caplog.at_level('WARNING'):
        assert local_import.get_import_status(local_feed, storage)['state'] == 'error'
    assert 'reporting it interrupted' in caplog.text


def test_stale_running_state_with_free_lock_reports_interrupted(db_storage, local_feed):
    """A worker that crashed mid-commit (e.g. OOM-killed) leaves the state file on 'running' but the
    OS releases its flock; get_import_status must self-heal that into 'error', not claim the import
    is still going."""
    db, storage = db_storage
    slug = local_feed

    jobs_dir = storage.data_dir / '.import-jobs'
    jobs_dir.mkdir(parents=True, exist_ok=True)
    (jobs_dir / f'{slug}.json').write_text(json.dumps({
        'state': 'running', 'processed': 1, 'total': 3,
        'startedAt': NOW_ISO, 'report': None,
    }))
    # No lock held for this slug: the orphaned-state case.

    status = local_import.get_import_status(slug, storage)
    assert status['state'] == 'error'
    assert status['report']['error'] == 'import interrupted'

    # Self-healed: a second read (or a future start_commit) doesn't need to
    # re-derive it.
    status2 = local_import.get_import_status(slug, storage)
    assert status2['state'] == 'error'


# ---------------------------------------------------------------------------
# ffmpeg-backed commit behavior.
# ---------------------------------------------------------------------------

@requires_ffmpeg
def test_extract_embedded_artwork_none_when_no_picture_stream(real_mp3_bytes, tmp_path):
    from utils.audio import extract_embedded_artwork
    mp3_path = tmp_path / 'plain.mp3'
    mp3_path.write_bytes(real_mp3_bytes)
    assert extract_embedded_artwork(str(mp3_path)) is None


@requires_ffmpeg
def test_commit_three_entries_into_empty_feed(db_storage, local_feed, real_mp3_bytes):
    db, storage = db_storage
    slug = local_feed

    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)
    names = ['S01E01 - One.mp3', 'S01E02 - Two.mp3', 'S01E03 - Three.mp3']
    for name in names:
        (src_dir / name).write_bytes(real_mp3_bytes)

    sources = [src_dir / name for name in names]
    plan = build_import_plan(slug, sources, existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO)
    assert plan['totals']['errors'] == 0
    assert plan['totals']['importable'] == 3

    started, reason, mock_rebuild = _commit_synchronously(slug, plan, db, storage)
    assert started is True
    assert reason == 'started'

    status = local_import.get_import_status(slug, storage)
    assert status['state'] == 'done'
    assert status['processed'] == 3
    assert status['total'] == 3
    report = status['report']
    assert _committed_ids(report) == ['s01e01', 's01e02', 's01e03']
    # Every outcome record carries audioFile so a UI can map it to a file.
    for item in report['committed']:
        assert item['audioFile'] in names
    assert report['failed'] == []
    assert report['queued'] == []  # empty feed -> initial import never auto-queues

    mock_rebuild.assert_called_once_with(slug)

    for episode_id in ('s01e01', 's01e02', 's01e03'):
        episode = db.get_episode(slug, episode_id)
        assert episode is not None
        assert episode['status'] == 'discovered'
        original_path = storage.get_original_path(slug, episode_id)
        assert original_path.exists()
        # Report bug 1: original_file must be set on commit so
        # hasOriginalAudio is true immediately, not just after the first
        # processing run happens to write the column.
        assert episode['original_file'] == f'episodes/{episode_id}-original.mp3'

    # The import-dir audio was consumed by the move.
    for name in names:
        assert not (src_dir / name).exists()


@requires_ffmpeg
def test_import_retains_unsupported_chapter_source_and_commits_metadata(db_storage, local_feed, tmp_path):
    db, storage = db_storage
    source, _, _ = _fixture(tmp_path, 4)
    content = bytearray(source.read_bytes())
    content[content.index(b'CHAP') + 9] = 8
    source.write_bytes(content)
    with pytest.raises(ChapterTagError, match='Encrypted or compressed'):
        probe_chapters(str(source))
    directory = storage.import_source_dir(local_feed)
    directory.mkdir(parents=True)
    entry = directory / 'S01E01 - One.mp3'
    entry.write_bytes(content)
    plan = build_import_plan(local_feed, [entry], existing_ids=set(), overwrite=False, now_iso=NOW_ISO)
    started, reason, rebuild = _commit_synchronously(local_feed, plan, db, storage)
    assert started and reason == 'started'
    status = local_import.get_import_status(local_feed, storage)
    assert status['state'] == 'done'
    assert status['report']['failed'] == []
    assert _committed_ids(status['report']) == ['s01e01']
    episode = db.get_episode(local_feed, 's01e01')
    assert episode['status'] == 'discovered'
    assert episode['chapters_json'] is None
    assert storage.get_original_path(local_feed, 's01e01').read_bytes() == content
    rebuild.assert_called_once_with(local_feed)


@requires_ffmpeg
def test_second_commit_into_nonempty_feed_with_auto_process_queues(
        db_storage, local_feed, real_mp3_bytes):
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)

    first_audio = src_dir / 'S01E01 - One.mp3'
    first_audio.write_bytes(real_mp3_bytes)
    plan1 = build_import_plan(slug, [first_audio], existing_ids=set(),
                              overwrite=False, now_iso=NOW_ISO)
    started1, _reason1, _mock1 = _commit_synchronously(slug, plan1, db, storage)
    assert started1 is True
    status1 = local_import.get_import_status(slug, storage)
    assert _committed_ids(status1['report']) == ['s01e01']
    assert status1['report']['queued'] == []


    second_audio = src_dir / 'S01E02 - Two.mp3'
    second_audio.write_bytes(real_mp3_bytes)
    plan2 = build_import_plan(slug, [second_audio], existing_ids={'s01e01'},
                              overwrite=False, now_iso=NOW_ISO_2)
    started2, _reason2, _mock2 = _commit_synchronously(slug, plan2, db, storage)
    assert started2 is True

    status2 = local_import.get_import_status(slug, storage)
    report2 = status2['report']
    assert _committed_ids(report2) == ['s01e02']
    assert report2['queued'] == ['s01e02']


@requires_ffmpeg
def test_changed_file_after_scan_produces_per_file_error_and_imports_rest(
        db_storage, local_feed, real_mp3_bytes):
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)

    good = src_dir / 'S01E01 - Good.mp3'
    good.write_bytes(real_mp3_bytes)
    changed = src_dir / 'S01E02 - Changed.mp3'
    changed.write_bytes(real_mp3_bytes)

    plan = build_import_plan(slug, [good, changed], existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO)
    assert plan['totals']['errors'] == 0

    # Mutate the second file's size after the plan snapshot was taken.
    changed.write_bytes(real_mp3_bytes + b'\x00' * 256)

    started, _reason, _mock = _commit_synchronously(slug, plan, db, storage)
    assert started is True

    status = local_import.get_import_status(slug, storage)
    report = status['report']
    assert _committed_ids(report) == ['s01e01']
    assert len(report['failed']) == 1
    assert report['failed'][0] == {
        'episodeId': 's01e02', 'audioFile': 'S01E02 - Changed.mp3',
        'error': 'file changed since scan',
    }

    assert db.get_episode(slug, 's01e01') is not None
    assert db.get_episode(slug, 's01e02') is None
    # Untouched: a failed re-stat must never move the file.
    assert changed.exists()
    assert not storage.get_original_path(slug, 's01e02').exists()


@requires_ffmpeg
def test_mtime_only_change_after_scan_produces_per_file_error(
        db_storage, local_feed, real_mp3_bytes):
    """Same size, different mtime: a size-only re-stat would miss this."""
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)

    audio = src_dir / 'S01E01 - Pilot.mp3'
    audio.write_bytes(real_mp3_bytes)
    plan = build_import_plan(slug, [audio], existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO)
    assert plan['entries'][0]['errors'] == []
    original_mtime_ns = plan['entries'][0]['mtimeNs']

    # Rewrite the mtime only (same bytes, same size), far enough back that
    # even 1-second-resolution filesystems land in a different bucket.
    new_mtime_ns = original_mtime_ns - 5_000_000_000
    os.utime(audio, ns=(new_mtime_ns, new_mtime_ns))
    assert audio.stat().st_mtime_ns != original_mtime_ns
    assert audio.stat().st_size == plan['entries'][0]['bytes']

    started, _reason, _mock = _commit_synchronously(slug, plan, db, storage)
    assert started is True

    report = local_import.get_import_status(slug, storage)['report']
    assert report['committed'] == []
    assert report['failed'][0]['error'] == 'file changed since scan'
    assert db.get_episode(slug, 's01e01') is None
    assert audio.exists()


@requires_ffmpeg
def test_overwrite_clears_processing_columns_and_artwork(
        db_storage, local_feed, real_mp3_bytes):
    """Overwrite must be a full reset: a stale new_duration, ads_removed, processed_version,
    error_message, ad_detection_status and cached artwork must not survive into the re-imported
    episode, or the rebuilt RSS advertises the previous audio's duration."""
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)

    audio = src_dir / 'S01E01 - Pilot.mp3'
    audio.write_bytes(real_mp3_bytes)
    plan1 = build_import_plan(slug, [audio], existing_ids=set(),
                              overwrite=False, now_iso=NOW_ISO)
    started1, _r1, _m1 = _commit_synchronously(slug, plan1, db, storage)
    assert started1 is True

    # Simulate a completed processing run's leftovers on this episode.
    db.upsert_episode(
        slug, 's01e01',
        status='processed', new_duration=42.0, ads_removed=7,
        ads_removed_firstpass=4, ads_removed_secondpass=3,
        processed_version=2, error_message='a previous failure',
        ad_detection_status='completed', processed_file='s01e01-v2.mp3',
    )
    storage.save_episode_artwork(slug, 's01e01', JPEG_BYTES, 'image/jpeg', evict=False)
    assert storage.has_episode_artwork(slug, 's01e01')


    audio2 = src_dir / 'S01E01 - Pilot.mp3'
    audio2.write_bytes(real_mp3_bytes)
    plan2 = build_import_plan(slug, [audio2], existing_ids={'s01e01'},
                              overwrite=True, now_iso=NOW_ISO_2)
    assert plan2['entries'][0]['errors'] == []

    started2, _r2, _m2 = _commit_synchronously(slug, plan2, db, storage)
    assert started2 is True
    report2 = local_import.get_import_status(slug, storage)['report']
    assert report2['failed'] == []
    assert _committed_ids(report2) == ['s01e01']

    episode = db.get_episode(slug, 's01e01')
    assert episode['status'] == 'discovered'
    assert episode['new_duration'] is None
    assert episode['ads_removed'] == 0
    assert episode['ads_removed_firstpass'] == 0
    assert episode['ads_removed_secondpass'] == 0
    assert episode['processed_version'] == 0
    assert episode['error_message'] is None
    assert episode['ad_detection_status'] is None
    assert episode['processed_file'] is None
    # A fresh probe of the ~1s fixture, not the stale 42.0.
    assert episode['original_duration'] < 5.0
    assert not storage.has_episode_artwork(slug, 's01e01')
    assert storage.get_original_path(slug, 's01e01').exists()


@requires_ffmpeg
def test_overwrite_false_refuses_when_episode_created_after_plan(
        db_storage, local_feed, real_mp3_bytes):
    """The destructive reset is gated on plan['overwrite'], not row existence: a concurrent
    single-episode upload landing between the plan scan and the commit must not be clobbered by a
    plan built with overwrite=False."""
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)

    audio = src_dir / 'S01E01 - Pilot.mp3'
    audio.write_bytes(real_mp3_bytes)
    plan = build_import_plan(slug, [audio], existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO)
    assert plan['entries'][0]['errors'] == []

    # Simulate the concurrent creation: nothing existed when the plan was
    # scanned, but the episode exists by the time commit actually runs.
    db.upsert_episode(slug, 's01e01', status='discovered',
                      original_url='local://s01e01', title='Concurrent Upload')

    started, reason, _mock = _commit_synchronously(slug, plan, db, storage)
    assert started is False
    assert reason == 'episode changed or is already uploading; re-run scan'

    # Never clobbered: the concurrently-created row survives untouched, and
    # the plan's audio file was never moved.
    assert db.get_episode(slug, 's01e01')['title'] == 'Concurrent Upload'
    assert audio.exists()
    assert not storage.get_original_path(slug, 's01e01').exists()


@requires_ffmpeg
def test_overwrite_skips_when_episode_is_processing(
        db_storage, local_feed, real_mp3_bytes):
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)

    audio = src_dir / 'S01E01 - Pilot.mp3'
    audio.write_bytes(real_mp3_bytes)
    plan1 = build_import_plan(slug, [audio], existing_ids=set(),
                              overwrite=False, now_iso=NOW_ISO)
    started1, _r1, _m1 = _commit_synchronously(slug, plan1, db, storage)
    assert started1 is True

    db.upsert_episode(slug, 's01e01', status='processing')

    audio2 = src_dir / 'S01E01 - Pilot.mp3'
    audio2.write_bytes(real_mp3_bytes)
    plan2 = build_import_plan(slug, [audio2], existing_ids={'s01e01'},
                              overwrite=True, now_iso=NOW_ISO_2)

    started2, reason2, _m2 = _commit_synchronously(slug, plan2, db, storage)
    assert started2 is False
    assert reason2 == 'episode changed or is already uploading; re-run scan'
    assert db.get_episode(slug, 's01e01')['status'] == 'processing'
    # Untouched: the file mid-processing must never be replaced.
    assert audio2.exists()


@requires_ffmpeg
def test_overwrite_resets_episode_details(db_storage, local_feed, real_mp3_bytes):
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)

    audio = src_dir / 'S01E01 - Pilot.mp3'
    audio.write_bytes(real_mp3_bytes)
    plan1 = build_import_plan(slug, [audio], existing_ids=set(),
                              overwrite=False, now_iso=NOW_ISO)
    started1, _r1, _m1 = _commit_synchronously(slug, plan1, db, storage)
    assert started1 is True
    assert _committed_ids(local_import.get_import_status(slug, storage)['report']) == ['s01e01']

    # Simulate prior processing output that a full reset must clear.
    storage.save_transcript(slug, 's01e01', 'a previous transcript')
    assert storage.get_transcript(slug, 's01e01') == 'a previous transcript'


    audio2 = src_dir / 'S01E01 - Pilot.mp3'
    audio2.write_bytes(real_mp3_bytes)
    plan2 = build_import_plan(slug, [audio2], existing_ids={'s01e01'},
                              overwrite=True, now_iso=NOW_ISO_2)
    assert plan2['entries'][0]['errors'] == []

    started2, _r2, _m2 = _commit_synchronously(slug, plan2, db, storage)
    assert started2 is True

    status2 = local_import.get_import_status(slug, storage)
    assert _committed_ids(status2['report']) == ['s01e01']
    assert status2['report']['failed'] == []
    assert storage.get_transcript(slug, 's01e01') is None
    assert storage.get_original_path(slug, 's01e01').exists()


@requires_ffmpeg
def test_overwrite_replaces_wide_id_row_instead_of_duplicating(
        db_storage, local_feed, real_mp3_bytes):
    """A pre-fix wide-spelled row (s01e0006, imported before id canonicalization) must be replaced
    by an overwrite commit of the same logical episode, not left behind beside a second row under
    the canonical id (s01e06)."""
    db, storage = db_storage
    slug = local_feed

    # Pre-seed a wide id row with a real file on disk, as if imported
    # before id canonicalization existed.
    wide_id = 's01e0006'
    db.upsert_episode(
        slug, wide_id, original_url=f'local://{wide_id}',
        status='discovered', title='Old Wide Import',
        season_number=1, episode_number=6,
        published_at=NOW_ISO, original_duration=1.0,
    )
    wide_original_path = storage.get_original_path(slug, wide_id)
    wide_original_path.write_bytes(real_mp3_bytes)
    assert wide_original_path.exists()

    # Scan the same logical episode (mints canonical id s01e06) for a fresh
    # import, with overwrite on.
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)
    audio = src_dir / 'S01E06 - Pilot.mp3'
    audio.write_bytes(real_mp3_bytes)
    plan = build_import_plan(slug, [audio], existing_ids={wide_id},
                             overwrite=True, now_iso=NOW_ISO_2)
    entry = plan['entries'][0]
    assert entry['episodeId'] == 's01e06'
    assert entry['replacesExisting'] is True
    assert entry['replacesExistingId'] == wide_id
    assert entry['errors'] == []

    started, _reason, _mock = _commit_synchronously(slug, plan, db, storage)
    assert started is True
    report = local_import.get_import_status(slug, storage)['report']
    assert report['failed'] == []
    assert _committed_ids(report) == ['s01e06']

    # Exactly one row survives, under the canonical id, not two.
    assert db.get_episode(slug, wide_id) is None
    assert db.get_episode(slug, 's01e06') is not None
    _, total = db.get_episodes(slug, status='all', limit=100)
    assert total == 1

    # The wide row's original file is gone; the canonical one exists.
    assert not wide_original_path.exists()
    assert storage.get_original_path(slug, 's01e06').exists()


@requires_ffmpeg
def test_wide_id_collision_without_overwrite_still_errors(
        db_storage, local_feed, real_mp3_bytes):
    """Without overwrite, a wide-id collision is a plain collision error, as a same-spelled collision
    would be; nothing on disk or in the database is touched."""
    db, storage = db_storage
    slug = local_feed

    wide_id = 's01e0006'
    db.upsert_episode(
        slug, wide_id, original_url=f'local://{wide_id}',
        status='discovered', title='Old Wide Import',
        season_number=1, episode_number=6,
        published_at=NOW_ISO, original_duration=1.0,
    )
    wide_original_path = storage.get_original_path(slug, wide_id)
    wide_original_path.write_bytes(real_mp3_bytes)

    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)
    audio = src_dir / 'S01E06 - Pilot.mp3'
    audio.write_bytes(real_mp3_bytes)
    plan = build_import_plan(slug, [audio], existing_ids={wide_id},
                             overwrite=False, now_iso=NOW_ISO_2)
    entry = plan['entries'][0]
    assert entry['replacesExisting'] is True
    assert entry['replacesExistingId'] == wide_id
    assert entry['errors'] == ['episode s01e06 already exists']

    started, _reason, _mock = _commit_synchronously(slug, plan, db, storage)
    assert started is True
    report = local_import.get_import_status(slug, storage)['report']
    # Skipped at the plan level (errors non-empty), so it never reaches
    # _commit_entry.
    assert report['committed'] == []
    assert any(s['episodeId'] == 's01e06' for s in report['skipped'])

    assert db.get_episode(slug, wide_id) is not None
    assert wide_original_path.exists()
    assert audio.exists()


@requires_ffmpeg
def test_overwrite_with_both_wide_and_canonical_rows_resets_canonical_deterministically(
        db_storage, local_feed, real_mp3_bytes):
    """Both spellings present for one episode (s01e0006 and s01e06) is an inconsistent state, but an
    overwrite commit must still be deterministic: it resets the canonical-spelled row (s01e06) in place
    and leaves the wide-spelled row (s01e0006) untouched; cleanup is a manual operator step."""
    db, storage = db_storage
    slug = local_feed

    wide_id = 's01e0006'
    db.upsert_episode(
        slug, wide_id, original_url=f'local://{wide_id}',
        status='discovered', title='Old Wide Import',
        season_number=1, episode_number=6,
        published_at=NOW_ISO, original_duration=1.0,
    )
    wide_original_path = storage.get_original_path(slug, wide_id)
    wide_original_path.write_bytes(real_mp3_bytes)

    canonical_id = 's01e06'
    db.upsert_episode(
        slug, canonical_id, original_url=f'local://{canonical_id}',
        status='discovered', title='Canonical Import',
        season_number=1, episode_number=6,
        published_at=NOW_ISO, original_duration=1.0,
    )
    storage.save_transcript(slug, canonical_id, 'a previous transcript')
    assert storage.get_transcript(slug, canonical_id) == 'a previous transcript'

    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)
    audio = src_dir / 'S01E06 - Pilot.mp3'
    audio.write_bytes(real_mp3_bytes)
    plan = build_import_plan(
        slug, [audio], existing_ids={wide_id, canonical_id},
        overwrite=True, now_iso=NOW_ISO_2)
    entry = plan['entries'][0]
    assert entry['episodeId'] == canonical_id
    # Exact-spelled match wins deterministically over the wide one.
    assert entry['replacesExistingId'] == canonical_id
    assert entry['errors'] == []

    started, _reason, _mock = _commit_synchronously(slug, plan, db, storage)
    assert started is True
    report = local_import.get_import_status(slug, storage)['report']
    assert report['failed'] == []
    assert _committed_ids(report) == [canonical_id]

    # In-place reset of the canonical row: details cleared, row still there.
    assert db.get_episode(slug, canonical_id) is not None
    assert storage.get_transcript(slug, canonical_id) is None
    assert storage.get_original_path(slug, canonical_id).exists()

    # The wide row is untouched; leftover cleanup is a manual step.
    assert db.get_episode(slug, wide_id) is not None
    assert wide_original_path.exists()

    _, total = db.get_episodes(slug, status='all', limit=100)
    assert total == 2


@requires_ffmpeg
def test_commit_uses_plan_resolved_path_not_basename_lookup(
        db_storage, local_feed, real_mp3_bytes):
    """The commit engine uses the plan's own resolved path, not a basename lookup across staging + the
    import dir, so a same-named file in the other directory is never committed. A source='directory'
    plan never scanned staging, so it must not touch it though a finished commit usually sweeps it."""
    db, storage = db_storage
    slug = local_feed
    import_dir = storage.import_source_dir(slug)
    import_dir.mkdir(parents=True)
    staging_dir = storage.import_staging_dir(slug, create=True)

    name = 'S01E01 - Pilot.mp3'
    import_bytes = real_mp3_bytes
    staging_bytes = real_mp3_bytes + b'\x00' * 512  # distinguishable by length
    (import_dir / name).write_bytes(import_bytes)
    (staging_dir / name).write_bytes(staging_bytes)

    # Plan built only from the import dir: the same-named staging file must never be picked up,
    # even though basename resolution alone would be ambiguous.
    plan = build_import_plan(slug, [import_dir / name], existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO, source='directory')
    assert plan['entries'][0]['bytes'] == len(import_bytes)

    started, _reason, _mock = _commit_synchronously(slug, plan, db, storage)
    assert started is True
    assert local_import.get_import_status(slug, storage)['report']['failed'] == []

    committed_path = storage.get_original_path(slug, 's01e01')
    # The wrong (staging) bytes were never used as the source; the plan's own resolved import_dir
    # path won.
    assert committed_path.read_bytes() == import_bytes

    # The staging file was irrelevant to this plan, whose source was 'directory': such a commit
    # must never touch staging, so the unrelated file survives.
    assert (staging_dir / name).exists()
    assert (staging_dir / name).read_bytes() == staging_bytes


@requires_ffmpeg
def test_staged_audio_commits_and_cleans_up_staging(db_storage, local_feed, real_mp3_bytes):
    """Staged audio commits normally, its staging-dir sidecars are deleted
    after commit, and the now-empty staging dir is removed."""
    db, storage = db_storage
    slug = local_feed
    staging_dir = storage.import_staging_dir(slug, create=True)

    name = 'S01E01 - Pilot'
    (staging_dir / f'{name}.mp3').write_bytes(real_mp3_bytes)
    (staging_dir / f'{name}.txt').write_text('a description', encoding='utf-8')
    (staging_dir / f'{name}.jpg').write_bytes(JPEG_BYTES)

    sources = [staging_dir / f'{name}.mp3', staging_dir / f'{name}.txt',
              staging_dir / f'{name}.jpg']
    plan = build_import_plan(slug, sources, existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO)
    assert plan['entries'][0]['errors'] == []

    started, _reason, _mock = _commit_synchronously(slug, plan, db, storage)
    assert started is True
    report = local_import.get_import_status(slug, storage)['report']
    assert report['failed'] == []
    assert _committed_ids(report) == ['s01e01']

    episode = db.get_episode(slug, 's01e01')
    assert episode['description'] == 'a description'
    assert storage.has_episode_artwork(slug, 's01e01')

    # Staging is fully cleaned up: audio was moved, sidecars were deleted,
    # and the now-empty staging dir itself was removed.
    assert not (staging_dir / f'{name}.mp3').exists()
    assert not (staging_dir / f'{name}.txt').exists()
    assert not (staging_dir / f'{name}.jpg').exists()
    assert not staging_dir.exists()


@requires_ffmpeg
def test_oversized_description_file_is_capped_on_a_character_boundary(
        db_storage, local_feed, real_mp3_bytes):
    from utils.text import MAX_DESCRIPTION_BYTES

    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)

    name = 'S01E01 - Pilot'
    # 3-byte characters straddle the cut: the cap is not a multiple of 3 past the leading 'a'.
    text = 'a' + '\u20ac' * MAX_DESCRIPTION_BYTES
    (src_dir / f'{name}.mp3').write_bytes(real_mp3_bytes)
    (src_dir / f'{name}.txt').write_text(text, encoding='utf-8')

    plan = build_import_plan(slug, [src_dir / f'{name}.mp3', src_dir / f'{name}.txt'],
                             existing_ids=set(), overwrite=False, now_iso=NOW_ISO)
    started, _reason, _mock = _commit_synchronously(slug, plan, db, storage)
    assert started is True
    assert local_import.get_import_status(slug, storage)['report']['failed'] == []

    stored = db.get_episode(slug, 's01e01')['description']
    assert len(stored.encode('utf-8')) <= MAX_DESCRIPTION_BYTES
    assert len(stored.encode('utf-8')) > MAX_DESCRIPTION_BYTES - 3
    assert stored == text[:len(stored)]


@requires_ffmpeg
def test_import_dir_sidecars_consumed_on_successful_commit(db_storage, local_feed, real_mp3_bytes):
    """Operator ruling: a successfully committed entry's sidecars are consumed regardless of source;
    the user-managed import dir is not special-cased to leave them behind."""
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)

    name = 'S01E01 - Pilot'
    (src_dir / f'{name}.mp3').write_bytes(real_mp3_bytes)
    (src_dir / f'{name}.txt').write_text('a description', encoding='utf-8')
    (src_dir / f'{name}.jpg').write_bytes(JPEG_BYTES)

    sources = [src_dir / f'{name}.mp3', src_dir / f'{name}.txt',
              src_dir / f'{name}.jpg']
    plan = build_import_plan(slug, sources, existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO)

    started, _reason, _mock = _commit_synchronously(slug, plan, db, storage)
    assert started is True
    assert local_import.get_import_status(slug, storage)['report']['failed'] == []

    assert not (src_dir / f'{name}.mp3').exists()
    assert not (src_dir / f'{name}.txt').exists()
    assert not (src_dir / f'{name}.jpg').exists()


def test_import_dir_sidecars_of_rejected_entry_survive_commit(
        db_storage, local_feed, real_mp3_bytes):
    """A rejected/errored entry is never committed, so its import-dir
    sidecars must be left in place for the operator to fix and re-scan --
    only a SUCCESSFULLY committed entry's sidecars get consumed."""
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)

    # Bad naming scheme -> rejected outright (no episode id), sidecar has no
    # matching audio it can be committed under.
    (src_dir / 'not-a-valid-name.mp3').write_bytes(real_mp3_bytes)
    (src_dir / 'not-a-valid-name.txt').write_text('desc', encoding='utf-8')

    sources = [src_dir / 'not-a-valid-name.mp3', src_dir / 'not-a-valid-name.txt']
    plan = build_import_plan(slug, sources, existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO)
    assert plan['totals']['importable'] == 0

    started, _reason, _mock = _commit_synchronously(slug, plan, db, storage)
    assert started is True

    # Rejected before ever reaching _commit_entry: nothing moved, nothing
    # deleted.
    assert (src_dir / 'not-a-valid-name.mp3').exists()
    assert (src_dir / 'not-a-valid-name.txt').exists()


@requires_ffmpeg
def test_staging_swept_after_commit_even_with_rejected_files_present(
        db_storage, local_feed, real_mp3_bytes):
    """A finished commit removes a file the plan rejected outright (bad naming scheme) and the now-empty
    directory, but only when the plan's source included staging (source='staging' here). Skipped/errored
    entries' files are spared: see test_sweep_spares_skipped_and_errored_entry_files."""
    db, storage = db_storage
    slug = local_feed
    staging_dir = storage.import_staging_dir(slug, create=True)

    good_name = 'S01E01 - Pilot'
    (staging_dir / f'{good_name}.mp3').write_bytes(real_mp3_bytes)
    # A rejected file (bad naming scheme) that will still be sitting in
    # staging when the commit finishes.
    (staging_dir / 'stray-file.wav').write_bytes(b'\x00' * 16)

    sources = [staging_dir / f'{good_name}.mp3', staging_dir / 'stray-file.wav']
    plan = build_import_plan(slug, sources, existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO, source='staging')
    assert plan['totals']['rejected'] == 1

    started, _reason, _mock = _commit_synchronously(slug, plan, db, storage)
    assert started is True
    report = local_import.get_import_status(slug, storage)['report']
    assert _committed_ids(report) == ['s01e01']

    # Everything is gone: the committed audio (moved), the rejected leftover, and the directory itself.
    assert not staging_dir.exists()


@requires_ffmpeg
def test_sweep_spares_skipped_and_errored_entry_files(
        db_storage, local_feed, real_mp3_bytes):
    """The post-commit sweep removes only a committed entry's leftovers (already consumed by
    _commit_entry) and files the plan rejected outright; a skipped or errored entry's files are left
    for the operator to fix and rescan, so fixing a bad sidecar doesn't mean re-uploading the mp3."""
    db, storage = db_storage
    slug = local_feed
    staging_dir = storage.import_staging_dir(slug, create=True)

    good_name = 'S01E01 - Pilot'
    (staging_dir / f'{good_name}.mp3').write_bytes(real_mp3_bytes)

    # Skipped: valid audio, but the JSON sidecar next to it doesn't parse --
    # build_import_plan flags this entry with an error, so it's never
    # committed.
    skip_name = 'S01E02 - Bad Sidecar'
    (staging_dir / f'{skip_name}.mp3').write_bytes(real_mp3_bytes)
    (staging_dir / f'{skip_name}.json').write_text('not json', encoding='utf-8')

    # Errored at commit time: passes the scan cleanly, but its bytes change
    # before commit runs, so _commit_entry's TOCTOU guard rejects it.
    err_name = 'S01E03 - Changes After Scan'
    (staging_dir / f'{err_name}.mp3').write_bytes(real_mp3_bytes)

    # Rejected outright: never becomes a plan entry at all.
    (staging_dir / 'stray-file.wav').write_bytes(b'\x00' * 16)

    sources = [
        staging_dir / f'{good_name}.mp3',
        staging_dir / f'{skip_name}.mp3', staging_dir / f'{skip_name}.json',
        staging_dir / f'{err_name}.mp3',
        staging_dir / 'stray-file.wav',
    ]
    plan = build_import_plan(slug, sources, existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO, source='staging')

    skip_entry = next(e for e in plan['entries'] if e['episodeId'] == 's01e02')
    assert skip_entry['errors']

    (staging_dir / f'{err_name}.mp3').write_bytes(real_mp3_bytes + b'\x00' * 8)

    started, _reason, _mock = _commit_synchronously(slug, plan, db, storage)
    assert started is True
    report = local_import.get_import_status(slug, storage)['report']
    assert _committed_ids(report) == ['s01e01']
    assert [s['episodeId'] for s in report['skipped']] == ['s01e02']
    assert [f['episodeId'] for f in report['failed']] == ['s01e03']

    # Committed entry: audio moved, nothing left in staging for it.
    assert not (staging_dir / f'{good_name}.mp3').exists()
    # Skipped entry: audio AND the bad sidecar both survive.
    assert (staging_dir / f'{skip_name}.mp3').exists()
    assert (staging_dir / f'{skip_name}.json').exists()
    # Errored-at-commit entry: audio survives too.
    assert (staging_dir / f'{err_name}.mp3').exists()
    # A file the plan rejected outright is still swept.
    assert not (staging_dir / 'stray-file.wav').exists()
    # Something preserved remains, so the directory itself stays.
    assert staging_dir.exists()


@requires_ffmpeg
def test_invalid_sidecar_artwork_falls_back_to_embedded_with_warning(
        db_storage, local_feed, real_mp3_bytes):
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)

    name = 'S01E01 - Pilot'
    (src_dir / f'{name}.mp3').write_bytes(real_mp3_bytes)
    (src_dir / f'{name}.jpg').write_bytes(b'not actually an image')

    sources = [src_dir / f'{name}.mp3', src_dir / f'{name}.jpg']
    plan = build_import_plan(slug, sources, existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO)
    assert plan['entries'][0]['artworkFile'] == f'{name}.jpg'

    started, _reason, _mock = _commit_synchronously(slug, plan, db, storage)
    assert started is True
    report = local_import.get_import_status(slug, storage)['report']
    assert report['failed'] == []
    assert len(report['committed']) == 1
    warnings = report['committed'][0]['warnings']
    assert any('invalid' in w for w in warnings)
    # No embedded picture stream either (the fixture mp3 has none), so no
    # artwork ends up saved; the warning is what tells the operator why.
    assert not storage.has_episode_artwork(slug, 's01e01')


@requires_ffmpeg
def test_error_state_report_still_exposes_outcomes_before_crash(
        db_storage, local_feed, real_mp3_bytes):
    """Important fix: a crash outside the per-entry loop (here, the RSS
    rebuild step) must not swallow the outcomes already recorded for the
    entries that DID commit before the crash."""
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)
    audio = src_dir / 'S01E01 - Pilot.mp3'
    audio.write_bytes(real_mp3_bytes)
    plan = build_import_plan(slug, [audio], existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO)

    started, _reason, _mock = _commit_synchronously(
        slug, plan, db, storage, rebuild_side_effect=RuntimeError('boom'))
    assert started is True

    status = local_import.get_import_status(slug, storage)
    assert status['state'] == 'error'
    report = status['report']
    assert report['error'] == 'boom'
    assert len(report['committed']) == 1
    assert report['committed'][0]['episodeId'] == 's01e01'
    # The entry itself really did commit despite the later crash.
    assert db.get_episode(slug, 's01e01') is not None


@requires_ffmpeg
def test_commit_indexes_every_entry_in_one_batch(db_storage, local_feed, real_mp3_bytes,
                                                 monkeypatch):
    """Per-file indexing opened a write transaction per imported episode."""
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)
    names = ['S01E01 - Perihelion.mp3', 'S01E02 - Aphelion.mp3', 'S01E03 - Syzygy.mp3']
    for name in names:
        (src_dir / name).write_bytes(real_mp3_bytes)

    plan = build_import_plan(slug, [src_dir / name for name in names], existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO)

    batches = []
    real_index_episodes = db.index_episodes

    def spy_index_episodes(pairs, conn=None):
        batches.append(list(pairs))
        return real_index_episodes(pairs, conn=conn)

    singles = []
    monkeypatch.setattr(db, 'index_episodes', spy_index_episodes)
    monkeypatch.setattr(db, 'index_episode', lambda *a, **k: singles.append(a))

    _commit_synchronously(slug, plan, db, storage)

    assert singles == []
    assert len(batches) == 1
    assert sorted(pair[0] for pair in batches[0]) == ['s01e01', 's01e02', 's01e03']
    assert any(e['episodeId'] == 's01e01'
               for e in db.search_grouped('Perihelion')['episodes'])


@requires_ffmpeg
def test_entry_that_fails_after_upsert_is_still_indexed(db_storage, local_feed,
                                                        real_mp3_bytes, monkeypatch):
    """The row is committed by then, so skipping it leaves an episode that exists but
    cannot be found by search until the next full rebuild."""
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)
    (src_dir / 'S01E01 - Anemochory.mp3').write_bytes(real_mp3_bytes)

    plan = build_import_plan(slug, [src_dir / 'S01E01 - Anemochory.mp3'], existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO)

    def boom(_path):
        raise OSError('ffprobe died')

    monkeypatch.setattr(local_import, 'probe_chapters', boom)
    _commit_synchronously(slug, plan, db, storage)

    report = local_import.get_import_status(slug, storage)['report']
    assert [item['episodeId'] for item in report['failed']] == ['s01e01']
    assert db.get_episode(slug, 's01e01') is not None
    # Asserted on the index row, not through search: the episodes group's LIKE fallback
    # would find this title even with no index row at all.
    indexed = db.get_connection().execute(
        "SELECT 1 FROM search_index WHERE content_type = 'episode' "
        "AND content_id = ? AND podcast_slug = ?", ('s01e01', slug)).fetchone()
    assert indexed is not None


@requires_ffmpeg
def test_index_pass_runs_even_when_the_loop_raises(db_storage, local_feed, real_mp3_bytes,
                                                   monkeypatch):
    """Every row upserted so far is already committed, so an exception on the way out of
    the loop must not cost them their index rows."""
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)
    names = ['S01E01 - Halocline.mp3', 'S01E02 - Thermocline.mp3']
    for name in names:
        (src_dir / name).write_bytes(real_mp3_bytes)

    plan = build_import_plan(slug, [src_dir / name for name in names], existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO)

    calls = []

    def boom(*_args):
        calls.append(1)
        if len(calls) == 2:
            raise OSError('job state write failed')

    monkeypatch.setattr(local_import, '_bump_processed', boom)
    report = {'committed': [], 'skipped': [], 'failed': [], 'queued': []}
    with pytest.raises(OSError):
        local_import._commit_entries(slug, plan, db, storage, True, report)

    rows = db.get_connection().execute(
        "SELECT content_id FROM search_index "
        "WHERE content_type = 'episode' AND podcast_slug = ?", (slug,)).fetchall()
    assert sorted(row['content_id'] for row in rows) == ['s01e01', 's01e02']


@requires_ffmpeg
def test_failing_index_pass_does_not_mask_the_original_error(db_storage, local_feed,
                                                            real_mp3_bytes, monkeypatch):
    db, storage = db_storage
    slug = local_feed
    src_dir = storage.import_source_dir(slug)
    src_dir.mkdir(parents=True)
    (src_dir / 'S01E01 - Nephology.mp3').write_bytes(real_mp3_bytes)

    plan = build_import_plan(slug, [src_dir / 'S01E01 - Nephology.mp3'], existing_ids=set(),
                             overwrite=False, now_iso=NOW_ISO)

    def bump_boom(*_args):
        raise OSError('job state write failed')

    def index_boom(*_args, **_kwargs):
        raise RuntimeError('index blew up')

    monkeypatch.setattr(local_import, '_bump_processed', bump_boom)
    monkeypatch.setattr(db, 'index_episodes', index_boom)
    report = {'committed': [], 'skipped': [], 'failed': [], 'queued': []}
    with pytest.raises(OSError):
        local_import._commit_entries(slug, plan, db, storage, True, report)
