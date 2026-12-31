"""Issue #690: fpcalc exits non-zero after recoverable decode glitches while
still emitting a complete fingerprint. All three call sites must parse stdout
before honoring the exit code."""
import json
import logging
import os
import random
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from audio_fingerprinter import FINGERPRINT_NOMINAL_FPS, AudioFingerprinter


def _result(returncode=0, stdout=b'', stderr=b''):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


_FULL_FP_STDOUT = b'{"duration": 3259.01, "fingerprint": [1, 2, 3, 4]}'
_COMPRESSED_FP_STDOUT = b'{"duration": 120.0, "fingerprint": "AQAA0Q"}'


@pytest.fixture
def fp():
    f = AudioFingerprinter.__new__(AudioFingerprinter)
    f.db = None
    f._fpcalc_path = '/usr/bin/fpcalc'
    return f


class TestGenerateFingerprint:
    def test_accepts_valid_stdout_on_nonzero_exit(self, fp):
        with patch('audio_fingerprinter.tracked_run',
                   return_value=_result(3, _COMPRESSED_FP_STDOUT, b'ERROR: decode glitch')):
            result = fp.generate_fingerprint('/tmp/x.mp3')
        assert result is not None
        assert result.fingerprint == 'AQAA0Q'
        assert result.duration == 120.0

    def test_none_on_garbage_stdout_with_zero_exit(self, fp):
        with patch('audio_fingerprinter.tracked_run',
                   return_value=_result(0, b'not json')):
            assert fp.generate_fingerprint('/tmp/x.mp3') is None

    def test_none_on_empty_stdout_with_nonzero_exit(self, fp):
        with patch('audio_fingerprinter.tracked_run',
                   return_value=_result(1, b'', b'fatal')):
            assert fp.generate_fingerprint('/tmp/x.mp3') is None


class TestGenerateFullFingerprint:
    def test_accepts_valid_stdout_on_nonzero_exit(self, fp):
        with patch('audio_fingerprinter.tracked_run',
                   return_value=_result(3, _FULL_FP_STDOUT, b'ERROR: decode glitch')):
            result = fp._generate_full_fingerprint('/tmp/x.mp3')
        assert result == ([1, 2, 3, 4], 4 / FINGERPRINT_NOMINAL_FPS)

    def test_none_on_empty_fingerprint_list(self, fp):
        stdout = b'{"duration": 10.0, "fingerprint": []}'
        with patch('audio_fingerprinter.tracked_run',
                   return_value=_result(0, stdout)):
            assert fp._generate_full_fingerprint('/tmp/x.mp3') is None

    def test_none_on_garbage_stdout_with_nonzero_exit(self, fp):
        with patch('audio_fingerprinter.tracked_run',
                   return_value=_result(1, b'garbage', b'fatal')):
            assert fp._generate_full_fingerprint('/tmp/x.mp3') is None


class TestGenerateRawSpanFingerprint:
    def test_accepts_valid_stdout_on_nonzero_exit(self, fp):
        with patch('audio_fingerprinter.tracked_run',
                   return_value=_result(3, _FULL_FP_STDOUT, b'ERROR: decode glitch')):
            result = fp.generate_raw_span_fingerprint('/tmp/x.mp3', 10.0, 20.0)
        assert result == ([1, 2, 3, 4], 4 / FINGERPRINT_NOMINAL_FPS)

    def test_none_on_empty_stdout(self, fp):
        with patch('audio_fingerprinter.tracked_run',
                   return_value=_result(1, b'', b'fatal')):
            assert fp.generate_raw_span_fingerprint('/tmp/x.mp3', 10.0, 20.0) is None


def _fp_stdout(n, duration='100.0'):
    fields = '"fingerprint": %s' % list(range(1, n + 1))
    if duration is not None:
        fields = '"duration": %s, %s' % (duration, fields)
    return ('{%s}' % fields).encode()


def _wav_calls(run):
    """Return (ffmpeg calls, fpcalc calls) recorded on a tracked_run mock."""
    cmds = [c.args[0] for c in run.call_args_list]
    return [c for c in cmds if c[0] == 'ffmpeg'], [c for c in cmds if c[0] != 'ffmpeg']


class TestFullFingerprintWavFallback:
    def test_zero_exit_runs_fpcalc_once_and_no_ffmpeg(self, fp):
        with patch('audio_fingerprinter.tracked_run', return_value=_result(0, _fp_stdout(4))) as run:
            assert fp._run_full_fingerprint('/tmp/x.mp3')[0] == [1, 2, 3, 4]
        ffmpeg, fpcalc = _wav_calls(run)
        assert not ffmpeg and len(fpcalc) == 1

    def test_longer_wav_result_replaces_partial(self, fp, caplog):
        runs = [_result(3, _fp_stdout(4), b'decode glitch'), _result(0), _result(0, _fp_stdout(9))]
        with patch('audio_fingerprinter.tracked_run', side_effect=runs) as run, \
                caplog.at_level('DEBUG', logger='podcast.fingerprint'):
            raw, dur = fp._run_full_fingerprint('/tmp/x.mp3')
        assert raw == list(range(1, 10))
        assert dur == 9 / FINGERPRINT_NOMINAL_FPS
        ffmpeg, fpcalc = _wav_calls(run)
        assert len(ffmpeg) == 1 and '-ac' in ffmpeg[0] and ffmpeg[0][ffmpeg[0].index('-ar') + 1] == '16000'
        assert fpcalc[1][-1].endswith('.wav')
        msgs = [(r.levelname, r.getMessage()) for r in caplog.records]
        assert any(lv == 'INFO' and '4 -> 9 points' in m for lv, m in msgs)
        assert not any(lv == 'WARNING' for lv, _ in msgs)

    def test_wav_not_longer_keeps_first_and_warns(self, fp, caplog):
        runs = [_result(3, _fp_stdout(4), b'decode glitch'), _result(0), _result(0, _fp_stdout(4))]
        with patch('audio_fingerprinter.tracked_run', side_effect=runs), \
                caplog.at_level('WARNING', logger='podcast.fingerprint'):
            assert fp._run_full_fingerprint('/tmp/x.mp3')[0] == [1, 2, 3, 4]
        assert any('exit 3' in r.getMessage() and r.levelname == 'WARNING' for r in caplog.records)

    def test_ffmpeg_failure_keeps_first(self, fp):
        runs = [_result(3, _fp_stdout(4)), subprocess.CalledProcessError(1, 'ffmpeg')]
        with patch('audio_fingerprinter.tracked_run', side_effect=runs):
            assert fp._run_full_fingerprint('/tmp/x.mp3')[0] == [1, 2, 3, 4]

    def test_second_fpcalc_timeout_keeps_first_and_removes_temp(self, fp):
        seen = []

        def fake(cmd, **kw):
            if cmd[0] == 'ffmpeg':
                seen.append(cmd[-1])
                return _result(0)
            if len(seen) == 1:
                raise subprocess.TimeoutExpired(cmd, 1)
            return _result(3, _fp_stdout(4))

        with patch('audio_fingerprinter.tracked_run', side_effect=fake):
            assert fp._run_full_fingerprint('/tmp/x.mp3')[0] == [1, 2, 3, 4]
        assert seen and not os.path.exists(seen[0])

    def test_timeout_budget_covers_whole_operation(self, fp):
        runs = [_result(3, _fp_stdout(4)), _result(0), _result(0, _fp_stdout(9))]
        with patch('audio_fingerprinter.tracked_run', side_effect=runs) as run:
            fp._run_full_fingerprint('/tmp/x.mp3', timeout=30)
        timeouts = [c.kwargs['timeout'] for c in run.call_args_list]
        assert timeouts[0] == 30 and all(t <= 30 for t in timeouts[1:])

    def test_exhausted_budget_skips_fallback(self, fp):
        with patch('audio_fingerprinter.tracked_run', return_value=_result(3, _fp_stdout(4))) as run, \
                patch('audio_fingerprinter.time.monotonic', side_effect=[0.0, 50.0]):
            assert fp._run_full_fingerprint('/tmp/x.mp3', timeout=30)[0] == [1, 2, 3, 4]
        assert run.call_count == 1

    def test_complete_exit3_skips_fallback_and_warns_once(self, fp, caplog):
        n = int(100 * FINGERPRINT_NOMINAL_FPS)
        with patch('audio_fingerprinter.tracked_run', return_value=_result(3, _fp_stdout(n), b'glitch')) as run, \
                caplog.at_level('DEBUG', logger='podcast.fingerprint'):
            assert len(fp._run_full_fingerprint('/tmp/x.mp3')[0]) == n
        ffmpeg, _ = _wav_calls(run)
        assert not ffmpeg
        assert [r.levelname for r in caplog.records if 'exit 3' in r.getMessage()] == ['WARNING']

    def test_exit3_fall_near_the_end_runs_fallback(self, fp):
        # 60 s missing from a 100-minute episode is 1 %, under the 2 % / 30 s rule that decides
        # whether a fingerprint is partial, but far more than a complete one ever loses (#1326).
        n = int(5940 * FINGERPRINT_NOMINAL_FPS)
        runs = [_result(3, _fp_stdout(n, '6000.0'), b'glitch'), _result(0), _result(0, _fp_stdout(n + 1000))]
        with patch('audio_fingerprinter.tracked_run', side_effect=runs) as run:
            raw, _ = fp._run_full_fingerprint('/tmp/x.mp3')
        assert len(raw) == n + 1000
        ffmpeg, _ = _wav_calls(run)
        assert len(ffmpeg) == 1

    def test_exit3_complete_long_file_skips_fallback(self, fp):
        # A complete fingerprint ends about 2.7 s early, which is inside the 6 s margin.
        n = int(5997 * FINGERPRINT_NOMINAL_FPS)
        with patch('audio_fingerprinter.tracked_run',
                   return_value=_result(3, _fp_stdout(n, '6000.0'), b'glitch')) as run:
            raw, _ = fp._run_full_fingerprint('/tmp/x.mp3')
        assert len(raw) == n
        ffmpeg, _ = _wav_calls(run)
        assert not ffmpeg

    def test_missing_duration_runs_fallback(self, fp):
        runs = [_result(3, _fp_stdout(4, None)), _result(0), _result(0, _fp_stdout(9))]
        with patch('audio_fingerprinter.tracked_run', side_effect=runs):
            assert fp._run_full_fingerprint('/tmp/x.mp3')[0] == list(range(1, 10))

    def test_unusable_first_output_returns_wav_result(self, fp):
        runs = [_result(3, b'', b'fatal'), _result(0), _result(0, _fp_stdout(9))]
        with patch('audio_fingerprinter.tracked_run', side_effect=runs):
            assert fp._run_full_fingerprint('/tmp/x.mp3')[0] == list(range(1, 10))

    def test_unusable_first_output_and_failed_wav_returns_none(self, fp, caplog):
        runs = [_result(3, b'', b'fatal'), subprocess.CalledProcessError(1, 'ffmpeg')]
        with patch('audio_fingerprinter.tracked_run', side_effect=runs), \
                caplog.at_level('WARNING', logger='podcast.fingerprint'):
            assert fp._run_full_fingerprint('/tmp/x.mp3') is None
        assert len([r for r in caplog.records if 'exit 3' in r.getMessage()]) == 1

    def test_quiet_recovery_logs_nothing_above_debug(self, fp, caplog):
        runs = [_result(3, _fp_stdout(4), b'glitch'), _result(0), _result(0, _fp_stdout(9))]
        with patch('audio_fingerprinter.tracked_run', side_effect=runs), \
                caplog.at_level('DEBUG', logger='podcast.fingerprint'):
            fp._run_full_fingerprint('/tmp/x.mp3', quiet=True)
        assert not [r for r in caplog.records if r.levelno > logging.DEBUG]

    def test_unrecovered_exit_line_logged_once_at_debug_capture(self, fp, caplog):
        runs = [_result(3, _fp_stdout(4), b'glitch'), _result(0), _result(0, _fp_stdout(4))]
        with patch('audio_fingerprinter.tracked_run', side_effect=runs), \
                caplog.at_level('DEBUG', logger='podcast.fingerprint'):
            fp._run_full_fingerprint('/tmp/x.mp3')
        assert len([r for r in caplog.records if 'Full-file fpcalc: exit 3' in r.getMessage()]) == 1

    def test_quiet_logs_nothing_above_debug(self, fp, caplog):
        runs = [_result(3, _fp_stdout(4), b'glitch'), subprocess.CalledProcessError(1, 'ffmpeg')]
        with patch('audio_fingerprinter.tracked_run', side_effect=runs), \
                caplog.at_level('DEBUG', logger='podcast.fingerprint'):
            fp._run_full_fingerprint('/tmp/x.mp3', quiet=True)
        assert not [r for r in caplog.records if r.levelname == 'WARNING']
        assert any('exit 3' in r.getMessage() and r.levelname == 'DEBUG' for r in caplog.records)


@pytest.mark.skipif(not (shutil.which('ffmpeg') and shutil.which('fpcalc')),
                    reason='ffmpeg and fpcalc are required')
def test_corrupt_mp3_recovers_tail_end_to_end(tmp_path):
    src = tmp_path / 'src.mp3'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'anoisesrc=d=60:c=pink:r=44100:seed=7',
                    '-b:a', '128k', str(src)], check=True)
    data = bytearray(src.read_bytes())
    mid = len(data) // 3
    data[mid:mid + 4000] = bytes(random.Random(1).getrandbits(8) for _ in range(4000))
    bad = tmp_path / 'bad.mp3'
    bad.write_bytes(bytes(data))
    direct = subprocess.run(['fpcalc', '-raw', '-json', '-length', '0', str(bad)], capture_output=True)
    if direct.returncode == 0:
        pytest.skip('this fpcalc build decodes past the corrupt frame')
    out = json.loads(direct.stdout)
    first = len(out['fingerprint'])
    f = AudioFingerprinter.__new__(AudioFingerprinter)
    f.db = None
    f._fpcalc_path = shutil.which('fpcalc')
    raw, _ = f._run_full_fingerprint(str(bad))
    assert len(raw) > first
