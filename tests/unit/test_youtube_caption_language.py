"""Caption language choice on dubbed videos: a fake yt-dlp with a fixed set of caption tracks, no network."""
import json
import logging
import os
import re
import shutil
import subprocess
from unittest.mock import patch

import pytest

from youtube import captions, download

VID = 'a1b2c3d4e5f'
DUBBED = [f'{code}-orig' for code in (
    'ar', 'bn', 'de', 'en', 'es', 'fr', 'hi', 'id', 'it', 'ja', 'ko', 'nl', 'pl', 'pt', 'ru', 'th', 'tr', 'uk', 'vi',
    'zh', 'cs')]


class FakeYtDlp:
    """Answers audio, info-only and caption calls the way yt-dlp does for a video with the given tracks."""

    def __init__(self, tracks, info=None, failing=(), stderr_for_failed='HTTP Error 429: Too Many Requests',
                 load_fails=False, quiet=False):
        self.tracks = list(tracks)
        self.info = {'id': VID, 'title': 't', 'duration': 100, **(info or {})}
        self.failing = set(failing)
        self.stderr_for_failed = stderr_for_failed
        self.load_fails = load_fails
        self.quiet = quiet
        self.calls = []

    def _write_info(self, cwd):
        with open(os.path.join(cwd, f'{VID}.info.json'), 'w') as fh:
            json.dump(self.info, fh)

    def _requested(self, spec):
        wanted = []
        for pattern in spec.split(','):
            if pattern.startswith('-'):
                excluded = [t for t in wanted if re.fullmatch(pattern[1:], t, re.I)]
                wanted = [t for t in wanted if t not in excluded]
            else:
                wanted += [t for t in self.tracks if re.fullmatch(pattern, t, re.I) and t not in wanted]
        return wanted

    def __call__(self, args, timeout=None, cwd=None, **kw):
        self.calls.append(list(args))
        if '-x' in args:
            open(os.path.join(cwd, f'{VID}.mp3'), 'wb').write(b'ID3')
            self._write_info(cwd)
            return subprocess.CompletedProcess(args, 0, stdout='', stderr='')
        if '--write-info-json' in args:
            self._write_info(cwd)
        if '--load-info-json' in args:
            loaded = args[args.index('--load-info-json') + 1]
            if self.load_fails or not os.path.exists(loaded):
                return subprocess.CompletedProcess(args, 1, stdout='', stderr='ERROR: The info failed to load')
        if '--write-subs' not in args:
            return subprocess.CompletedProcess(args, 0, stdout='', stderr='')
        ignore = '--ignore-errors' in args
        stderr = ''
        for track in self._requested(args[args.index('--sub-langs') + 1]):
            if track in self.failing:
                msg = f"Unable to download video subtitles for '{track}': {self.stderr_for_failed}"
                if not ignore:
                    return subprocess.CompletedProcess(args, 1, stdout='', stderr=f'ERROR: {msg}')
                stderr += '' if self.quiet else f'WARNING: {msg}\n'
                continue
            json.dump({'events': []}, open(os.path.join(cwd, f'{VID}.{track}.json3'), 'w'))
        return subprocess.CompletedProcess(args, 0, stdout='', stderr=stderr)

    def extractions(self):
        """Calls that name the video page, which is what makes yt-dlp extract it."""
        return [c for c in self.calls if any(a.startswith('https://') for a in c)]

    def sub_langs(self):
        return [a[a.index('--sub-langs') + 1] for a in self.calls if '--sub-langs' in a]


def _download(fake, language=None, fallback=None):
    with patch.object(download.ytdlp, 'run', side_effect=fake), \
            patch.object(download, '_impersonate_target', return_value=None), \
            patch.object(download, 'cookies_path', return_value=None), \
            patch.object(download, 'resolve_bitrate', return_value='128k'):
        result = download.download(VID, want_captions=True, language=language, fallback_language=fallback)
    shutil.rmtree(os.path.dirname(result.audio_path), ignore_errors=True)
    return result


def _fetch(fake, language=None, fallback=None):
    with patch.object(download.ytdlp, 'run', side_effect=fake), \
            patch.object(download, '_impersonate_target', return_value=None), \
            patch.object(download, 'cookies_path', return_value=None):
        path = download.fetch_captions(VID, language=language, fallback_language=fallback)
    if path:
        shutil.rmtree(os.path.dirname(path), ignore_errors=True)
    return path


def _name(path):
    return os.path.basename(path) if path else None


def test_dubbed_video_picks_the_info_language_and_requests_only_that_language():
    fake = FakeYtDlp(DUBBED, info={'language': 'en'})
    result = _download(fake)
    assert _name(result.captions_path) == f'{VID}.en-orig.json3'
    assert fake.sub_langs() == ['en-orig,en,-live_chat']


def test_audio_download_never_carries_the_caption_request():
    fake = FakeYtDlp(DUBBED, info={'language': 'en'})
    _download(fake)
    audio = next(c for c in fake.calls if '-x' in c)
    assert '--write-subs' not in audio and '--sub-langs' not in audio


def test_original_audio_format_language_is_used_when_info_has_no_language():
    formats = [{'language': 'de', 'language_preference': -1, 'acodec': 'opus'},
               {'language': 'en', 'language_preference': 10, 'acodec': 'opus'},
               {'language': 'es', 'language_preference': -1, 'acodec': 'opus'}]
    fake = FakeYtDlp(DUBBED, info={'formats': formats})
    assert _name(_download(fake).captions_path) == f'{VID}.en-orig.json3'


def test_default_audio_format_is_not_taken_for_the_original():
    formats = [{'language': 'de', 'language_preference': 5, 'acodec': 'opus'}]
    assert _download(FakeYtDlp(DUBBED, info={'formats': formats})).captions_path is None


def test_unknown_language_with_many_tracks_falls_back_to_transcription():
    fake = FakeYtDlp(DUBBED)
    assert _download(fake).captions_path is None
    assert fake.sub_langs() == ['.*-orig,-live_chat']


def test_feed_override_wins_over_the_video_language():
    fake = FakeYtDlp(DUBBED, info={'language': 'en'})
    result = _download(fake, language='de')
    assert _name(result.captions_path) == f'{VID}.de-orig.json3'
    assert fake.sub_langs() == ['de-orig,de,-live_chat']


def test_instance_language_is_used_when_the_video_names_none():
    fake = FakeYtDlp(DUBBED)
    assert _name(_download(fake, fallback='es').captions_path) == f'{VID}.es-orig.json3'
    assert fake.sub_langs() == ['es-orig,es,-live_chat']


def test_video_language_wins_over_the_instance_language():
    fake = FakeYtDlp(DUBBED, info={'language': 'en'})
    assert _name(_download(fake, fallback='es').captions_path) == f'{VID}.en-orig.json3'


def test_regional_info_language_uses_the_base_code():
    fake = FakeYtDlp(DUBBED, info={'language': 'en-US'})
    assert _name(_download(fake).captions_path) == f'{VID}.en-orig.json3'


def test_failed_machine_translated_track_after_the_original_keeps_the_original():
    fake = FakeYtDlp(DUBBED + ['en'], info={'language': 'en'}, failing={'en'})
    result = _download(fake)
    assert _name(result.captions_path) == f'{VID}.en-orig.json3'
    assert '--ignore-errors' in next(c for c in fake.calls if '--write-subs' in c)


def test_failed_original_track_does_not_stop_the_plain_track_from_downloading():
    fake = FakeYtDlp(['en-orig', 'en'], info={'language': 'en'}, failing={'en-orig'})
    assert _name(_download(fake).captions_path) == f'{VID}.en.json3'


def test_creator_track_without_an_original_track_is_used():
    fake = FakeYtDlp(['en'], info={'language': 'en'})
    assert _name(_download(fake).captions_path) == f'{VID}.en.json3'


def test_single_language_video_with_one_track_behaves_as_before():
    fake = FakeYtDlp(['de-orig'])
    assert _name(_download(fake).captions_path) == f'{VID}.de-orig.json3'
    assert fake.sub_langs() == ['.*-orig,-live_chat']


def test_known_language_with_no_matching_track_falls_back_to_transcription():
    assert _download(FakeYtDlp(['de-orig'], info={'language': 'en'})).captions_path is None


def test_caption_call_failure_keeps_the_audio_and_reports_it():
    class Boom(FakeYtDlp):
        def __call__(self, args, timeout=None, cwd=None, **kw):
            if '--write-subs' in args:
                raise subprocess.TimeoutExpired('yt-dlp', 300)
            return super().__call__(args, timeout=timeout, cwd=cwd, **kw)
    result = _download(Boom(DUBBED, info={'language': 'en'}))
    assert result.captions_path is None and result.audio_path.endswith('.mp3')
    assert 'timed out' in result.captions_error


def test_retained_audio_fetch_reads_the_video_language_first():
    fake = FakeYtDlp(DUBBED, info={'language': 'en'})
    assert _name(_fetch(fake)) == f'{VID}.en-orig.json3'
    assert fake.sub_langs() == ['en-orig,en,-live_chat']
    assert '--write-subs' not in next(c for c in fake.calls if '--write-info-json' in c)


def test_retained_audio_fetch_with_an_override_makes_one_call():
    fake = FakeYtDlp(DUBBED, info={'language': 'en'})
    assert _name(_fetch(fake, language='de')) == f'{VID}.de-orig.json3'
    assert len(fake.calls) == 1


def test_retained_audio_fetch_with_nothing_known_returns_none():
    assert _fetch(FakeYtDlp(DUBBED)) is None


def test_fetch_survives_a_failing_translated_track():
    fake = FakeYtDlp(DUBBED + ['en'], failing={'en'})
    assert _name(_fetch(fake, language='en')) == f'{VID}.en-orig.json3'


def _touch(directory, *names):
    for name in names:
        (directory / name).write_text('{}')


def test_pick_file_prefers_the_original_track_for_the_language(tmp_path):
    _touch(tmp_path, f'{VID}.en.json3', f'{VID}.en-orig.json3', f'{VID}.de-orig.json3')
    assert _name(captions.pick_file(str(tmp_path), VID, 'en')) == f'{VID}.en-orig.json3'
    assert _name(captions.pick_file(str(tmp_path), VID, 'de-AT')) == f'{VID}.de-orig.json3'


def test_pick_file_never_takes_another_language(tmp_path):
    _touch(tmp_path, f'{VID}.de-orig.json3')
    assert captions.pick_file(str(tmp_path), VID, 'en') is None


def test_pick_file_without_a_language_refuses_to_guess_between_tracks(tmp_path, caplog):
    _touch(tmp_path, *(f'{VID}.{t}.json3' for t in DUBBED))
    with caplog.at_level(logging.WARNING):
        assert captions.pick_file(str(tmp_path), VID, 'auto') is None
    assert any('Cannot tell' in r.getMessage() for r in caplog.records)


def test_pick_file_without_a_language_takes_the_only_track_and_logs_it(tmp_path, caplog):
    _touch(tmp_path, f'{VID}.de-orig.json3')
    with caplog.at_level(logging.INFO):
        assert _name(captions.pick_file(str(tmp_path), VID, '')) == f'{VID}.de-orig.json3'
    assert any('de-orig' in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize('info, expected', [
    ({'language': 'en'}, 'en'), ({'language': 'PT-BR'}, 'pt'), ({'language': 'en+de'}, None),
    ({'language': 'und'}, None), ({'language': ''}, None), ({}, None),
    ({'formats': [{'language': 'ja', 'language_preference': 10}]}, 'ja'),
    ({'formats': [{'language': 'ja', 'language_preference': 5}]}, None),
])
def test_video_language(info, expected):
    assert download.video_language(info) == expected


def test_download_extracts_the_video_once_and_loads_its_info_for_captions():
    fake = FakeYtDlp(DUBBED, info={'language': 'en'})
    assert _name(_download(fake).captions_path) == f'{VID}.en-orig.json3'
    assert len(fake.calls) == 2 and len(fake.extractions()) == 1
    assert '--load-info-json' in fake.calls[1]


def test_retained_fetch_with_no_override_extracts_once():
    fake = FakeYtDlp(DUBBED, info={'language': 'en'})
    assert _name(_fetch(fake)) == f'{VID}.en-orig.json3'
    assert len(fake.calls) == 2 and len(fake.extractions()) == 1


def test_retained_fetch_with_an_override_has_no_info_and_extracts_once():
    fake = FakeYtDlp(DUBBED)
    assert _name(_fetch(fake, language='de')) == f'{VID}.de-orig.json3'
    assert len(fake.calls) == 1 and len(fake.extractions()) == 1


def test_failed_info_load_falls_back_to_one_page_extraction_for_captions():
    fake = FakeYtDlp(DUBBED, info={'language': 'en'}, load_fails=True)
    assert _name(_download(fake).captions_path) == f'{VID}.en-orig.json3'
    assert [bool(c in fake.extractions()) for c in fake.calls] == [True, False, True]


def test_loaded_info_carries_no_page_url_so_yt_dlp_cannot_extract_behind_our_back():
    fake = FakeYtDlp(DUBBED, info={'language': 'en', 'webpage_url': f'https://www.youtube.com/watch?v={VID}'})
    seen = {}
    inner = fake.__call__

    def spy(args, timeout=None, cwd=None, **kw):
        if '--load-info-json' in args:
            seen.update(json.load(open(args[args.index('--load-info-json') + 1])))
        return inner(args, timeout=timeout, cwd=cwd, **kw)
    _download(spy_wrap(fake, spy))
    assert seen and 'webpage_url' not in seen and seen['language'] == 'en'


def spy_wrap(fake, spy):
    spy.calls, spy.extractions, spy.sub_langs = fake.calls, fake.extractions, fake.sub_langs
    return spy


def test_failed_track_under_ignore_errors_is_reported_without_an_exit_code(caplog):
    fake = FakeYtDlp(['en'], info={'language': 'en'}, failing={'en'})
    result = _download(fake)
    assert result.captions_path is None
    assert result.captions_error.startswith('Unable to download video subtitles')
    assert 'exited' not in result.captions_error


def test_silent_failed_track_is_logged_as_no_track_downloaded(caplog):
    fake = FakeYtDlp(['en'], info={'language': 'en'}, failing={'en'}, quiet=True)
    with caplog.at_level(logging.INFO, logger='youtube.download'):
        assert _download(fake).captions_path is None
    assert any('No caption track was downloaded' in r.getMessage() for r in caplog.records)


def test_known_language_without_a_track_logs_what_was_present(tmp_path, caplog):
    _touch(tmp_path, f'{VID}.de-orig.json3', f'{VID}.fr-orig.json3')
    with caplog.at_level(logging.INFO):
        assert captions.pick_file(str(tmp_path), VID, 'en') is None
    msg = next(r.getMessage() for r in caplog.records if 'No en caption track' in r.getMessage())
    assert 'de-orig' in msg and 'fr-orig' in msg
