"""Streaming JIT: chunk cut planning, tunable clipping and the hold generator."""
import os
import subprocess
import threading
import time
import unittest.mock as mock

import pytest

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


def test_streaming_enabled_reads_setting():
    assert streaming_jit.streaming_enabled(_StubDb({'stream_jit_enabled': 'true'})) is True
    assert streaming_jit.streaming_enabled(_StubDb({'stream_jit_enabled': 'false'})) is False
    # Default is off: the setting row missing means disabled.
    assert streaming_jit.streaming_enabled(_StubDb({})) is False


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


def test_clip_segments_drops_lookahead_duplicates():
    # Chunk i transcribes [180, 420) (180s + 60s lookahead); the persisted
    # transcript keeps only segments inside the emit range [180, 360).
    segments = [
        {'start': 185.0, 'end': 200.0, 'text': 'in range'},
        {'start': 350.0, 'end': 359.0, 'text': 'in range tail'},
        {'start': 365.0, 'end': 380.0, 'text': 'lookahead duplicate'},
    ]
    clipped = streaming_jit._clip_segments(segments, 180.0, 360.0)
    assert [s['text'] for s in clipped] == ['in range', 'in range tail']


def _hold_with_paths(temp_dir):
    """Hold generator with stream_paths pointed at temp files in temp_dir."""
    out = os.path.join(temp_dir, 'out.bin')
    manifest = os.path.join(temp_dir, 'm.json')
    return out, manifest


def test_stream_hold_generator_tails_growing_file(temp_dir):
    out, manifest = _hold_with_paths(temp_dir)
    with open(out, 'wb') as f:
        f.write(b'chunk-one-')
    streaming_jit._update_manifest(manifest, state='streaming', done=False)

    picked = []
    stop = threading.Event()

    def consume():
        for piece in streaming_jit.stream_hold_generator(None, None, temp_dir, 'eid'):
            picked.append(piece)
            if len(picked) == 2:
                streaming_jit._update_manifest(manifest, done=True)
                stop.set()

    def fake_paths(storage, slug, episode_id):
        return out, manifest

    with mock.patch.object(streaming_jit, 'stream_paths', side_effect=fake_paths):
        t = threading.Thread(target=consume)
        t.start()
        time.sleep(0.3)
        with open(out, 'ab') as f:
            f.write(b'chunk-two-')
        t.join(timeout=10)

    assert not t.is_alive()
    assert b''.join(picked) == b'chunk-one-chunk-two-'


def test_stream_hold_generator_ends_on_error_manifest(temp_dir):
    out, manifest = _hold_with_paths(temp_dir)
    streaming_jit._write_manifest(manifest, {'state': 'error', 'error': 'boom', 'done': False})
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        got = list(streaming_jit.stream_hold_generator(None, None, temp_dir, 'eid'))
    assert got == []


def test_stream_hold_generator_ends_when_done_without_more_bytes(temp_dir):
    out, manifest = _hold_with_paths(temp_dir)
    with open(out, 'wb') as f:
        f.write(b'all-of-it')
    streaming_jit._write_manifest(manifest, {'state': 'done', 'done': True})
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        got = list(streaming_jit.stream_hold_generator(None, None, temp_dir, 'eid'))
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


def test_stream_hold_generator_stops_at_the_requested_end(temp_dir):
    out, manifest = _hold_with_paths(temp_dir)
    with open(out, 'wb') as f:
        f.write(b'abcdef')
    streaming_jit._write_manifest(manifest, {'state': 'done', 'done': True})
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        got = b''.join(streaming_jit.stream_hold_generator(
            None, None, temp_dir, 'eid', start=2, end=5))
    assert got == b'cdef'


def test_stream_hold_generator_can_serve_a_range_from_a_declared_file(temp_dir):
    out, manifest = _hold_with_paths(temp_dir)
    with open(out, 'wb') as f:
        f.write(b'0123456789' + bytes(90))
    streaming_jit._write_manifest(manifest, {'state': 'done', 'done': True,
                                             'declared_size': 100})
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        got = b''.join(streaming_jit.stream_hold_generator(
            None, None, temp_dir, 'eid', start=90, end=99, declared_size=100))
    assert got == bytes(10)


def test_canonical_etag_changes_only_with_version_or_size():
    one = streaming_jit.canonical_etag('feed', 'eid', 1, 1000)
    assert one == streaming_jit.canonical_etag('feed', 'eid', 1, 1000)
    assert one != streaming_jit.canonical_etag('feed', 'eid', 1, 1001)
    assert one != streaming_jit.canonical_etag('feed', 'eid', 2, 1000)


def test_pad_stream_file_refuses_to_exceed_the_declared_size(temp_dir):
    path = os.path.join(temp_dir, 'stream.mp3')
    with open(path, 'wb') as f:
        f.write(b'audio-bytes')
    with pytest.raises(ValueError, match='declared'):
        streaming_jit.pad_stream_file(path, 4)


def test_publish_copies_the_padded_file_and_keeps_the_manifest_identity(temp_db, storage):
    slug, eid = 'pubjit', 'abcdef123456'
    temp_db.create_podcast(slug, f'local://{slug}', feed_type='local')
    temp_db.upsert_episode(slug, eid, original_url=f'local://{eid}',
                           title='Episode', status='processing')
    out_path, manifest_path = streaming_jit.stream_paths(storage, slug, eid)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'audio')
    declared = len(b'audio') + 4096
    streaming_jit.pad_stream_file(out_path, declared)
    out_bytes = open(out_path, 'rb').read()
    streaming_jit._write_manifest(manifest_path, {
        'state': 'done', 'done': True, 'declared_size': declared,
        'publish_version': 1, 'started_at_ts': 1700000000.0,
    })

    streaming_jit._publish_stream_cut(
        storage, temp_db, slug, eid, out_path, 120.0, 10.0, 1)

    episode = temp_db.get_episode(slug, eid)
    published_path = storage.get_episode_path(slug, eid, version=1)
    manifest = streaming_jit._read_manifest(manifest_path)
    assert episode['status'] == 'processed'
    assert episode['processed_version'] == 1
    assert episode['processed_size_bytes'] == declared
    assert published_path.stat().st_size == declared
    assert published_path.read_bytes() == out_bytes
    assert manifest['published_version'] == 1
    # The streamed file duplicates the published cut: removed at publish.
    assert not out_path.exists()
    assert manifest_path.exists()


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


def test_hold_generator_generator_exit_leaves_the_stream_and_manifest_intact(temp_dir):
    out, manifest = _hold_with_paths(temp_dir)
    with open(out, 'wb') as f:
        f.write(b'chunk-one-')
    streaming_jit._write_manifest(manifest, {'state': 'streaming', 'done': False})
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        generator = streaming_jit.stream_hold_generator(None, None, temp_dir, 'eid')
        assert next(generator)
        generator.close()
        with open(out, 'rb') as f:
            assert f.read() == b'chunk-one-'
        assert streaming_jit._read_manifest(manifest)['state'] == 'streaming'
        with open(out, 'ab') as f:
            f.write(b'chunk-two-')
        streaming_jit._update_manifest(manifest, state='done', done=True)
        rest = b''.join(streaming_jit.stream_hold_generator(
            None, None, temp_dir, 'eid', start=10))
    assert rest == b'chunk-two-'


def test_mid_read_publish_copy_does_not_change_the_live_generator(temp_db, storage):
    slug, eid = 'midread', 'abcdef123456'
    temp_db.create_podcast(slug, f'local://{slug}', feed_type='local')
    temp_db.upsert_episode(slug, eid, original_url=f'local://{eid}',
                           title='Episode', status='processing')
    out_path, manifest_path = streaming_jit.stream_paths(storage, slug, eid)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canonical = b'A' * 2000 + b'B' * 2096
    out_path.write_bytes(canonical[:100])
    streaming_jit._write_manifest(manifest_path, {
        'state': 'streaming', 'done': False, 'declared_size': len(canonical),
        'publish_version': 1, 'started_at_ts': 1700000000.0,
    })
    generator = streaming_jit.stream_hold_generator(
        storage, temp_db, slug, eid, start=0, end=len(canonical) - 1,
        declared_size=len(canonical))
    first = next(generator)
    assert first == canonical[:100]

    out_path.write_bytes(canonical)
    streaming_jit._publish_stream_cut(
        storage, temp_db, slug, eid, out_path, 60.0, 0.0, 0)
    streaming_jit._update_manifest(manifest_path, state='done', done=True)
    # Publishing removes the (now duplicate) stream file; the open hold ends
    # cleanly and the player reconnects, resuming from its offset on the
    # published copy through the route fallback.
    rest = b''.join(generator)
    served = first + rest
    assert canonical.startswith(served) and len(served) < len(canonical)
    fallback = streaming_jit.published_stream_fallback(
        storage, slug, eid, streaming_jit._read_manifest(manifest_path))
    resumed_path, _ = fallback
    resumed = resumed_path.read_bytes()[len(served):]
    assert served + resumed == canonical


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
        'publish_version': 1,
        'started_at_ts': 1700000000.0,
    })
    with mock.patch.object(streaming_jit, 'stream_paths',
                           side_effect=lambda storage, slug, episode_id: (out, manifest)):
        identity = streaming_jit.canonical_identity(
            None, _StubDb({}), 'feed', 'abcdef123456', persist=True)
    cap = streaming_jit.declared_size_cap_bytes()
    assert identity['declared_size'] == cap
    assert streaming_jit._read_manifest(manifest)['declared_size'] == cap


def _sweep_fixture(temp_db, storage, slug, eid, *, processed_at, version=1,
                   declared=9, done=True, published_version=1,
                   processed_version=1):
    temp_db.create_podcast(slug, f'local://{slug}', feed_type='local')
    temp_db.upsert_episode(slug, eid, original_url=f'local://{eid}',
                           title='Episode', status='processing')
    temp_db.upsert_episode(slug, eid, status='processed',
                           processed_at=processed_at,
                           processed_file=f'{eid}-v{version}.mp3',
                           processed_version=processed_version)
    out_path, manifest_path = streaming_jit.stream_paths(storage, slug, eid)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(b'x' * 9)
    manifest = {'state': 'done' if done else 'streaming', 'done': done,
                'declared_size': declared}
    if published_version:
        manifest['published_version'] = published_version
    streaming_jit._write_manifest(manifest_path, manifest)
    (manifest_path.parent / f'{eid}-v{version}.mp3').write_bytes(b'x' * 9)
    part = manifest_path.parent / f'{eid}-stream-part.mp3'
    part.write_bytes(b'partial')
    return out_path, manifest_path, part


def test_sweep_removes_a_published_stream_file_after_the_grace(temp_db, storage):
    slug, eid = 'sweepon', 'aabbccddeeff'
    out_path, manifest_path, part = _sweep_fixture(
        temp_db, storage, slug, eid,
        processed_at='2026-01-01T00:00:00Z')
    os.utime(part, (1750000000.0, 1750000000.0))

    removed, freed = streaming_jit.sweep_published_stream_files(
        storage, temp_db, now=1800000000.0)

    assert (removed, freed) == (2, 16)
    assert not out_path.exists()
    assert not part.exists()
    assert manifest_path.exists()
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


def test_sweep_keeps_a_stream_file_whose_published_copy_is_absent(temp_db, storage):
    slug, eid = 'sweepthree', 'aabbccddeeff'
    out_path, manifest_path, _ = _sweep_fixture(
        temp_db, storage, slug, eid,
        processed_at='2026-01-01T00:00:00Z')
    (manifest_path.parent / f'{eid}-v1.mp3').unlink()

    streaming_jit.sweep_published_stream_files(
        storage, temp_db, now=1800000000.0)

    assert out_path.exists()


def test_sweep_keeps_an_unpublished_run(temp_db, storage):
    slug, eid = 'sweepfour', 'aabbccddeeff'
    out_path, manifest_path, part = _sweep_fixture(
        temp_db, storage, slug, eid,
        processed_at='2026-01-01T00:00:00Z', published_version=None)
    os.utime(part, (1750000000.0, 1750000000.0))

    removed, _ = streaming_jit.sweep_published_stream_files(
        storage, temp_db, now=1800000000.0)

    # The finished-but-unpublished stream file stays; only its stale
    # chunk part goes.
    assert removed == 1
    assert out_path.exists()


def test_published_stream_fallback_serves_the_published_copy(temp_db, storage):
    slug, eid = 'sweepfive', 'aabbccddeeff'
    out_path, manifest_path, _ = _sweep_fixture(
        temp_db, storage, slug, eid,
        processed_at='2026-01-01T00:00:00Z')
    manifest = streaming_jit._read_manifest(manifest_path)

    fallback = streaming_jit.published_stream_fallback(
        storage, slug, eid, manifest)

    assert fallback is not None
    published_path, declared = fallback
    assert published_path.name == f'{eid}-v1.mp3'
    assert declared == 9
    # Without a published version there is no fallback.
    streaming_jit._write_manifest(manifest_path, {'state': 'done', 'done': True})
    assert streaming_jit.published_stream_fallback(
        storage, slug, eid, streaming_jit._read_manifest(manifest_path)) is None
