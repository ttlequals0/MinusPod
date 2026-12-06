"""Time arguments of the ffmpeg segment decode are finite, non-negative floats."""
from unittest.mock import patch

import pytest

from audio_fingerprinter import AudioFingerprinter


@pytest.fixture
def fp():
    f = AudioFingerprinter.__new__(AudioFingerprinter)
    f.db = None
    f._fpcalc_path = '/usr/bin/fpcalc'
    return f


def test_valid_bounds_reach_ffmpeg_as_numbers(fp):
    with patch('audio_fingerprinter.tracked_run') as run:
        fp._extract_wav_segment('/data/example-podcast/a1b2c3d4e5f6.mp3', '/tmp/o.wav', '12.5', 30)
    cmd = run.call_args.args[0]
    assert cmd[cmd.index('-ss') + 1] == '12.5'
    assert cmd[cmd.index('-t') + 1] == '30.0'


@pytest.mark.parametrize('start,duration', [
    ('-i /etc/passwd', 5.0),
    ('-option', 5.0),
    ('concat:a|b', 5.0),
    ('file:/etc/passwd', 5.0),
    (float('nan'), 5.0),
    (float('inf'), 5.0),
    (-1.0, 5.0),
    (True, 5.0),
    (0.0, float('inf')),
    (0.0, '-t'),
    (0.0, 0.0),
    (0.0, -3.0),
])
def test_crafted_bounds_never_reach_ffmpeg(fp, start, duration):
    with patch('audio_fingerprinter.tracked_run') as run:
        with pytest.raises(ValueError):
            fp._extract_wav_segment('/data/example-podcast/a1b2c3d4e5f6.mp3', '/tmp/o.wav', start, duration)
    run.assert_not_called()


def test_generate_fingerprint_returns_none_for_non_finite_start(fp):
    with patch('audio_fingerprinter.tracked_run') as run:
        assert fp.generate_fingerprint('/data/a.mp3', float('nan'), 10.0) is None
    run.assert_not_called()
