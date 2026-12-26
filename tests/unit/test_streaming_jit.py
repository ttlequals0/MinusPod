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


def _hold_with_paths(temp_dir):
    """Hold generator with stream_paths pointed at temp files in temp_dir."""
    out = os.path.join(temp_dir, 'out.bin')
    manifest = os.path.join(temp_dir, 'm.json')
    return out, manifest


def test_stream_hold_generator_tails_growing_file(temp_dir, temp_db):
    out, manifest = _hold_with_paths(temp_dir)
    with open(out, 'wb') as f:
        f.write(b'chunk-one-')
    streaming_jit._update_manifest(manifest, state='streaming', done=False)

    picked = []
    stop = threading.Event()

    def consume():
        for piece in streaming_jit.stream_hold_generator(None, temp_db, temp_dir, 'eid'):
            picked.append(piece)
            if len(picked) == 2:
                streaming_jit._update_manifest(manifest, done=True)
                stop.set()

    def fake_paths(storage, slug, episode_id):
        return out, manifest

    with mock.patch.object(streaming_jit, 'stream_paths', side_effect=fake_paths), \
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
    out, manifest = _hold_with_paths(temp_dir)
    streaming_jit._write_manifest(manifest, {'state': 'error', 'error': 'boom', 'done': False})
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        got = list(streaming_jit.stream_hold_generator(None, temp_db, temp_dir, 'eid'))
    assert got == []


def test_stream_hold_generator_ends_when_done_without_more_bytes(temp_dir, temp_db):
    out, manifest = _hold_with_paths(temp_dir)
    with open(out, 'wb') as f:
        f.write(b'all-of-it')
    streaming_jit._write_manifest(manifest, {'state': 'done', 'done': True})
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        got = list(streaming_jit.stream_hold_generator(None, temp_db, temp_dir, 'eid'))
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
    out, manifest = _hold_with_paths(temp_dir)
    with open(out, 'wb') as f:
        f.write(b'abcdef')
    streaming_jit._write_manifest(manifest, {'state': 'done', 'done': True})
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        got = b''.join(streaming_jit.stream_hold_generator(
            None, temp_db, temp_dir, 'eid', start=2, end=5))
    assert got == b'cdef'


def test_stream_hold_generator_can_serve_a_range_from_a_declared_file(temp_dir, temp_db):
    out, manifest = _hold_with_paths(temp_dir)
    with open(out, 'wb') as f:
        f.write(b'0123456789' + bytes(90))
    streaming_jit._write_manifest(manifest, {'state': 'done', 'done': True,
                                             'declared_size': 100})
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        got = b''.join(streaming_jit.stream_hold_generator(
            None, temp_db, temp_dir, 'eid', start=90, end=99))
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


def test_hold_generator_generator_exit_leaves_the_stream_and_manifest_intact(temp_dir, temp_db):
    out, manifest = _hold_with_paths(temp_dir)
    with open(out, 'wb') as f:
        f.write(b'chunk-one-')
    streaming_jit._write_manifest(manifest, {'state': 'streaming', 'done': False})
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        generator = streaming_jit.stream_hold_generator(None, temp_db, temp_dir, 'eid')
        assert next(generator)
        generator.close()
        with open(out, 'rb') as f:
            assert f.read() == b'chunk-one-'
        assert streaming_jit._read_manifest(manifest)['state'] == 'streaming'
        with open(out, 'ab') as f:
            f.write(b'chunk-two-')
        streaming_jit._update_manifest(manifest, state='done', done=True)
        rest = b''.join(streaming_jit.stream_hold_generator(
            None, temp_db, temp_dir, 'eid', start=10))
    assert rest == b'chunk-two-'


def test_hold_generator_closes_after_the_listener_stall(temp_dir, temp_db, monkeypatch):
    """A connected client that stops reading has its response closed."""
    out, manifest = _hold_with_paths(temp_dir)
    with open(out, 'wb') as f:
        f.write(b'chunk-one-')
    streaming_jit._write_manifest(manifest, {'state': 'streaming', 'done': False})
    monkeypatch.setattr(streaming_jit, 'LISTENER_STALL_SECONDS', 0.2)
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        generator = streaming_jit.stream_hold_generator(None, temp_db, temp_dir, 'eid')
        assert next(generator)
        started = time.monotonic()
        rest = b''.join(generator)
        assert rest == b''
        assert time.monotonic() - started < 5


def test_hold_generator_removes_its_listener_row_when_it_ends(temp_dir, temp_db):
    out, manifest = _hold_with_paths(temp_dir)
    with open(out, 'wb') as f:
        f.write(b'chunk-one-chunk-two-')
    streaming_jit._write_manifest(manifest, {'state': 'streaming', 'done': True})
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        list(streaming_jit.stream_hold_generator(None, temp_db, temp_dir, 'eid'))
    assert temp_db.stream_listener_summary(temp_dir, 'eid')['count'] == 0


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


def test_canonical_identity_caps_a_hostile_existing_declared_size(temp_dir):
    out, manifest = _hold_with_paths(temp_dir)
    streaming_jit._write_manifest(manifest, {
        'declared_size': 10 ** 15,
    })
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        identity = streaming_jit.canonical_identity(
            None, _StubDb({}), 'feed', 'abcdef123456', persist=True)
    cap = streaming_jit.declared_size_cap_bytes()
    assert identity['declared_size'] == cap
    assert streaming_jit._read_manifest(manifest)['declared_size'] == cap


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
    manifest = {'state': 'done' if done else 'streaming', 'done': done,
                'declared_size': declared}
    streaming_jit._write_manifest(manifest_path, manifest)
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


def _hold_args(temp_dir):
    out, manifest = _hold_with_paths(temp_dir)
    with open(out, 'wb') as f:
        f.write(b'abcdef')
    return out, manifest


def test_the_hold_count_returns_to_zero_after_every_way_a_generator_can_end(temp_dir, temp_db):
    out, manifest = _hold_args(temp_dir)
    streaming_jit._write_manifest(manifest, {'state': 'done', 'done': True})
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        assert streaming_jit.active_holds() == 0
        built = streaming_jit.stream_hold_generator(None, temp_db, 's', 'e')
        assert streaming_jit.active_holds() == 0  # built, never iterated
        built.close()
        assert streaming_jit.active_holds() == 0

        early = streaming_jit.stream_hold_generator(None, temp_db, 's', 'e')
        next(early)
        assert streaming_jit.active_holds() == 1
        early.close()
        assert streaming_jit.active_holds() == 0

        assert b''.join(streaming_jit.stream_hold_generator(None, temp_db, 's', 'e')) == b'abcdef'
        assert streaming_jit.active_holds() == 0

        failing = streaming_jit.stream_hold_generator(None, temp_db, 's', 'e')
        with mock.patch.object(streaming_jit, '_hold_loop', side_effect=RuntimeError('boom')), \
                pytest.raises(RuntimeError):
            next(failing)
        assert streaming_jit.active_holds() == 0


def test_holds_are_available_only_below_the_per_worker_cap(temp_dir, temp_db):
    out, manifest = _hold_args(temp_dir)
    streaming_jit._write_manifest(manifest, {'state': 'streaming', 'done': False})
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)), \
            mock.patch.object(streaming_jit, 'MAX_STREAM_HOLDS_PER_WORKER', 1):
        assert streaming_jit.holds_available()
        held = streaming_jit.stream_hold_generator(None, temp_db, 's', 'e')
        next(held)
        assert not streaming_jit.holds_available()
        held.close()
        assert streaming_jit.holds_available()


def test_simultaneous_admissions_admit_exactly_the_cap():
    cap = 3
    admitted, barrier = [], threading.Barrier(cap + 1)

    def admit():
        barrier.wait()
        response = streaming_jit.admit_hold(lambda release: Response(b'x'))
        if response is not None:
            admitted.append(response)

    with mock.patch.object(streaming_jit, 'MAX_STREAM_HOLDS_PER_WORKER', cap):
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
    with mock.patch.object(streaming_jit, 'MAX_STREAM_HOLDS_PER_WORKER', 1):
        response = streaming_jit.admit_hold(lambda release: Response(
            streaming_jit.stream_hold_generator(None, temp_db, 's', 'e', release=release)))
        assert streaming_jit.active_holds() == 1
        assert streaming_jit.admit_hold(lambda release: Response(b'x')) is None
        response.close()
        assert streaming_jit.active_holds() == 0


def test_a_slot_is_released_once_whether_the_generator_or_the_close_runs_first(temp_dir, temp_db):
    out, manifest = _hold_args(temp_dir)
    streaming_jit._write_manifest(manifest, {'state': 'done', 'done': True})
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)), \
            mock.patch.object(streaming_jit, 'MAX_STREAM_HOLDS_PER_WORKER', 2):
        first = streaming_jit.admit_hold(lambda release: Response(
            streaming_jit.stream_hold_generator(None, temp_db, 's', 'e', release=release)))
        other = streaming_jit.admit_hold(lambda release: Response(b'x'))
        assert b''.join(first.response) == b'abcdef'
        assert streaming_jit.active_holds() == 1
        first.close()
        assert streaming_jit.active_holds() == 1
        other.close()
        assert streaming_jit.active_holds() == 0


def test_a_failing_response_factory_releases_its_slot():
    def boom(release):
        raise RuntimeError('boom')

    with pytest.raises(RuntimeError):
        streaming_jit.admit_hold(boom)
    assert streaming_jit.active_holds() == 0


def test_the_hold_generator_rereads_the_manifest_only_when_it_changed(temp_dir, temp_db, monkeypatch):
    out, manifest = _hold_args(temp_dir)
    streaming_jit._write_manifest(manifest, {'state': 'streaming', 'done': False})
    reads = []
    real = streaming_jit._read_manifest
    monkeypatch.setattr(streaming_jit, '_read_manifest',
                        lambda path: (reads.append(path), real(path))[1])
    naps = []

    def nap(seconds):
        naps.append(seconds)
        if len(naps) == 5:
            streaming_jit._write_manifest(manifest, {'state': 'done', 'done': True})

    monkeypatch.setattr(streaming_jit, 'time', types.SimpleNamespace(
        monotonic=time.monotonic, time=time.time, sleep=nap))
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)), \
            mock.patch.object(streaming_jit, '_reader_can_wait', return_value=True):
        assert b''.join(streaming_jit.stream_hold_generator(None, temp_db, 's', 'e')) == b'abcdef'
    assert len(naps) == 5
    assert len(reads) == 2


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
    assert streaming_jit.parse_open_range('bytes=0-') == (
        0, None, 206, {'Content-Range': 'bytes 0-*/*'})
    assert streaming_jit.parse_open_range('bytes=0-', partial_from_zero=False) == (0, None, 200, {})
    assert streaming_jit.parse_open_range('bytes=5-9') == (
        5, 9, 206, {'Content-Range': 'bytes 5-9/*', 'Content-Length': '5'})
    with pytest.raises(streaming_jit.RangeNotSatisfiable):
        streaming_jit.parse_open_range('bytes=9-5')


def test_list_streams_filters_and_caps_to_the_newest(temp_db, storage):
    slug = 'listone'
    paths = []
    for i in range(3):
        eid = f'aabbccdd{i:04x}'
        _, manifest_path = streaming_jit.stream_paths(storage, slug, eid)
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        streaming_jit._write_manifest(manifest_path, {'state': 'done', 'title': f'T{i}'})
        os.utime(manifest_path, (1700000000 + i, 1700000000 + i))
        paths.append((eid, manifest_path))
    assert [s['episodeId'] for s in streaming_jit.list_streams(temp_db, storage)] == [
        paths[2][0], paths[1][0], paths[0][0]]
    assert [s['episodeId'] for s in streaming_jit.list_streams(temp_db, storage, slug='listone')] == [
        paths[2][0], paths[1][0], paths[0][0]]
    assert streaming_jit.list_streams(temp_db, storage, slug='other') == []
    one = streaming_jit.list_streams(temp_db, storage, slug=slug, episode_id=paths[1][0])
    assert [s['title'] for s in one] == ['T1']
    assert streaming_jit.list_streams(temp_db, storage, slug=slug, episode_id='ffffffffffff') == []
    with mock.patch.object(streaming_jit, 'STREAM_LIST_LIMIT', 2):
        assert [s['episodeId'] for s in streaming_jit.list_streams(temp_db, storage)] == [
            paths[2][0], paths[1][0]]


def test_a_failed_stream_spends_one_retry_in_sql(temp_db, storage):
    slug, eid = 'retryone', 'aabbccddeeff'
    temp_db.create_podcast(slug, f'local://{slug}', feed_type='local')
    temp_db.upsert_episode(slug, eid, original_url=f'local://{eid}', title='Episode',
                           status='processing', retry_count=1)
    _, manifest_path = streaming_jit.stream_paths(storage, slug, eid)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    streaming_jit._write_manifest(manifest_path, {'error': 'boom'})
    out_path, _ = streaming_jit.stream_paths(storage, slug, eid)
    with mock.patch.object(streaming_jit, '_queue_normal_run'):
        streaming_jit._conclude_stream(temp_db, slug, eid, manifest_path, out_path, 'error')
    state = temp_db.get_episode_stream_state(slug, eid)
    assert state['retry_count'] == 2
    assert state['status'] == 'pending'


def test_release_unrunnable_stamps_only_acts_with_no_stream_slots(temp_db):
    temp_db.set_setting('stream_jit_enabled', 'true')
    slug, eid = 'stampone', 'aabbccddeeff'
    temp_db.create_podcast(slug, f'local://{slug}', feed_type='local')
    temp_db.upsert_episode(slug, eid, original_url=f'local://{eid}', title='Episode',
                           status='pending')
    temp_db.queue_episodes_for_processing(slug, [{
        'episode_id': eid, 'original_url': f'local://{eid}', 'title': 'Episode',
        'published_at': None, 'description': None, 'priority': 0}])
    temp_db.upsert_episode(slug, eid, reprocess_mode='streaming')
    temp_db.set_setting('stream_slots', '1')
    assert streaming_jit.release_unrunnable_stamps(temp_db) == 0
    assert temp_db.get_episode_stream_state(slug, eid)['reprocess_mode'] == 'streaming'
    temp_db.set_setting('stream_slots', '0')
    assert streaming_jit.release_unrunnable_stamps(temp_db) == 1
    assert temp_db.get_episode_stream_state(slug, eid)['reprocess_mode'] is None
    temp_db.set_setting('stream_slots', '1')
