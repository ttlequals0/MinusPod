"""Detect-only processing mode: standard detection, the original audio is served uncut."""
import time
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('detect_only_mode_test_')

import config_transfer  # noqa: E402
from ad_yield import low_ad_yield  # noqa: E402
from api import get_database, get_status_service  # noqa: E402
from api.feeds import _normalize_processing_mode  # noqa: E402
from audio_processor import AudioProcessor  # noqa: E402
from config import (  # noqa: E402
    DETECTION_MODE_BLACKLIST, DETECTION_MODE_DETECT_ONLY, PROCESSING_MODE_DETECT_ONLY,
    resolve_detection_mode, resolve_feed_processing_mode, resolve_skip_second_pass,
)
from main_app import processing  # noqa: E402
from main_app.pipeline import common, finalize, publish, recut  # noqa: E402
from processing_summary import format_processing_summary  # noqa: E402
from streaming_jit import _INELIGIBLE_MODES  # noqa: E402
from tests.unit.pipeline_run_support import _row, _run_pipeline  # noqa: E402

SLUG = 'detect-only-feed'
EPISODE = 'a1b2c3d4e5f6'
DURATION = 1200.0
SEGMENTS = [{'start': float(t), 'end': float(t + 5), 'text': 'Show talk'} for t in range(0, 1200, 5)]
AD = {'start': 110.0, 'end': 190.0, 'confidence': 0.95, 'sponsor': 'Acme', 'category': 'sponsor',
      'reason': 'Acme sponsor read', 'action_applied': 'remove', 'detection_stage': 'first_pass',
      'was_cut': False}


class TestResolution:
    def test_preset_encodes_and_resolves(self):
        updates, err = _normalize_processing_mode(PROCESSING_MODE_DETECT_ONLY)
        assert err is None
        assert updates == {'passthrough_enabled': 0, 'skip_ad_detection': 0,
                           'detection_mode': DETECTION_MODE_DETECT_ONLY}
        assert resolve_feed_processing_mode(updates) == PROCESSING_MODE_DETECT_ONLY

    def test_passthrough_and_skip_shadow_detect_only(self):
        base = {'detection_mode': DETECTION_MODE_DETECT_ONLY}
        assert resolve_feed_processing_mode({**base, 'passthrough_enabled': 1}) == 'passthrough'
        assert resolve_feed_processing_mode({**base, 'skip_ad_detection': 1}) == 'skip_detection'

    def test_detection_itself_is_standard_blacklist(self):
        db = MagicMock()
        db.get_podcast_detection_mode.return_value = DETECTION_MODE_DETECT_ONLY
        assert resolve_detection_mode(db, SLUG) == DETECTION_MODE_BLACKLIST

    def test_verification_pass_is_always_skipped(self):
        db = MagicMock()
        db.get_setting_bool.return_value = False
        row = {'detection_mode': DETECTION_MODE_DETECT_ONLY, 'skip_second_pass': 0}
        assert resolve_skip_second_pass(row, db=db) is True
        assert resolve_skip_second_pass({'skip_second_pass': 0}, db=db) is False

    def test_not_streamed(self):
        assert PROCESSING_MODE_DETECT_ONLY in _INELIGIBLE_MODES

    def test_summary_has_no_cut_line(self):
        assert format_processing_summary(3, 100, 100, PROCESSING_MODE_DETECT_ONLY) == (
            '<p>Mode: Detect only</p>')

    def test_no_low_ad_yield_flag(self):
        db = MagicMock()
        db.get_recent_ad_yields.return_value = [300.0, 300.0, 300.0]
        episode = {'podcast_id': 1, 'episode_id': EPISODE, 'original_duration': DURATION,
                   'new_duration': DURATION}
        assert low_ad_yield(db, episode, []) is not None
        assert low_ad_yield(db, {**episode, 'processed_mode': PROCESSING_MODE_DETECT_ONLY}, []) is None


def test_no_cuts_keep_the_transcript_on_the_original_timeline():
    # Detect-only hands the asset stage an empty cut list; the existing mappers are then the identity.
    from transcript_generator import TranscriptGenerator
    from utils.time import adjust_timestamp
    segments = SEGMENTS[:3]
    assert TranscriptGenerator().compute_final_segments(segments, [], 1.0) == segments
    assert adjust_timestamp(612.5, [], 1.0) == 612.5


class TestRenderCuts:
    def test_detect_only_copies_the_input_and_computes_the_cuts(self, tmp_path):
        source = tmp_path / 'original.mp3'
        source.write_bytes(b'original audio bytes')
        processor = AudioProcessor()
        ads = [{'start': 100.0, 'end': 160.0}, {'start': 400.0, 'end': 430.0}]
        with patch.object(processor, 'process_episode') as render:
            out_path, applied = common.render_cuts(processor, str(source), ads, DURATION, True)
        try:
            render.assert_not_called()
            assert out_path != str(source)
            with open(out_path, 'rb') as f:
                assert f.read() == b'original audio bytes'
            assert applied == processor.compute_applied_cuts(ads, DURATION)
            assert [(c['start'], c['end']) for c in applied] == [(100.0, 160.0), (400.0, 430.0)]
        finally:
            common.os.unlink(out_path)

    def test_other_modes_render(self):
        processor = MagicMock()
        processor.process_episode.return_value = ('/tmp/cut.mp3', [])
        assert common.render_cuts(processor, '/tmp/in.mp3', [], DURATION, False,
                                  cut_barriers=[]) == ('/tmp/cut.mp3', [])
        processor.process_episode.assert_called_once_with('/tmp/in.mp3', [], cut_barriers=[])
        processor.compute_applied_cuts.assert_not_called()


class TestPipeline:
    def _run(self):
        with patch.object(common, '_copy_retained_original_to_temp',
                          return_value='/tmp/copy.mp3') as copy:
            m = _run_pipeline(_row(mode=DETECTION_MODE_DETECT_ONLY))
        return m, copy

    def test_publishes_a_copy_of_the_original_without_cutting(self):
        m, copy = self._run()
        assert m['result'] is True
        ap = m['audio_processor']
        ap.process_episode.assert_not_called()
        ap.compute_applied_cuts.assert_called_once()
        ap.normalize_audio.assert_not_called()
        copy.assert_called_once_with('/tmp/mode.mp3')
        # Pass 2 is skipped: it scans and re-cuts rendered cut audio.
        assert m['verify'].call_args.kwargs['skip_verification'] is True
        # Transcript, VTT and chapters are built on the original timeline.
        assert m['assets'].call_args.args[3] == []
        run_stats = m['finalize'].call_args.kwargs['run_stats']
        assert run_stats['processed_mode'] == PROCESSING_MODE_DETECT_ONLY
        assert run_stats['seconds_removed'] == 0
        assert run_stats['normalization_skipped'] is True

    def test_standard_still_renders(self):
        m = _run_pipeline(_row())
        m['audio_processor'].process_episode.assert_called_once()
        m['audio_processor'].compute_applied_cuts.assert_not_called()


@pytest.fixture
def feed(app_client):
    db = get_database()
    db.create_podcast(SLUG, 'https://example.com/feed.xml', 'Detect Only Show')
    db.update_podcast(SLUG, detection_mode=DETECTION_MODE_DETECT_ONLY)
    db.upsert_episode(slug=SLUG, episode_id=EPISODE, original_url='https://example.com/ep.mp3',
                      title='Ep', original_duration=DURATION, status='processed')
    db.save_episode_details(SLUG, EPISODE, ad_markers=[dict(AD)])
    yield db
    get_status_service().clear_if_matches(SLUG, EPISODE)
    db.delete_podcast(SLUG)


def _run_recut(db, tmp_path, monkeypatch):
    monkeypatch.setattr(processing, 'db', db)
    db.set_setting('audio_normalize_enabled', 'true')
    original = tmp_path / 'original.mp3'
    original.write_bytes(b'x')
    work = str(tmp_path / 'w.mp3')
    with (patch.object(processing.storage, 'get_original_path', return_value=original),
          patch.object(db, 'get_original_segments', return_value=SEGMENTS),
          patch.object(common, '_copy_retained_original_to_temp', return_value=work),
          patch.object(recut, 'AudioProcessor') as ap_cls,
          patch.object(recut.shutil, 'move') as move,
          patch.object(recut.storage, 'save_combined_ads') as save_ads,
          patch.object(publish, '_generate_assets') as assets,
          patch.object(finalize, '_finalize_episode') as fin):
        proc = ap_cls.return_value
        proc.get_audio_duration.return_value = DURATION
        proc.compute_applied_cuts.side_effect = AudioProcessor().compute_applied_cuts
        ok = recut._recut_episode(SLUG, EPISODE, 'Ep', 'Show', '', time.time())
    return ok, proc, move, save_ads, assets, fin, work


def test_recut_refreshes_markers_and_republishes_the_original(feed, tmp_path, monkeypatch):
    ok, proc, move, save_ads, assets, fin, work = _run_recut(feed, tmp_path, monkeypatch)
    assert ok
    proc.process_episode.assert_not_called()
    proc.normalize_audio.assert_not_called()
    assert move.call_args.args[0] == work
    # The marker keeps its standard meaning: it is what would be cut.
    markers = save_ads.call_args.args[2]
    assert [(m['start'], m['end'], m['was_cut']) for m in markers] == [(110.0, 190.0, True)]
    assert assets.call_args.args[3] == []
    kwargs = fin.call_args.kwargs
    assert kwargs['original_duration'] == kwargs['new_duration'] == DURATION
    assert kwargs['run_stats']['processed_mode'] == PROCESSING_MODE_DETECT_ONLY


def test_recut_after_leaving_detect_only_cuts_and_restores_the_mode(feed, tmp_path, monkeypatch):
    feed.update_podcast(SLUG, detection_mode=None)
    feed.upsert_episode(SLUG, EPISODE, processed_mode=PROCESSING_MODE_DETECT_ONLY)
    monkeypatch.setattr(processing, 'db', feed)
    original = tmp_path / 'original.mp3'
    original.write_bytes(b'x')
    with (patch.object(processing.storage, 'get_original_path', return_value=original),
          patch.object(feed, 'get_original_segments', return_value=SEGMENTS),
          patch.object(common, '_copy_retained_original_to_temp', return_value=str(tmp_path / 'w.mp3')),
          patch.object(recut, 'AudioProcessor') as ap_cls,
          patch.object(recut.shutil, 'move'),
          patch.object(recut.storage, 'save_combined_ads'),
          patch.object(publish, '_generate_assets') as assets,
          patch.object(finalize, '_finalize_episode') as fin):
        proc = ap_cls.return_value
        proc.get_audio_duration.return_value = DURATION
        proc.process_episode.side_effect = lambda path, segs, **kw: (
            str(tmp_path / 'cut.mp3'), AudioProcessor().compute_applied_cuts(segs, DURATION))
        assert recut._recut_episode(SLUG, EPISODE, 'Ep', 'Show', '', time.time())
    proc.process_episode.assert_called_once()
    assert [(c['start'], c['end']) for c in assets.call_args.args[3]] == [(110.0, 190.0)]
    assert fin.call_args.kwargs['run_stats']['processed_mode'] == 'standard'


@pytest.mark.parametrize('mode', [DETECTION_MODE_DETECT_ONLY, 'cue_only'])
def test_config_import_keeps_processing_mode_presets(temp_db, monkeypatch, mode):
    temp_db.create_podcast('example-feed', 'https://example.com/feed.xml', 'Example')
    temp_db.update_podcast('example-feed', detection_mode=mode)
    document = config_transfer.export_config(temp_db, '2.107.1')
    exported = next(f for f in document['feeds'] if f['slug'] == 'example-feed')
    assert exported['settings']['detection_mode'] == mode

    temp_db.update_podcast('example-feed', detection_mode=None)
    preview = config_transfer.build_preview(temp_db, document, 'feeds')
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    config_transfer.apply_config(temp_db, document, 'feeds', None, preview['previewToken'])
    assert temp_db.get_podcast_by_slug('example-feed')['detection_mode'] == mode
