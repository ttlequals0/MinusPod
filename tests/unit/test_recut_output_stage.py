"""A recut applies the same output stage (leveling, encode settings) as the full pipeline."""
import inspect
import re
import shutil
import subprocess
import time
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('recut_output_stage_test_')

import audio_processor
from api import get_database, get_status_service
from audio_processor import AudioProcessor
from main_app import processing
from main_app.pipeline import common, finalize, publish, recut

SLUG = 'recut-output-feed'
EPISODE = 'd1e2f3a4b5c6'
DURATION = 1200.0
SEGMENTS = [{'start': float(t), 'end': float(t + 5), 'text': 'Show talk'} for t in range(0, 1200, 5)]
AD = {'start': 110.0, 'end': 190.0, 'confidence': 0.95, 'sponsor': 'Acme', 'category': 'sponsor',
      'reason': 'Acme sponsor read', 'action_applied': 'remove', 'detection_stage': 'first_pass',
      'was_cut': False}


@pytest.fixture
def feed(app_client):
    db = get_database()
    db.create_podcast(SLUG, 'https://example.com/feed.xml', 'Output Stage Show')
    db.upsert_episode(slug=SLUG, episode_id=EPISODE, original_url='https://example.com/ep.mp3',
                      title='Ep', original_duration=DURATION, status='processed')
    db.save_episode_details(SLUG, EPISODE, ad_markers=[dict(AD)])
    yield db
    get_status_service().clear_if_matches(SLUG, EPISODE)
    db.delete_podcast(SLUG)


def _set(db, global_value, feed_override):
    db.set_setting('audio_normalize_enabled', 'true' if global_value else 'false')
    db.set_setting('audio_normalize_intensity', 'aggressive')
    with db.get_connection() as conn:
        conn.execute('UPDATE podcasts SET audio_normalize_override = ? WHERE slug = ?',
                     (feed_override, SLUG))


def _run_recut(db, tmp_path, monkeypatch, normalize_result, owns_failure=True):
    monkeypatch.setattr(processing, 'db', db)
    original = tmp_path / 'original.mp3'
    original.write_bytes(b'x')
    mock_move = MagicMock()
    with (patch.object(processing.storage, 'get_original_path', return_value=original),
          patch.object(db, 'get_original_segments', return_value=SEGMENTS),
          patch.object(common, '_copy_retained_original_to_temp',
                       return_value=str(tmp_path / 'w.mp3')),
          patch.object(recut, 'AudioProcessor') as ap_cls,
          patch.object(recut.shutil, 'move', mock_move),
          patch.object(recut.storage, 'save_combined_ads') as save_ads,
          patch.object(publish, '_generate_assets'),
          patch.object(finalize, '_finalize_episode') as fin):
        proc = ap_cls.return_value
        proc.get_audio_duration.return_value = DURATION
        proc.process_episode.side_effect = lambda path, segs, **kw: (
            str(tmp_path / 'cut.mp3'), AudioProcessor().compute_applied_cuts(segs, DURATION))
        if isinstance(normalize_result, Exception):
            proc.normalize_audio.side_effect = normalize_result
        else:
            proc.normalize_audio.return_value = normalize_result
        ok = recut._recut_episode(SLUG, EPISODE, 'Ep', 'Show', '', time.time(),
                                  owns_failure=owns_failure)
    return ok, ap_cls, proc, mock_move, save_ads, fin


def test_recut_levels_final_cut_once_and_publishes_the_leveled_file(feed, tmp_path, monkeypatch):
    _set(feed, True, None)
    ok, ap_cls, proc, move, _, _ = _run_recut(feed, tmp_path, monkeypatch, str(tmp_path / 'norm.mp3'))
    assert ok
    proc.normalize_audio.assert_called_once_with(str(tmp_path / 'cut.mp3'), intensity='aggressive')
    assert move.call_args.args[0] == str(tmp_path / 'norm.mp3')
    assert ap_cls.call_args.kwargs['mp3_stream_copy_enabled'] is False


def test_recut_with_leveling_off_skips_the_pass(feed, tmp_path, monkeypatch):
    _set(feed, False, None)
    ok, _, proc, move, _, _ = _run_recut(feed, tmp_path, monkeypatch, str(tmp_path / 'norm.mp3'))
    assert ok
    proc.normalize_audio.assert_not_called()
    assert move.call_args.args[0] == str(tmp_path / 'cut.mp3')


@pytest.mark.parametrize('global_on,override,expect', [
    (True, 0, False), (False, 1, True), (True, 1, True), (False, 0, False)])
def test_recut_honors_the_per_feed_override(feed, tmp_path, monkeypatch, global_on, override, expect):
    _set(feed, global_on, override)
    ok, _, proc, _, _, _ = _run_recut(feed, tmp_path, monkeypatch, str(tmp_path / 'norm.mp3'))
    assert ok
    assert (proc.normalize_audio.call_count == 1) is expect


def test_failed_leveling_keeps_the_unleveled_cut_like_the_full_pipeline(feed, tmp_path, monkeypatch):
    _set(feed, True, None)
    ok, _, proc, move, _, fin = _run_recut(feed, tmp_path, monkeypatch, None)
    assert ok
    assert move.call_args.args[0] == str(tmp_path / 'cut.mp3')
    fin.assert_called_once()


def test_leveling_exception_on_the_non_owning_path_publishes_nothing(feed, tmp_path, monkeypatch):
    _set(feed, True, None)
    before = feed.get_episode(SLUG, EPISODE)
    ok, _, _, move, save_ads, fin = _run_recut(
        feed, tmp_path, monkeypatch, RuntimeError('ffmpeg exploded'), owns_failure=False)
    assert ok is False
    move.assert_not_called()
    save_ads.assert_not_called()
    fin.assert_not_called()
    after = feed.get_episode(SLUG, EPISODE)
    for key in ('processed_file', 'processed_version', 'ad_markers_json', 'new_duration'):
        assert after[key] == before[key]


def test_output_settings_resolve_identically_for_both_stages(feed):
    _set(feed, True, None)
    feed.set_setting('audio_bitrate', '192k')
    row = feed.get_podcast_by_slug(SLUG)
    kwargs, enabled = common.resolve_output_settings(SLUG, row)
    assert enabled is True
    assert kwargs['bitrate'] == '192k'
    assert kwargs['mp3_stream_copy_enabled'] is False
    for module in (processing, recut):
        source = inspect.getsource(module)
        assert 'common.resolve_output_settings(' in source
        assert 'common.apply_loudness_leveling(' in source
        assert 'normalize_audio(' not in source
        assert 'resolve_audio_normalize(' not in source


@pytest.fixture
def uneven_audio(tmp_path):
    if not shutil.which('ffmpeg'):
        pytest.skip('ffmpeg is unavailable')
    path = tmp_path / 'uneven.mp3'
    subprocess.run(
        ['ffmpeg', '-y', '-f', 'lavfi', '-i',
         "aevalsrc='sin(440*2*PI*t)*if(lt(t,6),0.8,0.03)':d=12:s=44100",
         '-acodec', 'libmp3lame', str(path)], check=True, capture_output=True)
    return path


def _mean_volume(path, start):
    out = subprocess.run(
        ['ffmpeg', '-ss', str(start), '-i', str(path), '-af', 'volumedetect', '-f', 'null', '-'],
        capture_output=True, text=True).stderr
    return float(re.search(r'mean_volume: (-?[\d.]+) dB', out).group(1))


def test_real_audio_leveling_lifts_the_quiet_half_and_args_match_direct_call(
        uneven_audio, tmp_path, monkeypatch, feed):
    _set(feed, True, None)
    monkeypatch.setattr(common, 'db', feed)
    recorded = []
    real = audio_processor.tracked_run
    monkeypatch.setattr(audio_processor, 'tracked_run',
                        lambda cmd, **kw: (recorded.append(cmd), real(cmd, **kw))[1])
    kwargs, enabled = common.resolve_output_settings(SLUG, feed.get_podcast_by_slug(SLUG))
    processor = AudioProcessor(**kwargs)
    before = _mean_volume(uneven_audio, 8)
    spare = tmp_path / 'spare.mp3'
    shutil.copyfile(uneven_audio, spare)
    leveled = common.apply_loudness_leveling(
        SLUG, EPISODE, processor, enabled, str(uneven_audio), run_stats={})
    processor.normalize_audio(str(spare), intensity='aggressive')
    assert _mean_volume(leveled, 8) > before + 3
    def strip(cmd):
        return [a for a in cmd if not a.endswith('.mp3')]

    assert strip(recorded[0]) == strip(recorded[1])
