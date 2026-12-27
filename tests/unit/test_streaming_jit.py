"""Streaming JIT: chunk cut planning, tunable clipping and the hold generator."""
import os
import subprocess
import threading
import time
import types
import unittest.mock as mock

import pytest
from flask import Response

import streaming_jit
from config import resolve_stream_holds_per_worker
from tests.stream_helpers import seed_stream_run


class _StubDb:
    """Just enough of the Database interface for streaming_enabled()."""

    def __init__(self, raw):
        self._raw = raw

    def get_setting_bool(self, key, default):
        value = self._raw.get(key)
        if value is None:
            return default
        return str(value).lower() == 'true'

    def get_setting(self, key):
        return self._raw.get(key)

    def resolve_feed_bool(self, slug, column, setting_key, podcast=None):
        per_feed = (podcast or {}).get(column)
        return bool(per_feed) if per_feed is not None else self.get_setting_bool(setting_key, False)


def test_streaming_enabled_reads_setting():
    assert streaming_jit.streaming_enabled(_StubDb({'stream_jit_enabled': 'true'})) is True
    assert streaming_jit.streaming_enabled(_StubDb({'stream_jit_enabled': 'false'})) is False
    # Default is off: the setting row missing means disabled.
    assert streaming_jit.streaming_enabled(_StubDb({})) is False


@pytest.mark.parametrize('settings,podcast,episode,relay,expected', [
    ({'stream_jit_enabled': 'true'}, {'feed_type': 'subscribed'}, None, False, True),
    ({'stream_jit_enabled': 'false'}, {'feed_type': 'subscribed'}, None, False, False),
    ({'stream_jit_enabled': 'true'}, {'feed_type': 'subscribed'}, None, True, False),
    ({'stream_jit_enabled': 'true', 'stream_slots': '0'}, {'feed_type': 'subscribed'}, None, False, False),
    ({'stream_jit_enabled': 'true', 'stream_slots': '3'}, {'feed_type': 'subscribed'}, None, False, True),
    ({'stream_jit_enabled': 'true'}, {'feed_type': 'youtube'}, None, False, False),
    ({'stream_jit_enabled': 'true'}, {'feed_type': 'subscribed', 'passthrough_enabled': 1}, None, False, False),
    ({'stream_jit_enabled': 'true'}, {'feed_type': 'subscribed'}, {'passthrough_enabled': 1}, False, False),
])
def test_stream_eligible(settings, podcast, episode, relay, expected):
    assert streaming_jit.stream_eligible(_StubDb(settings), podcast, episode, relay=relay) is expected


def test_plan_keeps_no_cuts_keeps_everything():
    assert streaming_jit.plan_keeps([], 180.0) == [(0.0, 180.0)]


def test_plan_keeps_no_cuts_keeps_everything_at_other_chunk_lengths():
    assert streaming_jit.plan_keeps([], 300.0) == [(0.0, 300.0)]


def test_plan_keeps_clamps_and_drops_short_cuts():
    # A 1s cut is below MIN_CUT_SECONDS and must not fragment the chunk.
    assert streaming_jit.plan_keeps([(10.0, 11.0)], 180.0) == [(0.0, 180.0)]


def test_plan_keeps_cuts_a_middle_ad():
    keeps = streaming_jit.plan_keeps([(30.0, 60.0)], 180.0)
    assert keeps == [(0.0, 30.0), (60.0, 180.0)]


def test_plan_keeps_clamps_overhanging_cuts():
    # A lookahead detection can name a span crossing the chunk end.
    keeps = streaming_jit.plan_keeps([(170.0, 200.0)], 180.0)
    assert keeps == [(0.0, 170.0)]


def test_plan_keeps_merges_adjacent_cuts():
    keeps = streaming_jit.plan_keeps([(10.0, 20.0), (20.4, 40.0)], 180.0)
    assert keeps == [(0.0, 10.0), (40.0, 180.0)]


def test_plan_keeps_folds_sub_minimum_gap_into_cuts():
    # Two cuts separated by a 0.7s gap below MIN_KEEP_SECONDS cover the whole
    # chunk between them; the fragment is folded and nothing is emitted.
    keeps = streaming_jit.plan_keeps([(0.0, 89.5), (90.2, 180.0)], 180.0)
    assert keeps == []


def test_plan_keeps_whole_chunk_ad_emits_nothing():
    assert streaming_jit.plan_keeps([(0.0, 180.0)], 180.0) == []


HOLD_SLUG, HOLD_EPISODE = 'holdfeed', 'aabbccddeeff'


def _hold_with_paths(temp_dir, temp_db):
    """The preview file in temp_dir and a stream row for the hold generator to poll."""
    if temp_db.get_podcast_row(HOLD_SLUG) is None:
        temp_db.create_podcast(HOLD_SLUG, f'local://{HOLD_SLUG}', feed_type='local')
    return os.path.join(temp_dir, 'out.bin')


def _set_run(temp_db, state, **columns):
    seed_stream_run(temp_db, HOLD_SLUG, HOLD_EPISODE, state, **columns)


def _hold(temp_db, out, **kwargs):
    """A hold generator over ``out``."""
    return streaming_jit.stream_hold_generator(None, temp_db, HOLD_SLUG, HOLD_EPISODE, **kwargs)


def _paths_at(out):
    return mock.patch.object(streaming_jit, 'stream_paths',
                             side_effect=lambda storage, slug, episode_id: (out, out + '.json'))


def test_stream_hold_generator_tails_growing_file(temp_dir, temp_db):
    out = _hold_with_paths(temp_dir, temp_db)
    with open(out, 'wb') as f:
        f.write(b'chunk-one-')
    _set_run(temp_db, 'streaming')

    picked = []
    stop = threading.Event()

    def consume():
        for piece in _hold(temp_db, out):
            picked.append(piece)
            if len(picked) == 2:
                _set_run(temp_db, 'done')
                stop.set()

    with _paths_at(out), \
            mock.patch.object(streaming_jit, '_reader_can_wait', return_value=True):
        t = threading.Thread(target=consume)
        t.start()
        time.sleep(0.3)
        with open(out, 'ab') as f:
            f.write(b'chunk-two-')
        t.join(timeout=10)

    assert not t.is_alive()
    assert b''.join(picked) == b'chunk-one-chunk-two-'


def test_stream_hold_generator_ends_on_error_manifest(temp_dir, temp_db):
    out = _hold_with_paths(temp_dir, temp_db)
    _set_run(temp_db, 'error', error='boom')
    with _paths_at(out):
        got = list(_hold(temp_db, out))
    assert got == []


def test_stream_hold_generator_ends_when_done_without_more_bytes(temp_dir, temp_db):
    out = _hold_with_paths(temp_dir, temp_db)
    with open(out, 'wb') as f:
        f.write(b'all-of-it')
    _set_run(temp_db, 'done')
    with _paths_at(out):
        got = list(_hold(temp_db, out))
    assert b''.join(got) == b'all-of-it'


def test_declared_size_is_an_upper_bound_with_duration_and_margin():
    size = streaming_jit.declared_size_from_hints(3600, 10_000_000, '64k')
    assert size >= int(3600 * 64000 / 8)
    assert size > 10_000_000


def test_declared_size_without_duration_leaves_room_for_reencoding():
    size = streaming_jit.declared_size_from_hints(None, 1_000_000, '64k')
    assert size == 1_500_000 + streaming_jit.DECLARED_MARGIN_BYTES


def test_parse_range_header_supports_start_end_open_and_suffix():
    assert streaming_jit.parse_range_header('bytes=10-19', 100) == (10, 19)
    assert streaming_jit.parse_range_header('bytes=90-', 100) == (90, 99)
    assert streaming_jit.parse_range_header('bytes=-10', 100) == (90, 99)
    assert streaming_jit.parse_range_header('bytes=0-1', 100) == (0, 1)
    assert streaming_jit.parse_range_header('bytes=90-999', 100) == (90, 99)
    assert streaming_jit.parse_range_header('', 100) is None


def test_parse_range_header_rejects_unsatisfiable_and_malformed():
    with pytest.raises(streaming_jit.RangeNotSatisfiable):
        streaming_jit.parse_range_header('bytes=100-', 100)
    with pytest.raises(streaming_jit.RangeNotSatisfiable):
        streaming_jit.parse_range_header('bytes=9-3', 100)
    with pytest.raises(streaming_jit.RangeNotSatisfiable):
        streaming_jit.parse_range_header('bytes=nope-', 100)
    assert streaming_jit.parse_range_header('bytes=0-1,4-5', 100) is None


def test_fit_bitrate_lowers_to_fit_the_declared_size():
    assert streaming_jit._fit_bitrate('64k', 96000) == '64k'
    assert streaming_jit._fit_bitrate('64k', 50000) == '48k'
    assert streaming_jit._fit_bitrate('128k', 70000) == '64k'


def test_pad_stream_file_writes_an_exact_legal_ape_tag(temp_dir):
    path = os.path.join(temp_dir, 'stream.mp3')
    with open(path, 'wb') as f:
        f.write(b'audio-bytes')
    original = os.path.getsize(path)
    declared = original + 4096
    assert streaming_jit.pad_stream_file(path, declared) == declared
    assert os.path.getsize(path) == declared
    with open(path, 'rb') as f:
        data = f.read()
    assert data[original:original + 8] == b'APETAGEX'
    assert data[-32:-24] == b'APETAGEX'
    assert int.from_bytes(data[-20:-16], 'little') == 4096 - 32


def test_pad_stream_file_is_idempotent_when_already_full(temp_dir):
    path = os.path.join(temp_dir, 'stream.mp3')
    with open(path, 'wb') as f:
        f.write(b'audio-bytes')
    before = os.path.getsize(path)
    assert streaming_jit.pad_stream_file(path, before) == before
    assert os.path.getsize(path) == before


def test_stream_hold_generator_stops_at_the_requested_end(temp_dir, temp_db):
    out = _hold_with_paths(temp_dir, temp_db)
    with open(out, 'wb') as f:
        f.write(b'abcdef')
    _set_run(temp_db, 'done')
    with _paths_at(out):
        got = b''.join(_hold(temp_db, out, start=2, end=5))
    assert got == b'cdef'


def test_stream_hold_generator_can_serve_a_range_from_a_declared_file(temp_dir, temp_db):
    out = _hold_with_paths(temp_dir, temp_db)
    with open(out, 'wb') as f:
        f.write(b'0123456789' + bytes(90))
    _set_run(temp_db, 'done', declared_size=100)
    with _paths_at(out):
        got = b''.join(_hold(temp_db, out, start=90, end=99))
    assert got == bytes(10)


def test_canonical_etag_changes_only_with_the_feed_episode_or_size():
    one = streaming_jit.canonical_etag('feed', 'eid', 1000)
    assert one == streaming_jit.canonical_etag('feed', 'eid', 1000)
    assert one != streaming_jit.canonical_etag('feed', 'eid', 1001)
    assert one != streaming_jit.canonical_etag('feed', 'other', 1000)


def test_pad_stream_file_refuses_to_exceed_the_declared_size(temp_dir):
    path = os.path.join(temp_dir, 'stream.mp3')
    with open(path, 'wb') as f:
        f.write(b'audio-bytes')
    with pytest.raises(ValueError, match='declared'):
        streaming_jit.pad_stream_file(path, 4)


def test_pad_stream_file_is_exact_for_every_small_gap(temp_dir):
    original = b'audio-bytes'
    for gap in range(0, 301):
        path = os.path.join(temp_dir, f'gap-{gap}.mp3')
        with open(path, 'wb') as f:
            f.write(original)
        declared = len(original) + gap
        assert streaming_jit.pad_stream_file(path, declared) == declared
        with open(path, 'rb') as f:
            data = f.read()
        assert len(data) == declared, gap
        if gap >= streaming_jit.APE_TAG_MIN_BYTES:
            assert data[len(original):len(original) + 8] == b'APETAGEX', gap
            assert data[-32:-24] == b'APETAGEX', gap
            assert int.from_bytes(data[-20:-16], 'little') == gap - 32, gap
        else:
            assert data[len(original):] == bytes(gap), gap


def test_padded_mp3_decodes_to_the_same_samples_and_reports_finite_duration(temp_dir):
    source = os.path.join(temp_dir, 'source.mp3')
    padded = os.path.join(temp_dir, 'padded.mp3')
    subprocess.run(
        ['ffmpeg', '-y', '-v', 'error', '-f', 'lavfi',
         '-i', 'sine=frequency=440:duration=2', '-ac', '1', '-ar', '24000',
         '-b:a', '64k', '-write_xing', '0', '-id3v2_version', '0', source],
        check=True)
    with open(source, 'rb') as src, open(padded, 'wb') as dst:
        dst.write(src.read())
    declared = os.path.getsize(padded) + 4096
    streaming_jit.pad_stream_file(padded, declared)

    source_pcm = subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', source, '-f', 's16le', '-'],
        capture_output=True, check=True)
    padded_pcm = subprocess.run(
        ['ffmpeg', '-v', 'error', '-i', padded, '-f', 's16le', '-'],
        capture_output=True, check=True)
    assert padded_pcm.stderr == b''
    assert len(padded_pcm.stdout) == len(source_pcm.stdout)
    probe = subprocess.run(
        ['ffprobe', '-v', 'error', '-show_entries', 'format=duration',
         '-of', 'default=nw=1:nk=1', padded],
        capture_output=True, text=True, check=True)
    duration = float(probe.stdout.strip())
    decoded = len(padded_pcm.stdout) / 2 / 24000
    assert duration >= decoded - 0.05
    assert duration <= declared * 8 / 64000 + 0.25


def test_hold_generator_generator_exit_leaves_the_stream_and_row_intact(temp_dir, temp_db):
    out = _hold_with_paths(temp_dir, temp_db)
    with open(out, 'wb') as f:
        f.write(b'chunk-one-')
    _set_run(temp_db, 'streaming')
    with _paths_at(out):
        generator = _hold(temp_db, out)
        assert next(generator)
        generator.close()
        with open(out, 'rb') as f:
            assert f.read() == b'chunk-one-'
        assert temp_db.get_stream_run(HOLD_SLUG, HOLD_EPISODE)['state'] == 'streaming'
        with open(out, 'ab') as f:
            f.write(b'chunk-two-')
        _set_run(temp_db, 'done')
        rest = b''.join(_hold(temp_db, out, start=10))
    assert rest == b'chunk-two-'


def test_hold_generator_closes_after_the_listener_stall(temp_dir, temp_db, monkeypatch):
    """A connected client that stops reading has its response closed."""
    out = _hold_with_paths(temp_dir, temp_db)
    with open(out, 'wb') as f:
        f.write(b'chunk-one-')
    _set_run(temp_db, 'streaming')
    monkeypatch.setattr(streaming_jit, 'LISTENER_STALL_SECONDS', 0.2)
    with _paths_at(out):
        generator = _hold(temp_db, out)
        assert next(generator)
        started = time.monotonic()
        rest = b''.join(generator)
        assert rest == b''
        assert time.monotonic() - started < 5


def test_hold_generator_removes_its_listener_row_when_it_ends(temp_dir, temp_db):
    out = _hold_with_paths(temp_dir, temp_db)
    with open(out, 'wb') as f:
        f.write(b'chunk-one-chunk-two-')
    _set_run(temp_db, 'done')
    with _paths_at(out):
        list(_hold(temp_db, out))
    assert temp_db.stream_listener_summary(HOLD_SLUG, HOLD_EPISODE)['count'] == 0


def test_declared_size_handles_non_finite_duration():
    assert streaming_jit.declared_size_from_hints(float('inf'), None, '64k') is None
    assert streaming_jit.declared_size_from_hints(float('nan'), None, '64k') is None
    assert streaming_jit.declared_size_from_hints(
        float('inf'), 1000, '64k') == 1500 + streaming_jit.DECLARED_MARGIN_BYTES


def test_declared_size_caps_hostile_metadata():
    capped = streaming_jit.declared_size_from_hints(
        10 ** 12, 10 ** 15, '64k', max_bytes=100_000)
    assert capped == 100_000
    default_cap = streaming_jit.declared_size_from_hints(10 ** 12, 10 ** 15, '64k')
    assert default_cap == streaming_jit.DECLARED_SIZE_HARD_CAP_BYTES


def test_pad_stream_file_writes_a_large_gap_in_chunks(temp_dir):
    path = os.path.join(temp_dir, 'large-gap.mp3')
    with open(path, 'wb') as f:
        f.write(b'audio')
    gap = 2 * 1024 * 1024 + 17
    declared = os.path.getsize(path) + gap
    assert streaming_jit.pad_stream_file(path, declared) == declared
    with open(path, 'rb') as f:
        f.seek(5)
        assert f.read(8) == b'APETAGEX'
        f.seek(-32, os.SEEK_END)
        footer = f.read(32)
    assert footer[:8] == b'APETAGEX'
    assert int.from_bytes(footer[12:16], 'little') == gap - 32


def test_canonical_identity_caps_a_hostile_existing_declared_size(temp_dir, temp_db):
    out = _hold_with_paths(temp_dir, temp_db)
    _set_run(temp_db, 'fetching', declared_size=10 ** 15)
    with _paths_at(out):
        identity = streaming_jit.canonical_identity(
            None, temp_db, HOLD_SLUG, HOLD_EPISODE, persist=True)
    cap = streaming_jit.declared_size_cap_bytes()
    assert identity['declared_size'] == cap
    assert temp_db.get_stream_run(HOLD_SLUG, HOLD_EPISODE)['declared_size'] == cap


def _sweep_fixture(temp_db, storage, slug, eid, *, processed_at, version=1,
                   declared=9, done=True, status='processed',
                   processed_version=1):
    temp_db.create_podcast(slug, f'local://{slug}', feed_type='local')
    temp_db.upsert_episode(slug, eid, original_url=f'local://{eid}',
                           title='Episode', status='processing')
    temp_db.upsert_episode(slug, eid, status=status,
                           processed_at=processed_at,
                           processed_file=f'{eid}-v{version}.mp3',
                           processed_version=processed_version)
    out_path, manifest_path = streaming_jit.stream_paths(storage, slug, eid)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'x' * 9)
    seed_stream_run(temp_db, slug, eid, 'done' if done else 'streaming', declared_size=declared)
    streaming_jit._write_manifest(manifest_path, {'chunks': []})
    (manifest_path.parent / f'{eid}-v{version}.mp3').write_bytes(b'x' * 9)
    part = manifest_path.parent / f'{eid}-stream-part.mp3'
    part.write_bytes(b'partial')
    return out_path, manifest_path, part


def test_sweep_removes_a_replaced_stream_file_after_the_grace(temp_db, storage):
    slug, eid = 'sweepon', 'aabbccddeeff'
    out_path, manifest_path, part = _sweep_fixture(
        temp_db, storage, slug, eid,
        processed_at='2026-01-01T00:00:00Z')
    os.utime(part, (1750000000.0, 1750000000.0))

    removed, freed = streaming_jit.sweep_published_stream_files(
        storage, temp_db, now=1800000000.0)

    assert removed == 1 and freed > 16
    assert not out_path.exists()
    assert not part.exists()
    assert not manifest_path.exists()
    assert temp_db.get_stream_run(slug, eid) is None
    assert (manifest_path.parent / f'{eid}-v1.mp3').exists()


def test_sweep_keeps_a_recent_stream_file(temp_db, storage):
    from datetime import datetime, timezone
    from utils.time import ISO_FORMAT
    recent = datetime.fromtimestamp(1800000000.0 - 3600, tz=timezone.utc)
    slug, eid = 'sweeptwo', 'aabbccddeeff'
    out_path, manifest_path, part = _sweep_fixture(
        temp_db, storage, slug, eid,
        processed_at=recent.strftime(ISO_FORMAT))
    os.utime(part, (1800000000.0 - 3600, 1800000000.0 - 3600))

    removed, _ = streaming_jit.sweep_published_stream_files(
        storage, temp_db, now=1800000000.0)

    assert removed == 0
    assert out_path.exists()
    assert temp_db.get_stream_run(slug, eid) is not None


def test_sweep_keeps_a_stream_file_for_an_unprocessed_episode(temp_db, storage):
    """The stream still serves the player until the normal run publishes."""
    slug, eid = 'sweepthree', 'aabbccddeeff'
    out_path, manifest_path, _ = _sweep_fixture(
        temp_db, storage, slug, eid,
        processed_at='2026-01-01T00:00:00Z', status='processing')

    streaming_jit.sweep_published_stream_files(storage, temp_db, now=1800000000.0)

    assert out_path.exists()


def test_sweep_keeps_the_files_while_a_listener_is_connected(temp_db, storage):
    slug, eid = 'sweepfour', 'aabbccddeeff'
    out_path, manifest_path, part = _sweep_fixture(
        temp_db, storage, slug, eid,
        processed_at='2026-01-01T00:00:00Z', done=False)
    temp_db.upsert_stream_listener('lst', slug, eid, read_offset=0, wanted_offset=0, now=1800000000.0)

    removed, _ = streaming_jit.sweep_published_stream_files(
        storage, temp_db, now=1800000000.0)

    assert removed == 0
    assert out_path.exists() and part.exists() and manifest_path.exists()


def test_sweep_keeps_a_streamed_episode_whose_normal_run_has_not_published(temp_db, storage):
    slug, eid = 'sweepstreamed', 'aabbccddeeff'
    out_path, manifest_path, _ = _sweep_fixture(
        temp_db, storage, slug, eid,
        processed_at='2026-01-01T00:00:00Z', status='streamed')

    removed, _ = streaming_jit.sweep_published_stream_files(
        storage, temp_db, now=1800000000.0)

    assert removed == 0
    assert out_path.exists() and manifest_path.exists()


def _failed_stream(temp_db, storage, slug, eid, state):
    out_path, manifest_path, part = _sweep_fixture(
        temp_db, storage, slug, eid, processed_at='2026-01-01T00:00:00Z', status='streamed')
    seed_stream_run(temp_db, slug, eid, state, error='boom' if state == 'error' else None)
    return out_path, manifest_path, part


@pytest.mark.parametrize('state', ['error', 'cancelled'])
def test_sweep_removes_the_files_of_an_error_or_cancelled_stream_at_once(temp_db, storage, state):
    slug, eid = 'sweepfailed', 'aabbccddeeff'
    out_path, manifest_path, part = _failed_stream(temp_db, storage, slug, eid, state)

    removed, freed = streaming_jit.sweep_published_stream_files(storage, temp_db, now=1800000000.0)

    assert removed == 1 and freed > 0
    assert not out_path.exists() and not manifest_path.exists() and not part.exists()
    assert temp_db.get_stream_run(slug, eid)['state'] == state
    assert (manifest_path.parent / f'{eid}-v1.mp3').exists()


def test_sweep_removes_stream_files_that_no_row_names_once_they_are_old(temp_db, storage):
    slug, eid = 'sweeporphan', 'aabbccddeeff'
    temp_db.create_podcast(slug, f'local://{slug}', feed_type='local')
    out_path, manifest_path = streaming_jit.stream_paths(storage, slug, eid)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'x' * 9)
    manifest_path.write_text('{}')
    now = 1800000000.0

    for path in (out_path, manifest_path):
        os.utime(path, (now - 5, now - 5))
    assert streaming_jit.sweep_published_stream_files(storage, temp_db, now=now) == (0, 0)
    assert out_path.exists()

    for path in (out_path, manifest_path):
        os.utime(path, (now - 3600, now - 3600))
    removed, _ = streaming_jit.sweep_published_stream_files(storage, temp_db, now=now)
    assert removed == 1 and not out_path.exists() and not manifest_path.exists()


@pytest.mark.parametrize('state', ['done', 'paused', 'waiting', 'streaming'])
def test_sweep_keeps_the_preview_of_a_stream_that_is_still_served_or_running(temp_db, storage, state):
    slug, eid = 'sweepkeep', 'aabbccddeeff'
    out_path, manifest_path, _ = _failed_stream(temp_db, storage, slug, eid, state)

    removed, _ = streaming_jit.sweep_published_stream_files(storage, temp_db, now=1800000000.0)

    assert removed == 0
    assert out_path.exists() and manifest_path.exists()


def _hold_args(temp_dir, temp_db):
    out = _hold_with_paths(temp_dir, temp_db)
    with open(out, 'wb') as f:
        f.write(b'abcdef')
    return out


def test_the_hold_count_returns_to_zero_after_every_way_a_generator_can_end(temp_dir, temp_db):
    out = _hold_args(temp_dir, temp_db)
    _set_run(temp_db, 'done')
    with _paths_at(out):
        assert streaming_jit.active_holds() == 0
        built = _hold(temp_db, out)
        assert streaming_jit.active_holds() == 0  # built, never iterated
        built.close()
        assert streaming_jit.active_holds() == 0

        early = _hold(temp_db, out)
        next(early)
        assert streaming_jit.active_holds() == 1
        early.close()
        assert streaming_jit.active_holds() == 0

        assert b''.join(_hold(temp_db, out)) == b'abcdef'
        assert streaming_jit.active_holds() == 0

        failing = _hold(temp_db, out)
        with mock.patch.object(streaming_jit, '_hold_loop', side_effect=RuntimeError('boom')), \
                pytest.raises(RuntimeError):
            next(failing)
        assert streaming_jit.active_holds() == 0


def test_holds_are_available_only_below_the_per_worker_cap(temp_dir, temp_db):
    out = _hold_args(temp_dir, temp_db)
    _set_run(temp_db, 'streaming')
    temp_db.set_setting('stream_holds_per_worker', '1')
    with _paths_at(out):
        assert streaming_jit.holds_available(temp_db)
        held = _hold(temp_db, out)
        next(held)
        assert not streaming_jit.holds_available(temp_db)
        held.close()
        assert streaming_jit.holds_available(temp_db)


def test_the_per_worker_cap_follows_the_setting_and_its_env_default(temp_db, monkeypatch):
    assert resolve_stream_holds_per_worker(temp_db) == 4
    temp_db.set_setting('stream_holds_per_worker', '9')
    assert resolve_stream_holds_per_worker(temp_db) == 9
    temp_db.set_setting('stream_holds_per_worker', '65')
    assert resolve_stream_holds_per_worker(temp_db) == 4
    temp_db.clear_setting('stream_holds_per_worker')
    monkeypatch.setenv('STREAM_HOLDS_PER_WORKER', '2')
    assert resolve_stream_holds_per_worker(temp_db) == 2
    monkeypatch.setenv('STREAM_HOLDS_PER_WORKER', '0')
    assert resolve_stream_holds_per_worker(temp_db) == 4


def test_simultaneous_admissions_admit_exactly_the_cap(temp_db):
    cap = 3
    admitted, barrier = [], threading.Barrier(cap + 1)
    temp_db.set_setting('stream_holds_per_worker', str(cap))

    def admit():
        barrier.wait()
        response = streaming_jit.admit_hold(temp_db, lambda release: Response(b'x'))
        if response is not None:
            admitted.append(response)

    threads = [threading.Thread(target=admit) for _ in range(cap + 1)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert len(admitted) == cap
    assert streaming_jit.active_holds() == cap
    for response in admitted:
        response.close()
    assert streaming_jit.active_holds() == 0


def test_a_response_closed_without_iteration_releases_its_slot(temp_db):
    temp_db.set_setting('stream_holds_per_worker', '1')
    response = streaming_jit.admit_hold(temp_db, lambda release: Response(
        _hold(temp_db, None, release=release)))
    assert streaming_jit.active_holds() == 1
    assert streaming_jit.admit_hold(temp_db, lambda release: Response(b'x')) is None
    response.close()
    assert streaming_jit.active_holds() == 0


def test_a_slot_is_released_once_whether_the_generator_or_the_close_runs_first(temp_dir, temp_db):
    out = _hold_args(temp_dir, temp_db)
    _set_run(temp_db, 'done')
    temp_db.set_setting('stream_holds_per_worker', '2')
    with _paths_at(out):
        first = streaming_jit.admit_hold(temp_db, lambda release: Response(
            _hold(temp_db, out, release=release)))
        other = streaming_jit.admit_hold(temp_db, lambda release: Response(b'x'))
        assert b''.join(first.response) == b'abcdef'
        assert streaming_jit.active_holds() == 1
        first.close()
        assert streaming_jit.active_holds() == 1
        other.close()
        assert streaming_jit.active_holds() == 0


def test_a_failing_response_factory_releases_its_slot(temp_db):
    def boom(release):
        raise RuntimeError('boom')

    with pytest.raises(RuntimeError):
        streaming_jit.admit_hold(temp_db, boom)
    assert streaming_jit.active_holds() == 0


def test_the_hold_generator_polls_one_narrow_row(temp_dir, temp_db, monkeypatch):
    out = _hold_args(temp_dir, temp_db)
    _set_run(temp_db, 'streaming', stream_format={'bitrate': '64k', 'channels': 1, 'sample_rate': 24000})
    polls = []
    real = temp_db.get_stream_hold_state
    monkeypatch.setattr(temp_db, 'get_stream_hold_state',
                        lambda slug, episode_id: (polls.append(1), real(slug, episode_id))[1])
    naps = []

    def nap(seconds):
        naps.append(seconds)
        if len(naps) == 5:
            _set_run(temp_db, 'done')

    monkeypatch.setattr(streaming_jit, 'time', types.SimpleNamespace(
        monotonic=time.monotonic, time=time.time, sleep=nap))
    with _paths_at(out), mock.patch.object(streaming_jit, '_reader_can_wait', return_value=True):
        assert b''.join(_hold(temp_db, out)) == b'abcdef'
    assert len(naps) == 5
    assert len(polls) == 6


def test_partial_audio_is_probed_again_only_after_it_grew(temp_dir):
    path = os.path.join(temp_dir, 'a.part.mp3')
    with open(path, 'wb') as f:
        f.write(b'x' * 10)
    memo = {}
    with mock.patch.object(streaming_jit, '_probe_packets_reach', return_value=False) as probe:
        assert not streaming_jit._partial_audio_ready(path, 60.0, memo)
        assert not streaming_jit._partial_audio_ready(path, 60.0, memo)
        assert probe.call_count == 1
        with open(path, 'ab') as f:
            f.write(b'y' * 10)
        assert not streaming_jit._partial_audio_ready(path, 60.0, memo)
        assert probe.call_count == 2


def test_parse_open_range_matches_both_stream_routes():
    assert streaming_jit.parse_open_range(None) == (0, None, 200, {})
    assert streaming_jit.parse_open_range('bytes=0-') == (0, None, 200, {})
    assert streaming_jit.parse_open_range('bytes=5-') == (0, None, 200, {})
    assert streaming_jit.parse_open_range('bytes=5-9') == (
        5, 9, 206, {'Content-Range': 'bytes 5-9/*', 'Content-Length': '5'})
    assert streaming_jit.parse_open_range('BYTES=5-9') == (
        5, 9, 206, {'Content-Range': 'bytes 5-9/*', 'Content-Length': '5'})
    with pytest.raises(streaming_jit.RangeNotSatisfiable):
        streaming_jit.parse_open_range('bytes=9-5')


def test_parse_open_range_with_a_known_total():
    assert streaming_jit.parse_open_range(None, total=100) == (0, None, 200, {})
    assert streaming_jit.parse_open_range('bytes=0-', total=100) == (0, None, 200, {})
    assert streaming_jit.parse_open_range('bytes=40-', total=100) == (
        40, 99, 206, {'Content-Range': 'bytes 40-99/100', 'Content-Length': '60'})
    assert streaming_jit.parse_open_range('bytes=40-60', total=100) == (
        40, 60, 206, {'Content-Range': 'bytes 40-60/100', 'Content-Length': '21'})
    assert streaming_jit.parse_open_range('bytes=40-500', total=100) == (
        40, 99, 206, {'Content-Range': 'bytes 40-99/100', 'Content-Length': '60'})
    for header in ('bytes=100-', 'bytes=150-'):
        with pytest.raises(streaming_jit.RangeNotSatisfiable):
            streaming_jit.parse_open_range(header, total=100)
    assert streaming_jit.parse_open_range('bytes=40-', total=None) == (0, None, 200, {})


def test_list_streams_filters_and_caps_to_the_newest(temp_db):
    slug = 'listone'
    temp_db.create_podcast(slug, f'local://{slug}', feed_type='local')
    eids = []
    for i in range(3):
        eid = f'aabbccdd{i:04x}'
        temp_db.upsert_episode(slug, eid, original_url=f'local://{eid}', title=f'T{i}', status='streamed')
        seed_stream_run(temp_db, slug, eid, 'done', updated_at=f'2026-01-01T00:00:0{i}Z')
        eids.append(eid)
    newest_first = [eids[2], eids[1], eids[0]]
    assert [s['episodeId'] for s in streaming_jit.list_streams(temp_db)] == newest_first
    assert [s['episodeId'] for s in streaming_jit.list_streams(temp_db, slug='listone')] == newest_first
    assert streaming_jit.list_streams(temp_db, slug='other') == []
    one = streaming_jit.list_streams(temp_db, slug=slug, episode_id=eids[1])
    assert [s['title'] for s in one] == ['T1']
    assert streaming_jit.list_streams(temp_db, slug=slug, episode_id='ffffffffffff') == []
    with mock.patch.object(streaming_jit, 'STREAM_LIST_LIMIT', 2):
        assert [s['episodeId'] for s in streaming_jit.list_streams(temp_db)] == newest_first[:2]


def test_a_failed_stream_spends_one_retry_in_sql(temp_db, storage):
    slug, eid = 'retryone', 'aabbccddeeff'
    temp_db.create_podcast(slug, f'local://{slug}', feed_type='local')
    temp_db.upsert_episode(slug, eid, original_url=f'local://{eid}', title='Episode',
                           status='processing', retry_count=1)
    seed_stream_run(temp_db, slug, eid, 'streaming')
    out_path, _ = streaming_jit.stream_paths(storage, slug, eid)
    streaming_jit._conclude_stream(temp_db, slug, eid, out_path, 'error', error='boom')
    state = temp_db.get_episode_stream_state(slug, eid)
    assert state['retry_count'] == 2
    assert state['status'] == 'pending'
    assert temp_db.get_stream_run(slug, eid)['error'] == 'boom'


def test_release_unrunnable_streams_only_acts_with_no_stream_slots(temp_db):
    temp_db.set_setting('stream_jit_enabled', 'true')
    slug, eid = 'releaseone', 'aabbccddeeff'
    temp_db.create_podcast(slug, f'local://{slug}', feed_type='local')
    temp_db.upsert_episode(slug, eid, original_url=f'local://{eid}', title='Episode',
                           status='pending')
    temp_db.queue_episodes_for_processing(slug, [{
        'episode_id': eid, 'original_url': f'local://{eid}', 'title': 'Episode',
        'published_at': None, 'description': None, 'priority': 0}])
    temp_db.upsert_episode_for_processing(slug, eid, f'local://{eid}', title='Episode', lane='stream')
    temp_db.set_setting('stream_slots', '1')
    assert streaming_jit.release_unrunnable_streams(temp_db) == 0
    assert temp_db.get_queue_row_lane(slug, eid) == 'stream'
    temp_db.set_setting('stream_slots', '0')
    assert streaming_jit.release_unrunnable_streams(temp_db) == 1
    assert temp_db.get_queue_row_lane(slug, eid) is None
    temp_db.set_setting('stream_slots', '1')


def _run_row(state, retired=False):
    return {'state': state, 'retired': retired}


@pytest.mark.parametrize('status,run,facts,expected', [
    ('streamed', _run_row('done'), dict(preview_exists=True), 'hold'),
    ('streamed', _run_row('paused'), dict(preview_exists=True), 'hold'),
    ('streamed', _run_row('error'), dict(preview_exists=True), 'start'),
    ('streamed', _run_row('cancelled'), dict(preview_exists=True), 'start'),
    ('streamed', _run_row('done'), dict(preview_exists=False), 'start'),
    ('streamed', None, dict(preview_exists=True), 'start'),
    ('processing', _run_row('streaming'), dict(running=True, preview_exists=True), 'hold'),
    ('processing', None, dict(queued=True), 'hold'),
    ('processing', _run_row('waiting'), dict(preview_exists=True), 'hold'),
    ('processing', _run_row('waiting', retired=True), dict(), 'none'),
    ('processing', _run_row('paused'), dict(preview_exists=True), 'hold'),
    ('processing', _run_row('paused', retired=True), dict(preview_exists=True), 'none'),
    ('processing', _run_row('error'), dict(preview_exists=True), 'none'),
    ('processing', None, dict(), 'none'),
    ('discovered', None, dict(), 'start'),
    ('pending', None, dict(queued=True), 'hold'),
    ('discovered', _run_row('waiting'), dict(), 'hold'),
    ('discovered', _run_row('waiting', retired=True), dict(), 'start'),
    ('failed', None, dict(running=True), 'start'),
    ('permanently_failed', None, dict(running=True), 'none'),
    (None, None, dict(), 'start'),
])
def test_serve_decision_for_an_eligible_request(status, run, facts, expected):
    episode = {'status': status} if status else None
    assert streaming_jit.serve_decision(episode, run, streaming_jit.ServeFacts(True, **facts)) == expected


@pytest.mark.parametrize('status,run,facts,expected', [
    ('pending', None, dict(queued=True), 'none'),
    ('discovered', _run_row('waiting'), dict(), 'none'),
    ('discovered', None, dict(), 'start'),
    ('processing', None, dict(running=True), 'hold'),
    ('processing', None, dict(queued=True), 'hold'),
    ('streamed', _run_row('done'), dict(preview_exists=True), 'hold'),
])
def test_serve_decision_for_a_request_that_may_not_start_processing(status, run, facts, expected):
    decision = streaming_jit.serve_decision(
        {'status': status}, run, streaming_jit.ServeFacts(True, may_start=lambda: False, **facts))
    assert decision == expected


def test_serve_decision_is_none_for_an_ineligible_request_whatever_the_rows():
    assert streaming_jit.serve_decision(
        {'status': 'streamed'}, _run_row('done'), streaming_jit.ServeFacts(False, preview_exists=True)) == 'none'


def test_a_published_preview_file_is_not_served_by_the_decision():
    episode = {'status': 'streamed', 'processed_file': 'x-v1.mp3'}
    assert streaming_jit.serve_decision(
        episode, _run_row('done'), streaming_jit.ServeFacts(True, preview_exists=True)) == 'start'


@pytest.mark.parametrize('settings,podcast,episode', [
    ({'stream_jit_enabled': 'true'}, None, None),
    ({'stream_jit_enabled': 'true'}, {'feed_type': 'subscribed', 'skip_ad_detection': 1}, None),
    ({'stream_jit_enabled': 'true'}, {'feed_type': 'subscribed', 'detection_mode': 'cue_only'}, None),
    ({'stream_jit_enabled': 'true', 'llm_provider': 'none'}, {'feed_type': 'subscribed'}, None),
])
def test_stream_eligible_rejects_missing_podcast_ineligible_modes_and_disabled_llm(settings, podcast, episode):
    assert streaming_jit.stream_eligible(_StubDb(settings), podcast, episode, relay=False) is False


def test_stream_eligible_rejects_when_llm_disabled_returns_true():
    with mock.patch('llm_client.llm_disabled', return_value=True):
        assert streaming_jit.stream_eligible(
            _StubDb({'stream_jit_enabled': 'true'}), {'feed_type': 'subscribed'}, None, relay=False) is False


def test_serve_decision_joins_running_pending_episode_even_when_caller_may_not_start():
    decision = streaming_jit.serve_decision(
        {'status': 'pending'}, None,
        streaming_jit.ServeFacts(True, running=True, may_start=lambda: False))
    assert decision == 'hold'


def test_zero_block_is_64kib_and_ape_tag_has_no_stray_null_byte():
    assert len(streaming_jit.ZERO_BLOCK) == 64 * 1024
    header, item, padding, footer = streaming_jit._ape_tag_parts(streaming_jit.APE_TAG_MIN_BYTES)
    assert padding == 0
    assert item.endswith(streaming_jit.APE_ITEM_VALUE)
    assert len(header) + len(item) + padding + len(footer) == streaming_jit.APE_TAG_MIN_BYTES


def test_effective_holds_cap_respects_gunicorn_threads(temp_db, monkeypatch):
    temp_db.set_setting('stream_holds_per_worker', '12')
    monkeypatch.setenv('GUNICORN_THREADS', '6')
    assert streaming_jit._effective_holds_cap(temp_db) == 4
    monkeypatch.setenv('GUNICORN_THREADS', '2')
    assert streaming_jit._effective_holds_cap(temp_db) == 1
    monkeypatch.setenv('GUNICORN_THREADS', '1')
    assert streaming_jit._effective_holds_cap(temp_db) == 12


def test_partial_audio_throttles_probes_for_large_files_until_growth_or_backoff(temp_dir):
    path = os.path.join(temp_dir, 'large.part.mp3')
    with open(path, 'wb') as f:
        f.write(b'x' * (streaming_jit._PROBE_BACKOFF_MIN_SIZE + 1024))
    memo = {}
    clock = [100.0]
    fake_time = types.SimpleNamespace(monotonic=lambda: clock[0], time=time.time, sleep=time.sleep)
    with mock.patch.object(streaming_jit, 'time', fake_time), \
            mock.patch.object(streaming_jit, '_probe_packets_reach', return_value=False) as probe:
        assert not streaming_jit._partial_audio_ready(path, 60.0, memo)
        assert probe.call_count == 1
        with open(path, 'ab') as f:
            f.write(b'y' * 4096)
        clock[0] += 0.5
        assert not streaming_jit._partial_audio_ready(path, 60.0, memo)
        assert probe.call_count == 1
        clock[0] += streaming_jit._PROBE_BACKOFF_SECONDS
        assert not streaming_jit._partial_audio_ready(path, 60.0, memo)
        assert probe.call_count == 2


def test_ad_yield_latest_completed_run_skips_stream_runs():
    import ad_yield
    runs = [
        {'id': 1, 'status': 'completed', 'stats': {'mode': 'auto'}},
        {'id': 2, 'status': 'completed', 'stats': {'mode': 'stream'}},
        {'id': 3, 'status': 'completed', 'stats': {'mode': 'chapters'}},
    ]
    assert ad_yield.latest_completed_run(runs)['id'] == 1


def test_list_streams_reports_followup_queued_flag(temp_db):
    slug = 'listfollowup'
    temp_db.create_podcast(slug, f'local://{slug}', feed_type='local')
    temp_db.set_setting('stream_followup_enabled', 'true')
    temp_db.upsert_episode(slug, 'ep0000000001', original_url='local://1', title='Active', status='processing')
    seed_stream_run(temp_db, slug, 'ep0000000001', 'streaming', updated_at='2026-01-01T00:00:03Z')
    temp_db.upsert_episode(slug, 'ep0000000002', original_url='local://2', title='Queued', status='streamed')
    seed_stream_run(temp_db, slug, 'ep0000000002', 'done', updated_at='2026-01-01T00:00:02Z')
    temp_db.upsert_episode_for_processing(slug, 'ep0000000002', 'local://2', title='Queued')
    temp_db.upsert_episode(slug, 'ep0000000003', original_url='local://3', title='Kept', status='streamed')
    seed_stream_run(temp_db, slug, 'ep0000000003', 'done', updated_at='2026-01-01T00:00:01Z')

    by_id = {s['episodeId']: s['followupQueued'] for s in streaming_jit.list_streams(temp_db, slug=slug)}
    assert by_id == {'ep0000000001': True, 'ep0000000002': True, 'ep0000000003': False}

    temp_db.set_setting('stream_followup_enabled', 'false')
    by_id_off = {s['episodeId']: s['followupQueued'] for s in streaming_jit.list_streams(temp_db, slug=slug)}
    assert by_id_off['ep0000000001'] is False
    assert by_id_off['ep0000000002'] is True


def test_storage_stream_cleanup_and_listing_include_partial_downloads(storage):
    slug, eid = 'partclean', 'aabbccddeeff'
    ep_dir = storage.get_original_path(slug, eid).parent
    ep_dir.mkdir(parents=True, exist_ok=True)
    part = ep_dir / f'{eid}-original.part.mp3'
    part.write_bytes(b'partial-bytes')
    assert (slug, eid) in storage.list_stream_file_episodes()
    freed = storage.delete_stream_files(slug, eid)
    assert freed == len(b'partial-bytes')
    assert not part.exists()


def test_sweep_published_stream_files_skips_malformed_processed_at(temp_db, storage):
    slug, eid = 'badtime', 'aabbccddeeff'
    temp_db.create_podcast(slug, f'local://{slug}', feed_type='local')
    temp_db.upsert_episode(slug, eid, original_url=f'local://{eid}', title='Ep',
                           status='processed', processed_at='not-a-timestamp')
    seed_stream_run(temp_db, slug, eid, 'done')
    removed, freed = streaming_jit.sweep_published_stream_files(storage, temp_db, now=1800000000.0)
    assert (removed, freed) == (0, 0)
    assert temp_db.get_stream_run(slug, eid) is not None


def test_hold_loop_exits_immediately_on_shutdown_event(temp_dir, temp_db):
    out = _hold_args(temp_dir, temp_db)
    _set_run(temp_db, 'streaming')
    streaming_jit._shutdown_event.set()
    try:
        with _paths_at(out), mock.patch.object(streaming_jit, '_reader_can_wait', return_value=True):
            assert b''.join(_hold(temp_db, out)) == b''
    finally:
        streaming_jit._shutdown_event.clear()
