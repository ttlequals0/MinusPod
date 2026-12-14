"""Publisher transcript in Skip ad detection mode: decision, fallbacks, reuse and the cut VTT."""
import random
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('publisher_assets_test_', reset_storage=True)

from config import resolve_use_publisher_assets  # noqa: E402
from main_app import db, storage  # noqa: E402
from main_app.pipeline import passthrough_assets  # noqa: E402
from main_app.pipeline.transcribe import _download_and_transcribe  # noqa: E402
from transcript_differential import UpstreamTranscript  # noqa: E402
from transcript_generator import TranscriptGenerator  # noqa: E402

SLUG, EP = 'publisher-assets-feed', 'a1b2c3d4e5f6'
URL = 'https://example.com/ep1.mp3'
CUES = [{'start': 0.0, 'end': 40.0, 'text': 'Welcome to the show'},
        {'start': 40.0, 'end': 100.0, 'text': 'The main topic today'}]


def _transcript(cues=CUES, timed=True):
    return UpstreamTranscript(cues=cues, timed=timed,
                              source_url='https://example.com/t.vtt', mime='text/vtt')


def _details():
    row = db.get_connection().execute(
        """SELECT ed.* FROM episode_details ed JOIN episodes e ON ed.episode_id = e.id
           WHERE e.episode_id = ?""", (EP,)).fetchone()
    return dict(row) if row else None


def _set_transcript_url(url):
    conn = db.get_connection()
    conn.execute("UPDATE episodes SET upstream_transcript_url = ?, "
                 "upstream_transcript_type = 'text/vtt' WHERE episode_id = ?", (url, EP))
    conn.commit()


@pytest.fixture(autouse=True)
def _episode():
    db.create_podcast(SLUG, f'https://example.com/{SLUG}.xml', SLUG)
    db.upsert_episode(SLUG, EP, original_url=URL, title='E', status='pending')
    _set_transcript_url('https://example.com/t.vtt')
    yield
    db.delete_podcast(SLUG)


def _run(fetch=None, duration=100.0, publisher=True, **kwargs):
    outcome = {}
    whisper = [{'start': 0.0, 'end': 100.0, 'text': 'whisper words'}]
    with patch.object(passthrough_assets, 'fetch_upstream_transcript',
                      return_value=fetch) as fetcher, \
         patch('main_app.processing.transcriber.transcribe_chunked',
               return_value=whisper) as whisper_mock, \
         patch('main_app.processing.transcriber.get_audio_duration', return_value=duration), \
         patch('main_app.pipeline.transcribe._retranscribe_tail_no_vad', return_value=[]), \
         patch('main_app.pipeline.transcribe._retranscribe_holes_no_vad', return_value=([], [])), \
         patch('main_app.pipeline.transcribe._download_episode_audio',
               return_value='/tmp/fake-audio.mp3'), \
         patch('main_app.processing.status_service'):
        _audio, segments = _download_and_transcribe(
            SLUG, EP, URL, outcome=outcome, publisher_transcript=publisher, **kwargs)
    return segments, outcome, fetcher, whisper_mock


class TestResolver:
    def test_default_is_off(self):
        assert resolve_use_publisher_assets(db, {}) is False

    def test_global_on_and_feed_override(self):
        db.set_setting('use_publisher_assets', 'true', is_default=False)
        try:
            assert resolve_use_publisher_assets(db, None) is True
            assert resolve_use_publisher_assets(db, {'use_publisher_assets': 'off'}) is False
            assert resolve_use_publisher_assets(db, {'use_publisher_assets': 'on'}) is True
        finally:
            db.set_setting('use_publisher_assets', 'false', is_default=True)

    def test_feed_override_beats_global_off(self):
        assert resolve_use_publisher_assets(db, {'use_publisher_assets': 'on'}) is True


class TestDecision:
    def test_timed_plausible_transcript_replaces_whisper(self):
        segments, outcome, _fetch, whisper = _run(fetch=_transcript())

        whisper.assert_not_called()
        assert [s['text'] for s in segments] == ['Welcome to the show', 'The main topic today']
        assert outcome['transcript_source'] == 'upstream'
        assert outcome['upstream_transcript'] == 'timed'
        row = _details()
        assert row['transcript_source'] == 'upstream'
        assert row['original_segments_json'] is not None
        assert 'Welcome to the show' in row['transcript_text']

    @pytest.mark.parametrize('with_url,fetch,reason', [
        (False, None, 'none'),
        (True, None, 'fetch_error'),
        (True, _transcript(timed=False, cues=[{'start': None, 'end': None, 'text': 'plain'}]),
         'untimed'),
    ])
    def test_fallback_reasons(self, with_url, fetch, reason):
        if not with_url:
            _set_transcript_url(None)
        segments, outcome, _fetch, whisper = _run(fetch=fetch)

        whisper.assert_called_once()
        assert segments[0]['text'] == 'whisper words'
        assert outcome['upstream_transcript'] == reason
        assert outcome.get('transcript_source') != 'upstream'
        assert _details()['transcript_source'] is None

    @pytest.mark.parametrize('duration', [90.0, 130.0])
    def test_length_mismatch_is_implausible(self, duration):
        segments, outcome, _fetch, whisper = _run(fetch=_transcript(), duration=duration)

        whisper.assert_called_once()
        assert outcome['upstream_transcript'] == 'implausible'
        assert segments[0]['text'] == 'whisper words'

    def test_option_off_never_fetches(self):
        _segments, outcome, fetcher, whisper = _run(fetch=_transcript(), publisher=False)

        fetcher.assert_not_called()
        whisper.assert_called_once()
        assert 'upstream_transcript' not in outcome


class TestPlausibility:
    def seg(self, end):
        return [{'start': 0.0, 'end': end, 'text': 'x'}]

    def check(self, end, duration):
        with patch.object(passthrough_assets.transcriber, 'get_audio_duration', return_value=duration), \
             patch.object(passthrough_assets, 'resolve_tail_retranscribe_tunables',
                          return_value={'min_seconds': 10.0}):
            return passthrough_assets.implausible_transcript(self.seg(end), '/x.mp3')

    def test_overshoot_beyond_tolerance_is_rejected(self):
        assert self.check(105.1, 100.0)
        assert not self.check(105.0, 100.0)

    def test_short_tail_beyond_the_repair_threshold_is_rejected(self):
        assert self.check(89.9, 100.0)
        assert not self.check(90.0, 100.0)

    def test_unknown_duration_is_rejected(self):
        assert self.check(50.0, None)


def _saved_upstream(source_url='https://example.com/t.vtt'):
    db.save_processing_assets(SLUG, EP, {
        'transcript_text': 'publisher words',
        'original_segments': [{'start': 0.0, 'end': 100.0, 'text': 'publisher words'}],
        'transcript_source': 'upstream', 'transcript_source_url': source_url})


class TestReprocess:
    def test_stored_publisher_transcript_is_reused_without_whisper_or_fetch(self):
        _saved_upstream()
        segments, outcome, fetcher, whisper = _run()

        whisper.assert_not_called()
        fetcher.assert_not_called()
        assert segments[0]['text'] == 'publisher words'
        assert outcome['transcript_source'] == 'upstream'
        assert outcome['segments_reused'] is True

    def test_standard_mode_still_retranscribes(self):
        _saved_upstream()
        segments, outcome, fetcher, whisper = _run(publisher=False)

        whisper.assert_called_once()
        fetcher.assert_not_called()
        assert segments[0]['text'] == 'whisper words'
        assert _details()['transcript_source'] is None

    def test_forced_rerun_refetches_the_publisher_transcript(self):
        _saved_upstream()
        segments, outcome, fetcher, whisper = _run(fetch=_transcript(), force_transcription=True)

        whisper.assert_not_called()
        fetcher.assert_called_once()
        assert segments[0]['text'] == 'Welcome to the show'
        assert _details()['transcript_source'] == 'upstream'

    def test_changed_transcript_url_refetches_instead_of_reusing(self):
        _saved_upstream()
        _set_transcript_url('https://example.com/new.vtt')
        segments, outcome, fetcher, whisper = _run(fetch=_transcript())

        whisper.assert_not_called()
        fetcher.assert_called_once()
        assert segments[0]['text'] == 'Welcome to the show'
        assert _details()['transcript_source_url'] == 'https://example.com/new.vtt'

    def test_stored_copy_without_a_recorded_url_refetches_once(self):
        _saved_upstream(source_url=None)
        segments, _outcome, fetcher, _whisper = _run(fetch=_transcript())

        fetcher.assert_called_once()
        assert segments[0]['text'] == 'Welcome to the show'
        assert _details()['transcript_source_url'] == 'https://example.com/t.vtt'
        _segments, _outcome, fetcher, _whisper = _run()
        fetcher.assert_not_called()

    def test_reuse_logs_a_publisher_transcript_not_whisper(self, caplog):
        _saved_upstream()
        with caplog.at_level('INFO', logger='podcast.audio'):
            _run()
        text = caplog.text
        assert 'Reusing 1 saved publisher transcript segments' in text
        assert 'saved whisper segments' not in text

    def test_stored_transcript_that_no_longer_fits_falls_back_to_whisper(self):
        _saved_upstream()
        segments, outcome, _fetch, whisper = _run(fetch=_transcript(), duration=500.0)

        whisper.assert_called_once()
        assert outcome['upstream_transcript'] == 'implausible'
        assert segments[0]['text'] == 'whisper words'
        assert _details()['transcript_source'] is None


class TestStoredUntimed:
    def _saved_untimed(self):
        db.save_processing_assets(SLUG, EP, {'transcript_text': 'plain publisher text',
                                             'transcript_source': 'upstream',
                                             'transcript_source_url': 'https://example.com/t.vtt'})
        storage.save_transcript(SLUG, EP, 'plain publisher text')

    def test_untimed_stored_transcript_is_not_refetched_and_clears_the_source(self):
        self._saved_untimed()
        segments, outcome, fetcher, whisper = _run(fetch=_transcript())

        fetcher.assert_not_called()
        whisper.assert_called_once()
        assert outcome['upstream_transcript'] == 'untimed'
        assert segments[0]['text'] == 'whisper words'
        assert _details()['transcript_source'] is None

    def test_publisher_run_sets_the_source_once_and_reuse_preserves_it(self):
        _run(fetch=_transcript())
        assert _details()['transcript_source'] == 'upstream'
        segments, _outcome, fetcher, whisper = _run()
        whisper.assert_not_called()
        fetcher.assert_not_called()
        assert _details()['transcript_source'] == 'upstream'

    def test_implausible_stored_transcript_falls_through_to_a_fresh_fetch(self):
        _saved_upstream()
        db.save_processing_assets(SLUG, EP, {'original_segments': [{'start': 0.0, 'end': 400.0, 'text': 'x'}]})
        segments, _outcome, fetcher, whisper = _run(fetch=_transcript())

        fetcher.assert_called_once()
        whisper.assert_not_called()
        assert segments[0]['text'] == 'Welcome to the show'


class TestImportedTextMatchesGenerator:
    def test_pass_through_text_equals_the_stored_original_text_for_clean_segments(self):
        from main_app.processing import transcriber
        segments = passthrough_assets._timed_segments(CUES)
        assert (TranscriptGenerator().generate_text(segments, [], 0)
                == transcriber.segments_to_text(segments))

    def test_blank_segments_are_the_only_difference(self):
        from main_app.processing import transcriber
        segments = passthrough_assets._timed_segments(CUES + [{'start': 100.0, 'end': 101.0, 'text': ' '}])
        assert (TranscriptGenerator().generate_text(segments, [], 0)
                != transcriber.segments_to_text(segments))


class TestCutVtt:
    CUT = [{'start': 100.0, 'end': 160.0}]

    def _segments(self):
        return [{'start': 0.0, 'end': 50.0, 'text': 'before'},
                {'start': 90.0, 'end': 130.0, 'text': 'straddles the cut'},
                {'start': 100.0, 'end': 160.0, 'text': 'inside the cut'},
                {'start': 160.0, 'end': 200.0, 'text': 'after'}]

    def test_segment_overlapping_a_cut_is_dropped_and_the_rest_shift(self):
        final = TranscriptGenerator().compute_final_segments(self._segments(), self.CUT, 0.0)

        assert [s['text'] for s in final] == ['before', 'after']
        assert (final[1]['start'], final[1]['end']) == (100.0, 140.0)

    def test_vtt_has_no_text_from_the_cut_audio(self):
        vtt = TranscriptGenerator().generate_vtt(self._segments(), self.CUT, 0.0)

        assert 'inside the cut' not in vtt
        assert 'straddles the cut' not in vtt
        assert '00:01:40.000 --> 00:02:20.000' in vtt

    def test_without_cuts_every_segment_is_kept(self):
        final = TranscriptGenerator().compute_final_segments(self._segments(), [], 0.0)
        assert len(final) == 4


class TestRunStatsApi:
    def test_publisher_asset_stats_are_exposed(self):
        from episode_runs import run_stats_to_api
        result = run_stats_to_api({'mode': 'auto', 'transcript_source': 'upstream',
                                   'upstream_transcript': 'timed', 'chapters_source': 'id3'})
        assert result['transcriptSource'] == 'upstream'
        assert result['upstreamTranscript'] == 'timed'
        assert result['chaptersSource'] == 'id3'

    def test_absent_stats_stay_absent(self):
        from episode_runs import run_stats_to_api
        result = run_stats_to_api({'mode': 'auto'})
        assert 'upstreamTranscript' not in result and 'chaptersSource' not in result


_RNG = random.Random(7)
WORDS = [''.join(_RNG.choice('abcdefghijklmnopqrstuvwxyz') for _ in range(10)) for _ in range(60)]


class TestWordlessSegmentsOnTheSkipPath:
    DESCRIPTION = "<p>(00:00) - Weekly Show</p><p>(31:26) - Throwback - Host rambles</p>"

    def _segments(self):
        return [{'start': i * 60.0, 'end': (i + 1) * 60.0, 'text': f'{WORDS[i]} speaker explains topic {WORDS[-i - 1]} at length'}
                for i in range(60)]

    def test_description_trim_validates_over_wordless_segments(self):
        from ad_validator import AdValidator
        from main_app.pipeline import detect
        from unittest.mock import MagicMock
        segments = self._segments()
        with patch.object(detect, 'db', MagicMock()), patch.object(detect, 'storage', MagicMock()), \
                patch.object(detect, '_build_validator',
                             side_effect=lambda *a, **k: AdValidator(3600.0, a[1], a[2])):
            to_remove, all_ads = detect._refine_and_validate(
                's', 'e', [], segments, '/x.mp3', self.DESCRIPTION, 3600.0, 0.8, 'Show',
                apply_heuristic_rolls=False, corrections=([], []),
                description_trim=('*Throwback*', 'to_end'))
        assert [(a['start'], a['end']) for a in to_remove] == [(1886.0, 3600.0)]
        assert all_ads == to_remove

    def test_loop_detection_and_transcript_text_accept_wordless_segments(self):
        from transcriber.segments import find_loop_runs
        segments = self._segments()
        assert find_loop_runs(segments) == []
        text = TranscriptGenerator().generate_text(segments, [{'start': 600.0, 'end': 1200.0}], 0.0)
        assert WORDS[5] in text and WORDS[12] in text
        assert f'{WORDS[10]} speaker' not in text
