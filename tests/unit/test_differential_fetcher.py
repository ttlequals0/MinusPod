"""Unit tests for differential_fetcher UA pool, DAI-likelihood heuristic,
and the dense per-block probing engine (Layer 3)."""
import os
import sys
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
import requests
import requests.exceptions

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import differential_fetcher as df
from config import BROWSER_USER_AGENT
from utils.safe_http import ResponseDeadlineError
from differential_fetcher import (
    REFETCH_USER_AGENTS,
    fetch_and_diff,
    is_likely_dai_feed,
    pick_refetch_user_agent,
)


def test_pool_has_five_distinct_client_strings():
    assert len(REFETCH_USER_AGENTS) == 5
    assert len(set(REFETCH_USER_AGENTS)) == 5
    joined = ' '.join(REFETCH_USER_AGENTS)
    for client in ('Podcasts/', 'Overcast', 'PocketCasts', 'AntennaPod', 'Castro'):
        assert client in joined


def test_pick_excludes_first_ua_and_returns_pool_member():
    for first in (None, '', REFETCH_USER_AGENTS[0], 'SomeOtherBot/1.0',
                  BROWSER_USER_AGENT):
        for _ in range(100):
            picked = pick_refetch_user_agent(first)
            assert picked in REFETCH_USER_AGENTS
            assert picked != first


def test_pick_rotates_across_calls_with_same_first_ua():
    picks = {pick_refetch_user_agent(BROWSER_USER_AGENT) for _ in range(100)}
    assert len(picks) >= 2


def test_dai_domain_in_direct_host():
    assert is_likely_dai_feed(['https://traffic.megaphone.fm/GLT1234.mp3']) is True


def test_dai_domain_in_prefix_chain_path():
    url = ('https://pdst.fm/e/chrt.fm/track/12345/'
           'traffic.megaphone.fm/EP99.mp3')
    assert is_likely_dai_feed([url]) is True


def test_plain_cdn_is_not_dai():
    assert is_likely_dai_feed(['https://cdn.example.com/ep1.mp3']) is False


def test_empty_and_none_inputs():
    assert is_likely_dai_feed([]) is False
    assert is_likely_dai_feed(None) is False
    assert is_likely_dai_feed([None, '']) is False


class _FakeResponse:
    def __init__(self, chunks):
        self._chunks = chunks
        self.closed = False

    def raise_for_status(self):
        pass

    def iter_content(self, chunk_size=8192):
        yield from self._chunks

    def close(self):
        self.closed = True


def _run_file(tmp_path, size=1000):
    path = tmp_path / 'run.mp3'
    path.write_bytes(b'\x00' * size)
    return str(path)


def test_fetch_and_diff_uses_rotated_ua(tmp_path):
    run_file = _run_file(tmp_path)
    aligned = {'status': 'ok', 'regions': [
        {'start_s': 1.0, 'end_s': 5.0, 'kind': 'differential', 'corr': 0.0}]}
    with patch('differential_fetcher.safe_get',
               return_value=_FakeResponse([b'x' * 100])) as mock_get, \
         patch('differential_fetcher.get_audio_duration', return_value=42.0), \
         patch('differential_fetcher.align_and_diff',
               return_value=aligned) as mock_align:
        result = fetch_and_diff('https://traffic.megaphone.fm/e.mp3',
                                run_file, str(tmp_path))

    ua = mock_get.call_args.kwargs['headers']['User-Agent']
    assert ua in REFETCH_USER_AGENTS
    assert ua != BROWSER_USER_AGENT
    assert result['status'] == 'ok'
    assert result['regions'] == aligned['regions']
    assert result['error'] is None
    assert result['refetch_meta']['ua'] == ua
    assert result['refetch_meta']['size'] == 100
    assert result['refetch_meta']['duration'] == 42.0
    run_arg, _, work_arg = mock_align.call_args.args
    assert run_arg == run_file
    assert work_arg == str(tmp_path)


def test_fetch_and_diff_enforces_1_5x_size_cap(tmp_path):
    run_file = _run_file(tmp_path, size=1000)
    # 1600 bytes streamed exceeds the 1500-byte cap (1.5x the 1000-byte run file).
    with patch('differential_fetcher.safe_get',
               return_value=_FakeResponse([b'x' * 800, b'x' * 800])):
        result = fetch_and_diff('https://traffic.megaphone.fm/e.mp3',
                                run_file, str(tmp_path))
    assert result['status'] == 'error'
    assert result['regions'] == []
    assert result['error'] is not None
    assert not os.path.exists(os.path.join(str(tmp_path), 'refetch_audio'))


def test_fetch_and_diff_network_error_is_nonfatal(tmp_path):
    run_file = _run_file(tmp_path)
    with patch('differential_fetcher.safe_get',
               side_effect=requests.exceptions.ConnectionError('boom')):
        result = fetch_and_diff('https://traffic.megaphone.fm/e.mp3',
                                run_file, str(tmp_path))
    assert result['status'] == 'error'
    assert 'boom' in result['error']


def test_fetch_and_diff_cleans_up_refetch_file(tmp_path):
    run_file = _run_file(tmp_path)
    with patch('differential_fetcher.safe_get',
               return_value=_FakeResponse([b'x' * 100])), \
         patch('differential_fetcher.get_audio_duration', return_value=1.0), \
         patch('differential_fetcher.align_and_diff',
               return_value={'status': 'no_differential', 'regions': []}):
        fetch_and_diff('https://traffic.megaphone.fm/e.mp3',
                       run_file, str(tmp_path))
    assert not os.path.exists(os.path.join(str(tmp_path), 'refetch_audio'))


def test_fetch_and_diff_runtime_error_is_nonfatal(tmp_path):
    # numpy FFT/linalg internals raise RuntimeError; the never-raises boundary
    # must degrade to 'error' and still clean up the temp refetch file.
    run_file = _run_file(tmp_path)
    with patch('differential_fetcher.safe_get',
               return_value=_FakeResponse([b'x' * 100])), \
         patch('differential_fetcher.get_audio_duration', return_value=1.0), \
         patch('differential_fetcher.align_and_diff',
               side_effect=RuntimeError('SVD did not converge')):
        result = fetch_and_diff('https://traffic.megaphone.fm/e.mp3',
                                run_file, str(tmp_path))
    assert result['status'] == 'error'
    assert 'SVD did not converge' in result['error']
    assert not os.path.exists(os.path.join(str(tmp_path), 'refetch_audio'))


def test_decode_pcm_uses_tracked_run(tmp_path):
    """Finding 7: _decode_pcm must use tracked_run so worker SIGTERM propagates
    to the in-flight ffmpeg child via terminate_all(), preventing orphaned procs."""
    import differential_fetcher as df

    # Before the fix, tracked_run is not imported in the module.
    assert hasattr(df, 'tracked_run'), (
        "_decode_pcm must import tracked_run from utils.subprocess_registry"
    )

    def _fake_tracked_run(cmd, **kw):
        # Write one s16le zero-sample so np.fromfile succeeds.
        pcm_path = cmd[-1]
        with open(pcm_path, 'wb') as fh:
            fh.write(b'\x00\x00')
        return MagicMock(returncode=0)

    with patch.object(df, 'tracked_run', side_effect=_fake_tracked_run) as mock_tr:
        data = df._decode_pcm(str(tmp_path / 'audio.mp3'), str(tmp_path), 'test')

    mock_tr.assert_called_once()
    cmd = mock_tr.call_args.args[0]
    assert cmd[0] == 'ffmpeg'
    assert 'pcm_s16le' in cmd
    assert isinstance(data, np.ndarray)


# --- Dense per-block probing (2.76.0) ---------------------------------------
# Array-level tests against _align_and_diff_pcm: deterministic numpy PCM
# fixtures (seeded noisy sine bursts separated by digital silence), no ffmpeg.

RATE = 8000  # must equal df.PCM_RATE; asserted in test_rate_matches_module


def test_rate_matches_module():
    assert df.PCM_RATE == RATE


def _burst(seconds, seed, freq=None):
    """Deterministic non-periodic burst: sine carrier + seeded noise (breaks periodicity so NCC peaks
    only at the true alignment). freq=None is pure noise, for the DAI replacement fill."""
    n = int(seconds * RATE)
    rng = np.random.default_rng(seed)
    sig = 0.4 * rng.standard_normal(n)
    if freq is not None:
        t = np.arange(n) / RATE
        sig = sig * 0.5 + 0.4 * np.sin(2 * np.pi * freq * t)
    return sig.astype(np.float32)


def _assemble(parts):
    """Concatenate bursts and ('sil', seconds) gaps; return (pcm, marks), where marks mirrors
    _silence_marks (file edges + silence midpoints)."""
    pcm = []
    marks = [0.0]
    t = 0.0
    for part in parts:
        if isinstance(part, tuple) and part[0] == 'sil':
            dur = part[1]
            pcm.append(np.zeros(int(dur * RATE), dtype=np.float32))
            marks.append(t + dur / 2.0)
            t += dur
        else:
            pcm.append(part)
            t += len(part) / RATE
    marks.append(t)
    return np.concatenate(pcm), marks


def _blocks(seeds_freqs):
    return {name: _burst(sec, seed, freq)
            for name, sec, seed, freq in seeds_freqs}


def test_every_block_probed_and_replaced_block_measured_differential():
    # Four 8s blocks; refetch replaces C with pure noise of the same length. Every region must carry
    # a numeric measured corr (no hard-coded 0.0): the replaced block scores < 0.5 and is
    # 'differential', the untouched blocks score identical.
    seg = _blocks([('a', 8, 1, 220.0), ('b', 8, 2, 330.0),
                   ('c', 8, 3, 440.0), ('d', 8, 4, 550.0),
                   ('c_repl', 8, 99, None)])
    run_pcm, run_marks = _assemble(
        [seg['a'], ('sil', 0.4), seg['b'], ('sil', 0.4),
         seg['c'], ('sil', 0.4), seg['d']])
    ref_pcm, ref_marks = _assemble(
        [seg['a'], ('sil', 0.4), seg['b'], ('sil', 0.4),
         seg['c_repl'], ('sil', 0.4), seg['d']])

    result = df._align_and_diff_pcm(run_pcm, ref_pcm, run_marks, ref_marks)

    assert result['status'] == 'ok'
    regions = result['regions']
    assert regions
    # Every emitted region is measured: numeric corr, no 'unknown'.
    for r in regions:
        assert r['kind'] in ('identical', 'differential')
        assert isinstance(r['corr'], float)
    diffs = [r for r in regions if r['kind'] == 'differential']
    assert len(diffs) == 1
    # Replaced block spans silence midpoints 16.6s-25.0s.
    assert abs(diffs[0]['start_s'] - 16.6) <= 0.5
    assert abs(diffs[0]['end_s'] - 25.0) <= 0.5
    assert diffs[0]['corr'] < 0.5
    identical = [r for r in regions if r['kind'] == 'identical']
    assert identical
    assert all(r['corr'] >= df.XCORR_MIN_CORR for r in identical)


def test_shifted_identical_block_recovered_by_widened_reprobe(monkeypatch):
    # The refetch inserts 2.5s of un-marked filler between A and C, so C is probed with neighbor offset 0.
    # The true offset (+2.5s) is outside the base +-2s window but inside the doubled +-4s retry window,
    # so the drift re-probe must recover C as identical. Run-only block E keeps C off the file end.
    seg = _blocks([('a', 8, 11, 220.0), ('c', 8, 12, 440.0),
                   ('pad', 2.5, 77, None), ('e', 8, 13, None)])
    run_pcm, run_marks = _assemble([seg['a'], ('sil', 0.4), seg['c'], ('sil', 0.4), seg['e']])
    ref_pcm, ref_marks = _assemble(
        [seg['a'], ('sil', 0.4), np.concatenate([seg['pad'], seg['c']])])

    searches = []
    real = df._block_correlation

    def spy(*args, **kwargs):
        searches.append(kwargs.get('search_s', df.XCORR_SEARCH_S))
        return real(*args, **kwargs)

    monkeypatch.setattr(df, '_block_correlation', spy)
    result = df._align_and_diff_pcm(run_pcm, ref_pcm, run_marks, ref_marks)

    # The widened retry actually ran.
    assert df.XCORR_SEARCH_S * 2 in searches
    c_region = next(r for r in result['regions'] if r['start_s'] <= 12.0 <= r['end_s'])
    assert c_region['kind'] == 'identical'
    assert c_region['corr'] >= df.XCORR_MIN_CORR


def test_unprobeable_sliver_yields_unknown():
    # A sub-second block between two silences (0.4s burst, 0.8s midpoint-to-midpoint) is too short to
    # probe: it is emitted as kind 'unknown' with corr None and must not merge with neighbors.
    seg = _blocks([('a', 8, 21, 220.0), ('s', 0.4, 22, None),
                   ('b', 8, 23, 330.0)])
    run_pcm, run_marks = _assemble(
        [seg['a'], ('sil', 0.4), seg['s'], ('sil', 0.4), seg['b']])

    result = df._align_and_diff_pcm(run_pcm, run_pcm, run_marks, run_marks)

    kinds = [r['kind'] for r in result['regions']]
    assert kinds == ['identical', 'unknown', 'identical']
    unknown = result['regions'][1]
    assert unknown['corr'] is None
    assert abs(unknown['start_s'] - 8.2) <= 0.1
    assert abs(unknown['end_s'] - 9.0) <= 0.1
    assert result['status'] == 'no_differential'


def test_reencode_guard_fractions_computed_over_measured_regions(monkeypatch):
    # Blocks: 1.5s identical / 20s unknown (probe unusable) / 10s differential. Over measured duration
    # (11.5s) diff is 0.87 (> 0.70) and identical 0.13 (< 0.15), so the result is discarded; over the
    # whole run (31.5s) diff would be 0.32 and the guard would wrongly keep it. Pins the denominator.
    marks = [0.0, 1.5, 21.5, 31.5]
    pcm = np.zeros(int(31.5 * RATE), dtype=np.float32)

    def scripted(run_pcm, ref_pcm, run_t, offset, **kwargs):
        if run_t < 1.5:
            return 0.9
        if run_t < 21.5:
            return None
        return 0.2

    monkeypatch.setattr(df, '_block_correlation', scripted)
    result = df._align_and_diff_pcm(pcm, pcm, marks, marks)

    assert result['status'] == 'unreliable_reencode'
    assert result['regions'] == []


def test_adjacent_differential_blocks_emitted_per_block(monkeypatch):
    # Differential blocks are not merged at diff time: each keeps its own measured corr so one
    # borderline member of a multi-block break cannot veto the per-block gate (they merge after
    # gating in dai_differential_ads).
    marks = [0.0, 8.0, 14.0, 20.0, 28.0]

    def scripted(run_pcm, ref_pcm, run_t, offset, **kwargs):
        if run_t < 8.0:
            return 0.9
        if run_t < 14.0:
            return 0.2
        if run_t < 20.0:
            return 0.4
        return 0.95

    pcm = np.zeros(int(28.0 * RATE), dtype=np.float32)
    monkeypatch.setattr(df, '_block_correlation', scripted)
    result = df._align_and_diff_pcm(pcm, pcm, marks, marks)

    assert result['status'] == 'ok'
    diffs = [r for r in result['regions'] if r['kind'] == 'differential']
    assert [(r['start_s'], r['end_s'], r['corr']) for r in diffs] == [
        (8.0, 14.0, 0.2), (14.0, 20.0, 0.4)]


def test_matched_block_low_corr_is_not_retried(monkeypatch):
    # Chain-matched blocks carry exact offsets; the widened drift re-probe only runs for unmatched
    # blocks with an inherited (possibly stale) offset, so a matched low-scoring block is simply
    # differential with no second probe.
    marks = [0.0, 8.0, 16.0]
    searches = []

    def scripted(run_pcm, ref_pcm, run_t, offset, **kwargs):
        searches.append(kwargs.get('search_s', df.XCORR_SEARCH_S))
        return 0.9 if run_t < 8.0 else 0.2

    pcm = np.zeros(int(16.0 * RATE), dtype=np.float32)
    monkeypatch.setattr(df, '_block_correlation', scripted)
    result = df._align_and_diff_pcm(pcm, pcm, marks, marks)

    assert df.XCORR_SEARCH_S * 2 not in searches
    diffs = [r for r in result['regions'] if r['kind'] == 'differential']
    assert len(diffs) == 1
    assert diffs[0]['corr'] == 0.2


# --- Their-copy insertions: unmatched blocks probed at both neighbours ------

def _insertion_segments():
    return _blocks([('a', 6, 31, 220.0), ('b', 9, 32, 330.0),
                    ('c', 12, 33, 440.0), ('d', 7, 34, 550.0),
                    ('e', 10, 35, 660.0), ('ad', 20, 36, None),
                    ('ours', 11, 37, None), ('fill', 14, 38, None)])


def _their_insertion_pair():
    """Refetch glues a 20s ad onto the head of C, so C is chain-unmatched."""
    seg = _insertion_segments()
    sil = ('sil', 0.4)
    run_pcm, run_marks = _assemble(
        [seg['a'], sil, seg['b'], sil, seg['c'], sil, seg['d'], sil, seg['e']])
    ref_pcm, ref_marks = _assemble(
        [seg['a'], sil, seg['b'], sil, np.concatenate([seg['ad'], seg['c']]),
         sil, seg['d'], sil, seg['e']])
    return run_pcm, run_marks, ref_pcm, ref_marks


def test_their_insertion_yields_no_differential_regions():
    run_pcm, run_marks, ref_pcm, ref_marks = _their_insertion_pair()

    result = df._align_and_diff_pcm(run_pcm, ref_pcm, run_marks, ref_marks)

    assert result['status'] == 'no_differential'
    assert all(r['kind'] == 'identical' for r in result['regions'])


def test_their_insertion_with_straddling_anchors_stays_identical():
    # Interpolating between anchors either side of the insertion gives a ramp
    # (about +7.5s at C) where the true offset steps to +20s.
    run_pcm, run_marks, ref_pcm, ref_marks = _their_insertion_pair()

    result = df._align_and_diff_pcm(run_pcm, ref_pcm, run_marks, ref_marks,
                                    anchor_pairs=[(1.0, 1.0), (40.0, 60.0)])

    assert result['status'] == 'no_differential'
    assert all(r['kind'] == 'identical' for r in result['regions'])


def test_our_unmatched_ad_stays_differential_beside_their_insertion():
    # Our 11s ad sits where the refetch has a 14s fill; the refetch also glues
    # a 20s ad onto C. Only our ad block is differential.
    seg = _insertion_segments()
    sil = ('sil', 0.4)
    run_pcm, run_marks = _assemble(
        [seg['a'], sil, seg['b'], sil, seg['ours'], sil, seg['c'], sil,
         seg['d'], sil, seg['e']])
    ref_pcm, ref_marks = _assemble(
        [seg['a'], sil, seg['b'], sil, seg['fill'], sil,
         np.concatenate([seg['ad'], seg['c']]), sil, seg['d'], sil, seg['e']])

    result = df._align_and_diff_pcm(run_pcm, ref_pcm, run_marks, ref_marks)

    assert result['status'] == 'ok'
    diffs = [r for r in result['regions'] if r['kind'] == 'differential']
    assert len(diffs) == 1
    # Our ad spans silence midpoints 15.6s-27.0s.
    assert abs(diffs[0]['start_s'] - 15.6) <= 0.1
    assert abs(diffs[0]['end_s'] - 27.0) <= 0.1
    assert diffs[0]['corr'] < df.XCORR_MIN_CORR


# --- Run-only pre/post-rolls: probe windows stay inside the refetch -------

def _roll_segments():
    return _blocks([('a', 9, 41, 220.0), ('b', 10, 42, 330.0), ('c', 11, 43, 440.0),
                    ('roll', 12, 44, None)])


def test_head_probe_far_before_the_refetch_start_does_not_wrap():
    # Pre-roll only in the run file; the refetch plays the same creative mid-file.
    seg = _roll_segments()
    sil = ('sil', 0.4)
    run_pcm, _ = _assemble([seg['roll'], sil, seg['a'], sil, seg['b'], sil, seg['c']])
    ref_pcm, _ = _assemble([seg['a'], sil, seg['roll'], sil, seg['b'], sil, seg['c']])

    kind, _corr = df._probe_block(run_pcm, ref_pcm, 0.0, 12.2, [-30.0])

    assert kind != 'identical'


def _roll_diff(run_parts, ref_parts):
    run_pcm, run_marks = _assemble(run_parts)
    ref_pcm, ref_marks = _assemble(ref_parts)
    return df._align_and_diff_pcm(run_pcm, ref_pcm, run_marks, ref_marks)


def test_run_only_preroll_is_differential():
    seg = _roll_segments()
    sil = ('sil', 0.4)
    result = _roll_diff([seg['roll'], sil, seg['a'], sil, seg['b'], sil, seg['c']],
                        [seg['a'], sil, seg['b'], sil, seg['c']])

    diffs = [r for r in result['regions'] if r['kind'] == 'differential']
    assert [(r['start_s'], round(r['end_s'], 1)) for r in diffs] == [(0.0, 12.2)]


def test_run_only_postroll_is_differential():
    seg = _roll_segments()
    sil = ('sil', 0.4)
    result = _roll_diff([seg['a'], sil, seg['b'], sil, seg['c'], sil, seg['roll']],
                        [seg['a'], sil, seg['b'], sil, seg['c']])

    diffs = [r for r in result['regions'] if r['kind'] == 'differential']
    assert [(round(r['start_s'], 1), round(r['end_s'], 1)) for r in diffs] == [(31.0, 43.2)]


def test_drift_retry_reprobes_the_best_candidate(monkeypatch):
    # The next-neighbour offset wins the first round but is stale; its doubled window finds the match.
    calls = []

    def correlation(run_pcm, ref_pcm, run_t, offset, *, ref_s, search_s=df.XCORR_SEARCH_S,
                    prepared=None):
        calls.append((offset, search_s))
        if search_s > df.XCORR_SEARCH_S:
            return 0.9 if offset == 12.0 else 0.3
        return {-4.0: 0.2, 12.0: 0.5}[offset]

    monkeypatch.setattr(df, '_block_correlation', correlation)
    monkeypatch.setattr(df, '_prepare_template', lambda *a, **k: None)
    kind, corr = df._probe_block(np.zeros(1), np.zeros(1), 0.0, 20.0, [-4.0, 12.0],
                                 allow_retry=True)

    assert calls[-1] == (12.0, df.XCORR_SEARCH_S * 2)
    assert (kind, corr) == ('identical', 0.9)


def _interior_cut_pair():
    # Run block B is B1+B2 with no silence between; the refetch keeps only B1, so B's head matches at offset 0
    # while its tail (and the next block) sit 40s earlier.
    seg = _blocks([('a', 7, 51, 220.0), ('b1', 10, 52, 330.0), ('b2', 40, 53, None),
                   ('c', 9, 54, 440.0)])
    sil = ('sil', 0.4)
    run = _assemble([seg['a'], sil, np.concatenate([seg['b1'], seg['b2']]), sil, seg['c']])
    ref = _assemble([seg['a'], sil, seg['b1'], sil, seg['c']])
    return run, ref


def test_interior_cut_in_unmatched_block_is_not_identical():
    (run_pcm, run_marks), (ref_pcm, ref_marks) = _interior_cut_pair()

    result = df._align_and_diff_pcm(run_pcm, ref_pcm, run_marks, ref_marks)

    assert [r['kind'] for r in result['regions']] == ['identical', 'unknown', 'identical']
    assert df.identical_coverage(result, run_marks[1], run_marks[2]) == 0.0
    assert next(r for r in result['regions'] if r['start_s'] <= 20.0 <= r['end_s'])['corr'] is None


def _region(start, end, kind='identical', corr=1.0):
    return {'start_s': start, 'end_s': end, 'kind': kind, 'corr': corr}


def test_mischained_content_block_is_identical():
    # Run block C (6s) pairs with the unrelated 6s fill F in the refetch break because the refetch
    # splits its real C into 3s + 3s; the real C sits at the same offset as D.
    run = np.concatenate([_burst(10, 1), _burst(6, 2), _burst(10, 3)])
    ref = np.concatenate([_burst(10, 1), _burst(4, 4), _burst(6, 5), _burst(7, 6), _burst(6, 2), _burst(10, 3)])
    run_marks = [0.0, 10.0, 16.0, 26.0]
    ref_marks = [0.0, 10.0, 14.0, 20.0, 27.0, 30.0, 33.0, 43.0]
    assert (1, 2) in df._chain_marks(run_marks, ref_marks)

    result = df._align_and_diff_pcm(run, ref, run_marks, ref_marks)

    assert result['status'] == 'no_differential'
    assert all(r['kind'] == 'identical' and r['corr'] >= df.XCORR_MIN_CORR
               for r in result['regions'])


def test_genuinely_different_chained_block_stays_differential():
    run = np.concatenate([_burst(10, 1), _burst(6, 2), _burst(10, 3)])
    ref = np.concatenate([_burst(10, 1), _burst(4, 4), _burst(6, 9), _burst(10, 3)])
    run_marks = [0.0, 10.0, 16.0, 26.0]
    ref_marks = [0.0, 10.0, 14.0, 20.0, 30.0]
    assert (1, 2) in df._chain_marks(run_marks, ref_marks)
    _, own_corr = df._probe_block(run, ref, 10.0, 16.0, [4.0])

    result = df._align_and_diff_pcm(run, ref, run_marks, ref_marks)

    diffs = [r for r in result['regions'] if r['kind'] == 'differential']
    assert [(r['start_s'], r['end_s']) for r in diffs] == [(10.0, 16.0)]
    assert diffs[0]['corr'] == round(own_corr, 3)
    assert own_corr < df.XCORR_MIN_CORR


def test_chained_block_with_different_tail_is_not_identical():
    # Chained block B keeps its first 8s but its last 6s differ in the refetch (same duration).
    run = np.concatenate([_burst(10, 1), _burst(8, 2), _burst(6, 3), _burst(10, 4)])
    ref = np.concatenate([_burst(10, 1), _burst(8, 2), _burst(6, 9), _burst(10, 4)])
    marks = [0.0, 10.0, 24.0, 34.0]
    assert (1, 1) in df._chain_marks(marks, marks)

    result = df._align_and_diff_pcm(run, ref, marks, marks)

    assert df.identical_coverage(result, 10.0, 24.0) == 0.0
    assert next(r for r in result['regions'] if r['start_s'] <= 15.0 <= r['end_s'])['kind'] == 'unknown'


def test_trailing_chained_block_stays_identical_when_refetch_ends_early():
    # The tail window still fits inside a refetch up to CHAIN_TOLERANCE_S shorter.
    run = np.concatenate([_burst(10, 1), _burst(8, 7), _burst(14, 2)])
    ref = np.concatenate([_burst(10, 1), _burst(8, 9), _burst(14, 2)])[:-int(0.49 * RATE)]

    result = df._align_and_diff_pcm(run, ref, [0.0, 10.0, 18.0, 32.0], [0.0, 10.0, 18.0, 31.51])

    assert df.identical_coverage(result, 18.0, 32.0) == 1.0


def test_unmatched_neighbour_does_not_inherit_disproven_offset():
    # Unmatched U sits before the mis-chained C; C's disproven offset must not be offered to U as next.
    run = np.concatenate([_burst(10, 1), _burst(8, 7), _burst(6, 2), _burst(10, 3)])
    ref = np.concatenate([_burst(10, 1), _burst(4, 4), _burst(6, 5), _burst(7, 6), _burst(8, 7), _burst(6, 2), _burst(10, 3)])
    run_marks = [0.0, 10.0, 18.0, 24.0, 34.0]
    ref_marks = [0.0, 10.0, 14.0, 20.0, 27.0, 31.0, 35.0, 38.0, 41.0, 51.0]
    pairs = df._chain_marks(run_marks, ref_marks)
    assert (2, 2) in pairs and 1 not in dict(pairs)

    result = df._align_and_diff_pcm(run, ref, run_marks, ref_marks)

    assert result['status'] == 'no_differential'
    assert [(r['kind'], r['start_s'], r['end_s']) for r in result['regions']] == [('identical', 0.0, 34.0)]


@pytest.mark.parametrize('regions, expected', [
    ([_region(0.0, 3600.0)], 1.0),
    ([_region(0.0, 640.0), _region(640.0, 642.0, 'unknown', None), _region(642.0, 3600.0)],
     70.0 / 72.0),
    ([_region(0.0, 640.0), _region(640.0, 650.0, 'differential', 0.9), _region(650.0, 3600.0)],
     0.0),
    ([_region(0.0, 3600.0, corr=0.0)], 0.0),
    ([_region(0.0, 3600.0, corr=None)], 0.0),
    ([{'start_s': 'x', 'end_s': 3600.0, 'kind': 'identical', 'corr': 1.0},
      _region(608.0, 644.0)], 0.5),
])
def test_identical_coverage(regions, expected):
    assert df.identical_coverage({'regions': regions}, 608.0, 680.0) == pytest.approx(expected)


def test_identical_coverage_unions_overlapping_regions():
    regions = [_region(0.0, 100.0), _region(50.0, 150.0)]
    assert df.identical_coverage({'regions': regions}, 0.0, 100.0) == pytest.approx(1.0)


def test_identical_coverage_zero_length_span_or_no_payload():
    assert df.identical_coverage({'regions': [_region(0.0, 3600.0)]}, 100.0, 100.0) == 0.0
    assert df.identical_coverage(None, 100.0, 200.0) == 0.0


def test_refetch_excludes_feed_override_and_accepted_fallback(tmp_path, monkeypatch):
    primary, fallback = REFETCH_USER_AGENTS[:2]
    choices = []
    monkeypatch.setattr(df.random, 'choice', lambda pool: choices.append(pool) or pool[0])
    monkeypatch.setattr(df, 'safe_get', lambda *a, **kw: _FakeResponse([b'x' * 100]))
    monkeypatch.setattr(df, 'get_audio_duration', lambda path: 42.0)
    monkeypatch.setattr(df, 'align_and_diff', lambda *a, **kw: {'status': 'ok', 'regions': []})
    result = fetch_and_diff('https://example.com/episode.mp3', _run_file(tmp_path), str(tmp_path),
                            primary_user_agent=primary, fallback_user_agent=fallback)
    assert choices == [list(REFETCH_USER_AGENTS[2:])]
    assert result['refetch_meta']['ua'] not in (primary, fallback)


def test_fetch_and_diff_time_budget_exceeded_is_nonfatal(tmp_path):
    run_file = _run_file(tmp_path)

    def slow_stream(response, fh, max_bytes, **kwargs):
        fh.write(b'x')
        raise ResponseDeadlineError('stream exceeded 300s budget')

    with patch('differential_fetcher.safe_get', return_value=_FakeResponse([b'x'])), \
         patch('differential_fetcher.stream_to_file_capped',
               side_effect=slow_stream) as mock_stream:
        result = fetch_and_diff('https://example.com/e.mp3', run_file, str(tmp_path))
    assert result['status'] == 'error'
    assert 'budget' in result['error']
    assert mock_stream.call_args.kwargs['max_seconds'] == df.REFETCH_MAX_SECONDS
    assert not os.path.exists(os.path.join(str(tmp_path), 'refetch_audio'))


def _marks_for(spans, duration_s=1000.0):
    with patch.object(df, 'SilenceDetector') as det:
        det.return_value.detect.return_value = spans
        return df._silence_marks('x.mp3', duration_s)


def _span(mid, dur):
    return {'start': mid - dur / 2, 'end': mid + dur / 2, 'duration': dur}


def _chatty_spans():
    # 450 long pauses packed into the first 450 s, one short pause alone at 700 s.
    spans = [_span(i + 0.5, 1.0 + i * 0.001) for i in range(450)]
    spans.append(_span(700.0, 0.25))
    return spans


def test_silence_marks_keeps_lone_short_pause_in_dropped_stretch():
    marks = _marks_for(_chatty_spans())
    assert 700.0 in marks


def test_silence_marks_every_populated_stretch_has_a_mark():
    spans = _chatty_spans()
    marks = _marks_for(spans)
    stretches = {int(m // df.SILENCE_STRETCH_S) for m in marks[1:-1]}
    expected = {int(((s['start'] + s['end']) / 2) // df.SILENCE_STRETCH_S) for s in spans}
    assert expected <= stretches


def test_silence_marks_small_file_keeps_every_pause():
    spans = [_span(10.0 * (i + 1), 0.3) for i in range(df.MAX_SILENCE_MARKS)]
    marks = _marks_for(spans, 5000.0)
    assert marks == [0.0] + [s['start'] + 0.15 for s in spans] + [5000.0]


def test_silence_marks_sorted_unique_with_edges():
    marks = _marks_for(_chatty_spans())
    assert marks[0] == 0.0 and marks[-1] == 1000.0
    assert marks == sorted(set(marks))
    assert len(marks) > df.MAX_SILENCE_MARKS + 2


def _leading_trailing_diff(run_parts, ref_parts):
    run_pcm, run_marks = _assemble(run_parts)
    ref_pcm, ref_marks = _assemble(ref_parts)
    return df._align_and_diff_pcm(run_pcm, ref_pcm, run_marks, ref_marks)


def _multi_mark_segments():
    return _blocks([('a', 6, 11, 220.0), ('b', 6, 12, 330.0), ('c', 6, 13, 440.0),
                    ('d', 6, 14, 550.0), ('e', 6, 15, 660.0), ('f', 6, 16, 770.0),
                    ('ref_ad', 5, 17, None)])


def test_multi_mark_leading_ad_longer_than_refetch_is_all_differential():
    seg = _multi_mark_segments()
    sil = ('sil', 0.4)
    result = _leading_trailing_diff(
        [seg['a'], sil, seg['b'], sil, seg['c'], sil, seg['d'], sil, seg['e'], sil, seg['f']],
        [seg['ref_ad'], sil, seg['d'], sil, seg['e'], sil, seg['f']])

    regions = result['regions']
    assert all(r['kind'] != 'unknown' for r in regions)
    diffs = [r for r in regions if r['kind'] == 'differential']
    assert diffs[0]['start_s'] == 0.0
    assert round(max(r['end_s'] for r in diffs), 1) == 19.0


def test_multi_mark_trailing_ad_longer_than_refetch_is_all_differential():
    seg = _multi_mark_segments()
    sil = ('sil', 0.4)
    result = _leading_trailing_diff(
        [seg['a'], sil, seg['b'], sil, seg['c'], sil, seg['d'], sil, seg['e'], sil, seg['f']],
        [seg['a'], sil, seg['b'], sil, seg['c'], sil, seg['ref_ad']])

    regions = result['regions']
    assert all(r['kind'] != 'unknown' for r in regions)
    diffs = [r for r in regions if r['kind'] == 'differential']
    assert round(diffs[0]['start_s'], 1) == 19.0
    assert round(diffs[-1]['end_s'], 1) == 38.0


def test_multi_mark_identical_leading_audio_stays_identical():
    seg = _multi_mark_segments()
    sil = ('sil', 0.4)
    parts = [seg['a'], sil, seg['b'], sil, seg['c'], sil, seg['d'], sil, seg['e']]
    result = _leading_trailing_diff(parts, parts)

    assert result['status'] == 'no_differential'
    assert [r['kind'] for r in result['regions']] == ['identical']
