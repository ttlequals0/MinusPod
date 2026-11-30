"""Download one YouTube video's audio (and captions) with yt-dlp."""
import json
import logging
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass

from youtube import cookies, ytdlp
from youtube.captions import base_language, pick_file, video_language
from youtube.urls import watch_url

logger = logging.getLogger(__name__)
TIMEOUT_S = 1800
CAPTIONS_TIMEOUT_S = 300
_impersonate_cache: dict[str, str | None] = {}
_SUBTITLE_ERROR_PATTERNS = ('unable to download video subtitles', 'unable to download subtitles')

# DownloadError.kind values; None means the failure is not a recognized YouTube condition.
KIND_BLOCKED = 'blocked'
KIND_MEMBERS_ONLY = 'members_only'
# YouTube's own playability text, passed through by yt-dlp. Several phrasings, since YouTube rewords them.
_MEMBERS_ONLY_PATTERNS = ('members-only', "channel's members", 'join this channel')
_BLOCKED_PATTERNS = ('not a bot', 'captcha', 'http error 403')


class DownloadError(Exception):
    def __init__(self, message: str, needs_update: bool = False, kind: str | None = None):
        super().__init__(message)
        self.needs_update = needs_update
        self.kind = kind


def classify_error(stderr: str) -> str | None:
    """KIND_MEMBERS_ONLY or KIND_BLOCKED for a recognized yt-dlp failure, else None."""
    # ERROR lines only, minus subtitle errors: a failed caption track never decides the audio's fate.
    errors = [ln.strip().lower() for ln in (stderr or '').splitlines() if ln.strip().startswith('ERROR:')]
    errors = [ln for ln in errors if not any(pat in ln for pat in _SUBTITLE_ERROR_PATTERNS)]
    if any(pat in ln for ln in errors for pat in _MEMBERS_ONLY_PATTERNS):
        return KIND_MEMBERS_ONLY
    if any(pat in ln for ln in errors for pat in _BLOCKED_PATTERNS):
        return KIND_BLOCKED
    return None


@dataclass
class DownloadResult:
    audio_path: str
    info: dict
    captions_path: str | None


def resolve_bitrate() -> str:
    # Lazy import: main_app imports this package at startup.
    from main_app.pipeline.common import resolve_audio_encode_settings
    return resolve_audio_encode_settings()[0]


def cookies_path() -> str | None:
    # Lazy import: main_app imports this package at startup.
    from main_app import storage
    path = cookies.path(storage)
    return str(path) if path.exists() else None


def _impersonate_target() -> str | None:
    if 'target' not in _impersonate_cache:
        result = ytdlp.run(['--list-impersonate-targets'], timeout=60, extra_args=False, proxy=False)
        _impersonate_cache['target'] = 'chrome' if result.returncode == 0 and 'chrome' in result.stdout.lower() else None
    return _impersonate_cache['target']


def _sub_langs(language: str | None) -> str:
    """Original-language track first, then the plain track; every `-orig` track when no language is known."""
    lang = base_language(language)
    return f'{lang}-orig,{lang},-live_chat' if lang else '.*-orig,-live_chat'


def auth_args() -> list[str]:
    args = []
    cookie_file = cookies_path()
    if cookie_file:
        args += ['--cookies', cookie_file]
    target = _impersonate_target()
    if target:
        args += ['--impersonate', target]
    return args


def _download_args(bitrate: str, auth: list[str], video_url: str) -> list[str]:
    return ['-x', '--audio-format', 'mp3', '--audio-quality', bitrate, '--no-playlist',
            '--write-info-json', '--embed-chapters', '--no-write-playlist-metafiles', '--no-progress',
            '--no-warnings', '--sleep-requests', '1', '--sleep-interval', '2', '--max-sleep-interval', '8',
            '-o', '%(id)s.%(ext)s', *auth, video_url]


def _run_download(args: list[str], work_dir: str, lang: str | None = None) -> subprocess.CompletedProcess:
    try:
        return ytdlp.run(args, timeout=TIMEOUT_S, cwd=work_dir, lang=lang)
    except subprocess.TimeoutExpired as exc:
        raise DownloadError('yt-dlp timed out downloading the video') from exc


def _run_captions(args: list[str], work_dir: str) -> subprocess.CompletedProcess:
    try:
        return ytdlp.run(args, timeout=CAPTIONS_TIMEOUT_S, cwd=work_dir)
    except subprocess.TimeoutExpired as exc:
        raise DownloadError('yt-dlp timed out fetching captions') from exc


def _read_info(work_dir: str, video_id: str) -> dict:
    info_path = os.path.join(work_dir, f'{video_id}.info.json')
    if not os.path.exists(info_path):
        return {}
    try:
        with open(info_path) as fh:
            return json.load(fh)
    except (OSError, ValueError) as exc:
        raise DownloadError('yt-dlp wrote an unreadable info file') from exc


def _fetch_caption_track(video_id: str, work_dir: str, auth: list[str], override: str | None, info: dict,
                         fallback: str | None) -> str | None:
    """Caption file in the feed's language, else the video's own, else the instance's; None if there is none."""
    language = base_language(override) or video_language(info) or base_language(fallback)
    # --ignore-errors: a failed track (e.g. HTTP 429 on the machine-translated one) must not skip the next.
    args = ['--skip-download', '--write-subs', '--write-auto-subs', '--sub-langs', _sub_langs(language),
            '--sub-format', 'json3', '--ignore-errors', '--no-playlist', '--no-progress',
            '--sleep-requests', '1', '-o', '%(id)s.%(ext)s', *auth, watch_url(video_id)]
    result = _run_captions(args, work_dir)
    path = pick_file(work_dir, video_id, language)
    if path or not (result.returncode != 0 or 'unable to download' in (result.stderr or '').lower()):
        return path
    raise DownloadError(f"yt-dlp caption fetch exited {result.returncode}: {ytdlp.trimmed_error(result.stderr)}")


def download(video_id: str, *, want_captions: bool, language: str | None, metadata_lang: str | None = None,
             fallback_language: str | None = None) -> DownloadResult:
    """Fetch audio as mp3 into a fresh temp dir the caller deletes; `metadata_lang` sets the title language."""
    auth = auth_args()
    args = _download_args(resolve_bitrate(), auth, watch_url(video_id))
    work_dir = tempfile.mkdtemp(prefix='minuspod-yt-')
    try:
        result = _run_download(args, work_dir, metadata_lang)
        if result.returncode != 0:
            raise DownloadError(ytdlp.trimmed_error(result.stderr), needs_update=ytdlp.needs_update(result.stderr),
                                kind=classify_error(result.stderr))
        audio_path = os.path.join(work_dir, f'{video_id}.mp3')
        if not os.path.exists(audio_path):
            raise DownloadError('yt-dlp finished without producing an mp3')
        info = _read_info(work_dir, video_id)
        captions_path = None
        if want_captions:
            # A separate call: a caption failure never costs the audio download.
            try:
                captions_path = _fetch_caption_track(video_id, work_dir, auth, language, info, fallback_language)
            except DownloadError as exc:
                logger.warning(f"Could not fetch YouTube captions for {video_id}, continuing without them: {exc}")
        return DownloadResult(audio_path=audio_path, info=info, captions_path=captions_path)
    except BaseException:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise


def fetch_captions(video_id: str, *, language: str | None, fallback_language: str | None = None) -> str | None:
    """Fetch only the json3 captions; the caller deletes the returned file's directory."""
    auth = auth_args()
    work_dir = tempfile.mkdtemp(prefix='minuspod-yt-')
    try:
        info = {}
        if not base_language(language):
            # No feed language: read the video's own before choosing tracks.
            probe = _run_captions(['--skip-download', '--write-info-json', '--no-playlist', '--no-progress',
                                   '-o', '%(id)s.%(ext)s', *auth, watch_url(video_id)], work_dir)
            if probe.returncode != 0:
                raise DownloadError(f"yt-dlp info fetch exited {probe.returncode}: {ytdlp.trimmed_error(probe.stderr)}")
            info = _read_info(work_dir, video_id)
        path = _fetch_caption_track(video_id, work_dir, auth, language, info, fallback_language)
        if not path:
            shutil.rmtree(work_dir, ignore_errors=True)
        return path
    except BaseException:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
