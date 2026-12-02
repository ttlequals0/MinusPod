"""Whole-file fingerprint positions convert to seconds at Chromaprint's own point rate."""
import json
import random
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np

from audio_fingerprinter import (
    FINGERPRINT_NOMINAL_FPS, AudioFingerprinter, enumerate_window_occurrences, match_fingerprints,
)

RATE = 11025 / 1365          # Chromaprint's default hop: 4096 - (4096 - 4096 // 3) samples
AUDIO_S = 3600.0
WITHHELD = 21                # Points fpcalc never emits: the chroma and classifier filter windows
KW = dict(strictness=0.65, gap_tolerance_s=3.5)


def _fpcalc_like(spot_at, spot_s=20.0, seed=3):
    """An hour of random points shaped like fpcalc output, with one spot planted at each time in ``spot_at``."""
    rng = random.Random(seed)
    ep = [rng.getrandbits(32) - (1 << 31) for _ in range(int(AUDIO_S * RATE) - WITHHELD)]
    spot = [rng.getrandbits(32) - (1 << 31) for _ in range(int(spot_s * RATE))]
    for at in spot_at:
        i = int(round(at * RATE))
        ep[i:i + len(spot)] = spot
    return ep, spot


def _fingerprinter(ep):
    db = MagicMock()
    db.get_setting_bool.return_value = True
    db.get_setting_float.side_effect = lambda key, default=None: default
    fp = AudioFingerprinter(db=db)
    fp._fpcalc_path = '/usr/bin/fpcalc'
    stdout = json.dumps({'duration': AUDIO_S, 'fingerprint': ep}).encode()
    run = patch('audio_fingerprinter.tracked_run',
                return_value=SimpleNamespace(returncode=0, stdout=stdout, stderr=b''))
    return fp, run


def test_nominal_rate_is_chromaprints_integer_hop():
    assert FINGERPRINT_NOMINAL_FPS == RATE


def test_full_fingerprint_spans_its_points_at_the_nominal_rate():
    ep, _ = _fpcalc_like([])
    fp, run = _fingerprinter(ep)
    with run:
        ints, span = fp._generate_full_fingerprint('/missing.mp3')
    assert span == len(ep) / RATE


def test_repeat_late_in_the_episode_lands_on_its_copy():
    ep, _ = _fpcalc_like([20.0, 3500.0])
    fp, run = _fingerprinter(ep)
    with run:
        (_, match), = fp.find_in_episode_repeats('/missing.mp3', [(20.0, 40.0)], [(20.0, 40.0)], AUDIO_S)
    assert abs(match.start - 3500.0) < 0.25 and abs(match.end - 3520.0) < 0.25


def test_stored_pattern_late_in_the_episode_lands_on_its_copy():
    ep, spot = _fpcalc_like([3300.0])
    fp, run = _fingerprinter(ep)
    with run:
        ints, span = fp._generate_full_fingerprint('/missing.mp3')
    (match,) = match_fingerprints(ints, span, [(1, spot, 20.0, None, None)], min_coverage=0.7, **KW)
    assert abs(match.start - 3300.0) < 0.25 and abs(match.end - 3320.0) < 0.25


def test_window_occurrence_late_in_the_episode_lands_on_its_copy():
    ep, spot = _fpcalc_like([3300.0])
    fp, run = _fingerprinter(ep)
    with run:
        ints, span = fp._generate_full_fingerprint('/missing.mp3')
    window = np.asarray(spot[:int(4 * RATE)], dtype=np.int64).astype(np.uint32)
    (start, _end), = enumerate_window_occurrences(window, ints, span, 0.9)
    assert abs(start - 3300.0) < 0.25


def _partial_run(fp, span, audio=3817.0, path='/ep.mp3'):
    with patch.object(fp, '_generate_full_fingerprint', return_value=([1, 2, 3], span)), \
            patch.object(fp, '_get_audio_duration', return_value=audio), \
            patch.object(fp, '_decode_known_fingerprints', return_value=[(1, [1], 5.0, 'Acme', None)]), \
            patch.object(fp, '_match_decoded', return_value=[]):
        fp.find_matches(path, [(1, 'x', 5.0, 'Acme', None)], episode_label='example-podcast:a1b2c3d4e5f6')


def test_partial_fingerprint_logs_one_warning_per_episode(caplog):
    fp, _ = _fingerprinter([1])
    with caplog.at_level('WARNING', logger='podcast.fingerprint'):
        _partial_run(fp, 2868.8)
        _partial_run(fp, 2868.8)
    warnings = [r.getMessage() for r in caplog.records if 'Partial full-file' in r.getMessage()]
    assert len(warnings) == 1
    assert '2868.8' in warnings[0] and '3817.0' in warnings[0] and 'not matched' in warnings[0]


def test_fingerprint_within_the_margin_does_not_warn(caplog):
    fp, _ = _fingerprinter([1])
    with caplog.at_level('WARNING', logger='podcast.fingerprint'):
        _partial_run(fp, 3817.0 - 21 / RATE)
        _partial_run(fp, 3817.0 - 60.0, path='/ep2.mp3')
    assert not [r for r in caplog.records if 'Partial full-file' in r.getMessage()]


def test_partial_fingerprint_warns_in_the_repeat_search(caplog):
    fp, _ = _fingerprinter([1])
    with caplog.at_level('WARNING', logger='podcast.fingerprint'), \
            patch.object(fp, '_generate_full_fingerprint', return_value=([1, 2, 3], 2868.8)):
        fp.find_in_episode_repeats('/ep.mp3', [(20.0, 40.0)], [], 3817.0)
    assert [r for r in caplog.records if 'Partial full-file' in r.getMessage()]
