"""A fingerprint match ends where its pattern's audio ended, not at the pattern's last point.

fpcalc withholds about 21.8 points at the end of every clip, so a stored pattern's points stop about 2.7 s
short of the duration stored with them. A match that reaches the pattern's last point is extended by that
withheld tail, never past the next accepted match or the episode end.
"""
import random

import pytest

import audio_fingerprinter as af
from audio_fingerprinter import FINGERPRINT_LOOKAHEAD_POINTS, explain_match, match_fingerprints

IPS = 8.0
KW = dict(strictness=0.65, min_coverage=0.9, gap_tolerance_s=3.5)
# fpcalc's withheld points, in seconds at IPS
WITHHELD_S = 21.8 / IPS


def _rand_ints(rng, n):
    return [rng.getrandbits(32) - (1 << 31) for _ in range(n)]


def _episode(seed, seconds=120):
    rng = random.Random(seed)
    ep = _rand_ints(rng, int(seconds * IPS))
    return rng, ep, len(ep) / IPS


def _run(ep, dur, patterns, **over):
    return match_fingerprints(ep, dur, patterns, **{**KW, **over})


def test_a_match_reaching_the_last_point_ends_at_origin_plus_duration():
    _rng, ep, dur = _episode(1)
    pat = ep[400:560]
    duration = len(pat) / IPS + WITHHELD_S
    [m] = _run(ep, dur, [(1, pat, duration, None, None)])
    assert m.origin_s == pytest.approx(50.0)
    assert m.start == pytest.approx(50.0)
    assert m.end == pytest.approx(m.origin_s + duration)
    # Coverage still counts the pattern's points only
    assert m.coverage == pytest.approx(1.0)


def test_the_tail_is_capped_at_the_points_fpcalc_can_withhold():
    _rng, ep, dur = _episode(2)
    pat = ep[400:560]
    [m] = _run(ep, dur, [(1, pat, len(pat) / IPS + 30.0, None, None)])
    assert m.end == pytest.approx(70.0 + FINGERPRINT_LOOKAHEAD_POINTS / IPS)


def test_a_pattern_whose_duration_is_its_points_span_is_unchanged():
    _rng, ep, dur = _episode(3)
    pat = ep[400:560]
    [m] = _run(ep, dur, [(1, pat, len(pat) / IPS, None, None)])
    assert m.start == pytest.approx(50.0) and m.end == pytest.approx(70.0)


def test_a_duration_shorter_than_the_points_adds_nothing():
    _rng, ep, dur = _episode(4)
    pat = ep[400:560]
    [m] = _run(ep, dur, [(1, pat, 5.0, None, None)])
    assert m.end == pytest.approx(70.0)


def test_a_run_whose_tail_was_trimmed_gets_no_extension():
    rng, ep, dur = _episode(5)
    pat = _rand_ints(rng, 160)
    # The copy's last 3 s differ, so the run stops before the pattern's last point
    ep[400:536] = pat[:136]
    [m] = _run(ep, dur, [(1, pat, len(pat) / IPS + WITHHELD_S, None, None)], min_coverage=0.8)
    assert m.start == pytest.approx(50.0)
    assert m.end == pytest.approx(536 / IPS)


def test_the_tail_stops_at_the_next_accepted_match():
    rng, ep, dur = _episode(6)
    first, second = _rand_ints(rng, 160), _rand_ints(rng, 160)
    ep[400:560] = first
    # The next match starts 1 s after the first one's last point, inside its withheld tail
    ep[568:728] = second
    a, b = _run(ep, dur, [(1, first, len(first) / IPS + WITHHELD_S, None, None),
                          (2, second, len(second) / IPS + WITHHELD_S, None, None)])
    assert (a.pattern_id, b.pattern_id) == (1, 2)
    assert b.start == pytest.approx(71.0)
    assert a.end == pytest.approx(b.start)
    assert b.end == pytest.approx(91.0 + WITHHELD_S)


def test_a_clipped_remainder_reaching_the_last_point_gets_the_tail():
    _rng, ep, dur = _episode(9)
    # The stronger match takes 37.5-60 s; the weaker one keeps 60-70 s, which reaches its last point
    stronger, weaker = ep[300:480], ep[400:560]
    a, b = _run(ep, dur, [(1, stronger, len(stronger) / IPS + WITHHELD_S, None, None),
                          (2, weaker, len(weaker) / IPS + WITHHELD_S, None, None)])
    assert (a.pattern_id, b.pattern_id) == (1, 2)
    assert b.clipped_remainder
    assert b.start == pytest.approx(60.0)
    assert b.end == pytest.approx(70.0 + WITHHELD_S)
    # The stronger match's tail runs into the remainder, so it stops there
    assert a.end == pytest.approx(b.start)


def test_without_the_audio_duration_the_tail_stops_at_the_fingerprint_end():
    _rng, ep, dur = _episode(7)
    pat = ep[-160:]
    [m] = _run(ep, dur, [(1, pat, len(pat) / IPS + WITHHELD_S, None, None)])
    assert m.end == pytest.approx(dur)


def test_a_match_at_the_file_end_gets_its_tail_up_to_the_audio_end():
    # The episode's own fingerprint stops about 2.7 s before its audio does
    _rng, ep, dur = _episode(7)
    pat = ep[-160:]
    patterns = [(1, pat, len(pat) / IPS + WITHHELD_S, None, None)]
    [m], _ = af._scan_fingerprints(ep, dur, patterns, audio_duration=dur + WITHHELD_S, **KW)
    assert m.end == pytest.approx(dur + WITHHELD_S)
    [m], _ = af._scan_fingerprints(ep, dur, patterns, audio_duration=dur + 1.0, **KW)
    assert m.end == pytest.approx(dur + 1.0)


def test_find_matches_passes_the_probed_audio_duration(monkeypatch):
    seen = {}

    def scan(*_args, **kwargs):
        seen.update(kwargs)
        return [], 0
    fp = af.AudioFingerprinter.__new__(af.AudioFingerprinter)
    fp.db = None
    fp._fpcalc_path = '/usr/bin/fpcalc'
    monkeypatch.setattr(af, '_scan_fingerprints', scan)
    monkeypatch.setattr(fp, '_get_audio_duration', lambda _path: 102.7)
    monkeypatch.setattr(fp, '_generate_full_fingerprint', lambda *_a, **_k: ([1, 2, 3], 100.0))
    monkeypatch.setattr(fp, '_decode_known_fingerprints', lambda known: [(1, [1], 5.0, None, None)])
    fp.find_matches('episode.mp3', [(1, 'x', 5.0, None, None)])
    assert seen['audio_duration'] == 102.7


def test_explain_match_reports_the_same_end_as_the_scan():
    _rng, ep, dur = _episode(8)
    pat = ep[400:560]
    pattern = (1, pat, len(pat) / IPS + WITHHELD_S, None, None)
    [m] = _run(ep, dur, [pattern])
    out = explain_match(ep, dur, pattern, **KW)
    assert out['matched']
    assert out['end'] == pytest.approx(m.end) == pytest.approx(50.0 + pattern[2])
