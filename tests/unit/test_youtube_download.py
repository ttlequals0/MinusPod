import json
import os
import shutil
import subprocess
from unittest.mock import patch

import pytest

from youtube import download


def _fake_run(tmp_dir_holder, stderr='', code=0, captions=True):
    def run(args, timeout, cwd=None, **kw):
        tmp_dir_holder.append(cwd)
        if code:
            return subprocess.CompletedProcess(args, code, stdout='', stderr=stderr)
        vid = args[-1].split('v=')[1]
        open(os.path.join(cwd, f'{vid}.mp3'), 'wb').write(b'ID3')
        info = {'id': vid, 'title': 't', 'duration': 100}
        json.dump(info, open(os.path.join(cwd, f'{vid}.info.json'), 'w'))
        if captions:
            json.dump({'events': []}, open(os.path.join(cwd, f'{vid}.en.json3'), 'w'))
        return subprocess.CompletedProcess(args, 0, stdout='', stderr='')
    return run


def test_download_returns_paths_and_passes_flags(tmp_path):
    dirs = []
    with patch.object(download.ytdlp, 'run', side_effect=_fake_run(dirs)) as run, \
            patch.object(download, '_impersonate_target', return_value='chrome'), \
            patch.object(download, 'cookies_path', return_value=None), \
            patch.object(download, 'resolve_bitrate', return_value='128k'):
        result = download.download('vid000000001', want_captions=True, language='en')
    args = run.call_args.args[0]
    assert result.audio_path.endswith('vid000000001.mp3') and os.path.exists(result.audio_path)
    assert result.captions_path.endswith('vid000000001.en.json3')
    for flag in ('-x', '--audio-format', 'mp3', '--audio-quality', '128k', '--no-playlist', '--write-info-json',
                 '--embed-chapters', '--write-subs', '--write-auto-subs', '--sub-format', 'json3',
                 '--impersonate', 'chrome'):
        assert flag in args
    assert '--cookies' not in args
    assert args[args.index('--sub-langs') + 1] == 'en,en-orig,-live_chat'


def test_download_passes_metadata_lang_to_ytdlp():
    with patch.object(download.ytdlp, 'run', side_effect=_fake_run([])) as run, \
            patch.object(download, '_impersonate_target', return_value=None), \
            patch.object(download, 'cookies_path', return_value=None), \
            patch.object(download, 'resolve_bitrate', return_value='128k'):
        download.download('vid000000001', want_captions=False, language='de', metadata_lang='de')
        assert run.call_args.kwargs['lang'] == 'de'
        download.download('vid000000001', want_captions=False, language='en')
        assert run.call_args.kwargs['lang'] is None


@pytest.mark.parametrize('language', ['auto', '', None])
def test_download_auto_language_requests_original_auto_captions(language):
    with patch.object(download.ytdlp, 'run', side_effect=_fake_run([])) as run, \
            patch.object(download, '_impersonate_target', return_value=None), \
            patch.object(download, 'cookies_path', return_value=None), \
            patch.object(download, 'resolve_bitrate', return_value='128k'):
        download.download('vid000000001', want_captions=True, language=language)
    args = run.call_args.args[0]
    assert args[args.index('--sub-langs') + 1] == '.*-orig,-live_chat'


def test_download_without_captions_or_impersonation(tmp_path):
    dirs = []
    with patch.object(download.ytdlp, 'run', side_effect=_fake_run(dirs, captions=False)) as run, \
            patch.object(download, '_impersonate_target', return_value=None), \
            patch.object(download, 'cookies_path', return_value='/data/youtube/cookies.txt'), \
            patch.object(download, 'resolve_bitrate', return_value='96k'):
        result = download.download('vid000000001', want_captions=False, language='en')
    args = run.call_args.args[0]
    assert result.captions_path is None
    assert '--write-subs' not in args and '--impersonate' not in args
    assert args[args.index('--cookies') + 1] == '/data/youtube/cookies.txt'


def test_download_error_carries_trimmed_line_and_update_hint():
    bot = "ERROR: [youtube] vid000000001: Sign in to confirm you're not a bot. Use --cookies"
    with patch.object(download.ytdlp, 'run', side_effect=_fake_run([], stderr=bot, code=1)), \
            patch.object(download, '_impersonate_target', return_value=None), \
            patch.object(download, 'cookies_path', return_value=None), \
            patch.object(download, 'resolve_bitrate', return_value='128k'):
        with pytest.raises(download.DownloadError) as exc:
            download.download('vid000000001', want_captions=False, language='en')
    assert str(exc.value).startswith('ERROR: [youtube] vid000000001: Sign in')
    assert exc.value.needs_update is False
    stale = 'ERROR: [youtube] vid000000001: Unable to extract player version; please report this issue'
    with patch.object(download.ytdlp, 'run', side_effect=_fake_run([], stderr=stale, code=1)), \
            patch.object(download, '_impersonate_target', return_value=None), \
            patch.object(download, 'cookies_path', return_value=None), \
            patch.object(download, 'resolve_bitrate', return_value='128k'):
        with pytest.raises(download.DownloadError) as exc:
            download.download('vid000000001', want_captions=False, language='en')
    assert exc.value.needs_update is True


def _patched():
    return (patch.object(download, '_impersonate_target', return_value=None),
            patch.object(download, 'cookies_path', return_value=None),
            patch.object(download, 'resolve_bitrate', return_value='128k'))


def test_timeout_becomes_download_error_and_cleans_up():
    dirs = []

    def run(args, timeout, cwd=None, **kw):
        dirs.append(cwd)
        raise subprocess.TimeoutExpired('yt-dlp', 1)
    a, b, c = _patched()
    with a, b, c, patch.object(download.ytdlp, 'run', side_effect=run):
        with pytest.raises(download.DownloadError) as exc:
            download.download('vid000000001', want_captions=False, language='en')
    assert 'timed out' in str(exc.value)
    assert dirs and not os.path.exists(dirs[0])


def test_corrupt_info_json_becomes_download_error_and_cleans_up():
    dirs = []

    def run(args, timeout, cwd=None, **kw):
        dirs.append(cwd)
        open(os.path.join(cwd, 'vid000000001.mp3'), 'wb').write(b'ID3')
        open(os.path.join(cwd, 'vid000000001.info.json'), 'w').write('{not json')
        return subprocess.CompletedProcess(args, 0, stdout='', stderr='')
    a, b, c = _patched()
    with a, b, c, patch.object(download.ytdlp, 'run', side_effect=run):
        with pytest.raises(download.DownloadError):
            download.download('vid000000001', want_captions=False, language='en')
    assert dirs and not os.path.exists(dirs[0])


def _fake_captions_run(write_file):
    def run(args, timeout, cwd=None, **kw):
        if write_file:
            vid = args[-1].split('v=')[1]
            open(os.path.join(cwd, f'{vid}.en.json3'), 'w').write('{}')
        return subprocess.CompletedProcess(args, 1, stdout='', stderr='no subs')
    return run


def _fetch(side_effect, language='en'):
    with patch.object(download.ytdlp, 'run', side_effect=side_effect) as run, \
            patch.object(download, '_impersonate_target', return_value=None), \
            patch.object(download, 'cookies_path', return_value=None):
        return download.fetch_captions('vid000000001', language=language), run


def test_fetch_captions_returns_json3_path_and_passes_flags():
    path, run = _fetch(_fake_captions_run(True))
    try:
        assert path.endswith('vid000000001.en.json3')
    finally:
        shutil.rmtree(os.path.dirname(path))
    args = run.call_args.args[0]
    assert '--skip-download' in args and '-x' not in args
    assert args[args.index('--sub-langs') + 1] == 'en,en-orig,-live_chat'
    assert run.call_args.kwargs['timeout'] == download.CAPTIONS_TIMEOUT_S


def test_fetch_captions_returns_none_and_cleans_up_when_nothing_written():
    dirs = []

    def run(args, timeout, cwd=None, **kw):
        dirs.append(cwd)
        return subprocess.CompletedProcess(args, 0, stdout='', stderr='')
    path, _ = _fetch(run)
    assert path is None
    assert not os.path.exists(dirs[0])


def test_fetch_captions_raises_when_yt_dlp_fails_without_a_file():
    dirs = []

    def run(args, timeout, cwd=None, **kw):
        dirs.append(cwd)
        return subprocess.CompletedProcess(args, 1, stdout='', stderr='ERROR: HTTP Error 429: Too Many Requests')
    with pytest.raises(download.DownloadError, match='429'):
        _fetch(run)
    assert not os.path.exists(dirs[0])


def test_fetch_captions_raises_on_timeout():
    with pytest.raises(download.DownloadError):
        _fetch(subprocess.TimeoutExpired('yt-dlp', 300))


def test_download_retries_audio_without_captions_on_subtitle_429():
    dirs = []
    calls = []

    def run(args, timeout, cwd=None, **kw):
        dirs.append(cwd)
        calls.append(list(args))
        if len(calls) == 1:
            return subprocess.CompletedProcess(
                args, 1, stdout='',
                stderr="ERROR: Unable to download video subtitles for 'de': HTTP Error 429: Too Many Requests")
        open(os.path.join(cwd, 'vid000000001.mp3'), 'wb').write(b'ID3')
        json.dump({'id': 'vid000000001', 'title': 't', 'duration': 100},
                  open(os.path.join(cwd, 'vid000000001.info.json'), 'w'))
        return subprocess.CompletedProcess(args, 0, stdout='', stderr='')

    a, b, c = _patched()
    with a, b, c, patch.object(download.ytdlp, 'run', side_effect=run):
        result = download.download('vid000000001', want_captions=True, language='de')
    try:
        assert len(calls) == 2
        assert '--write-subs' in calls[0]
        assert all(flag not in calls[1] for flag in ('--write-subs', '--write-auto-subs', '--sub-langs', '--sub-format'))
        assert dirs[0] == dirs[1]
        assert os.path.exists(result.audio_path)
        assert result.captions_path is None
    finally:
        shutil.rmtree(os.path.dirname(result.audio_path), ignore_errors=True)


def test_download_preserves_written_caption_file_on_subtitle_retry():
    calls = []

    def run(args, timeout, cwd=None, **kw):
        calls.append(list(args))
        if len(calls) == 1:
            json.dump({'events': []}, open(os.path.join(cwd, 'vid000000001.en.json3'), 'w'))
            return subprocess.CompletedProcess(
                args, 1, stdout='',
                stderr="ERROR: Unable to download video subtitles for 'en-orig': HTTP Error 429: Too Many Requests")
        open(os.path.join(cwd, 'vid000000001.mp3'), 'wb').write(b'ID3')
        json.dump({'id': 'vid000000001', 'title': 't', 'duration': 100},
                  open(os.path.join(cwd, 'vid000000001.info.json'), 'w'))
        return subprocess.CompletedProcess(args, 0, stdout='', stderr='')

    a, b, c = _patched()
    with a, b, c, patch.object(download.ytdlp, 'run', side_effect=run):
        result = download.download('vid000000001', want_captions=True, language='en')
    try:
        assert len(calls) == 2
        assert result.captions_path is not None and result.captions_path.endswith('vid000000001.en.json3')
    finally:
        shutil.rmtree(os.path.dirname(result.audio_path), ignore_errors=True)


def test_download_does_not_retry_when_non_subtitle_error_present():
    dirs = []
    mixed_err = (
        "ERROR: Unable to download video subtitles for 'en': HTTP Error 429: Too Many Requests\n"
        "ERROR: [youtube] vid000000001: Sign in to confirm you're not a bot. Use --cookies"
    )
    a, b, c = _patched()
    with a, b, c, patch.object(download.ytdlp, 'run', side_effect=_fake_run(dirs, stderr=mixed_err, code=1)) as run:
        with pytest.raises(download.DownloadError) as exc:
            download.download('vid000000001', want_captions=True, language='en')
    assert run.call_count == 1
    assert 'Sign in to confirm' in str(exc.value)
    assert dirs and not os.path.exists(dirs[0])


def test_download_cleans_up_temp_dir_if_subtitle_retry_fails():
    dirs = []
    calls = []

    def run(args, timeout, cwd=None, **kw):
        dirs.append(cwd)
        calls.append(list(args))
        if len(calls) == 1:
            return subprocess.CompletedProcess(
                args, 1, stdout='',
                stderr="ERROR: Unable to download video subtitles for 'en': HTTP Error 429: Too Many Requests")
        return subprocess.CompletedProcess(
            args, 1, stdout='',
            stderr='ERROR: [youtube] vid000000001: Requested format is not available')

    a, b, c = _patched()
    with a, b, c, patch.object(download.ytdlp, 'run', side_effect=run):
        with pytest.raises(download.DownloadError) as exc:
            download.download('vid000000001', want_captions=True, language='en')
    assert len(calls) == 2
    assert exc.value.needs_update is True
    assert dirs and not os.path.exists(dirs[0])


_BOT = ("ERROR: [youtube] vid000000001: Sign in to confirm you're not a bot. Use --cookies-from-browser or "
        "--cookies for the authentication. See  https://github.com/yt-dlp/yt-dlp/wiki/FAQ  for how to pass cookies")


@pytest.mark.parametrize('stderr, kind', [
    (_BOT, download.KIND_BLOCKED),
    ("ERROR: [youtube] vid000000001: Sign in to confirm you're not a bot", download.KIND_BLOCKED),
    ('ERROR: [youtube] vid000000001: Video unavailable. YouTube is requiring a captcha challenge before playback',
     download.KIND_BLOCKED),
    ('ERROR: unable to download video data: HTTP Error 403: Forbidden', download.KIND_BLOCKED),
    ('ERROR: [youtube] vid000000001: Join this channel to get access to members-only content like this video, '
     'and other exclusive perks.', download.KIND_MEMBERS_ONLY),
    ("ERROR: [youtube] vid000000001: This video is available to this channel's members on level: Gold "
     '(or any higher level).', download.KIND_MEMBERS_ONLY),
    # Members-only wins: no retry or cookie hint for a bot check fixes a missing membership.
    ('ERROR: [youtube] vid000000001: Join this channel to get access to members-only content\n'
     'ERROR: unable to download video data: HTTP Error 403: Forbidden', download.KIND_MEMBERS_ONLY),
    # A caption track's 403 says nothing about the audio.
    ("ERROR: Unable to download video subtitles for 'de': HTTP Error 403: Forbidden", None),
    # Only ERROR lines count.
    ('[download] Got error: HTTP Error 403: Forbidden\nERROR: [youtube] vid000000001: Requested format is not '
     'available', None),
    # The age gate stays an unrecognized (permanent) auth error.
    ('ERROR: [youtube] vid000000001: Sign in to confirm your age. This video may be inappropriate for some users.',
     None),
    ('ERROR: [youtube] vid000000001: Video unavailable', None),
    ('', None),
])
def test_classify_error(stderr, kind):
    assert download.classify_error(stderr) == kind


def test_download_403_is_blocked_and_asks_for_an_update():
    dirs = []
    a, b, c = _patched()
    err = 'ERROR: unable to download video data: HTTP Error 403: Forbidden'
    with a, b, c, patch.object(download.ytdlp, 'run', side_effect=_fake_run(dirs, stderr=err, code=1)):
        with pytest.raises(download.DownloadError) as exc:
            download.download('vid000000001', want_captions=False, language='en')
    assert exc.value.kind == download.KIND_BLOCKED
    assert exc.value.needs_update is True
    assert dirs and not os.path.exists(dirs[0])


def test_download_bot_check_is_blocked_without_an_update():
    dirs = []
    a, b, c = _patched()
    with a, b, c, patch.object(download.ytdlp, 'run', side_effect=_fake_run(dirs, stderr=_BOT, code=1)):
        with pytest.raises(download.DownloadError) as exc:
            download.download('vid000000001', want_captions=False, language='en')
    assert exc.value.kind == download.KIND_BLOCKED
    assert exc.value.needs_update is False


def test_download_error_without_a_known_cause_has_no_kind():
    a, b, c = _patched()
    err = 'ERROR: [youtube] vid000000001: Requested format is not available'
    with a, b, c, patch.object(download.ytdlp, 'run', side_effect=_fake_run([], stderr=err, code=1)):
        with pytest.raises(download.DownloadError) as exc:
            download.download('vid000000001', want_captions=False, language='en')
    assert exc.value.kind is None
