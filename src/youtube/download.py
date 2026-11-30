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
from youtube.urls import VIDEO_ID, watch_url

logger = logging.getLogger(__name__)
TIMEOUT_S = 1800
CAPTIONS_TIMEOUT_S = 300
_impersonate_cache: dict[str, str | None] = {}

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
    errors = [ln.strip().lower() for ln in (stderr or '').splitlines() if ln.strip().startswith('ERROR:')]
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
    captions_error: str | None = None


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


def _ytdlp_args(flags: list[str], auth: list[str], *target: str) -> list[str]:
    return [*flags, '--no-playlist', '--no-progress', '-o', '%(id)s.%(ext)s', *auth, *target]


def _download_args(bitrate: str, auth: list[str], video_url: str) -> list[str]:
    flags = ['-x', '--audio-format', 'mp3', '--audio-quality', bitrate, '--write-info-json', '--embed-chapters',
             '--no-write-playlist-metafiles', '--no-warnings', '--sleep-requests', '1', '--sleep-interval', '2',
             '--max-sleep-interval', '8']
    return _ytdlp_args(flags, auth, video_url)


def _require_video_id(video_id: str) -> None:
    if not VIDEO_ID.match(video_id or ''):
        raise DownloadError('not a YouTube video id')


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


def _caption_target(video_id: str, work_dir: str) -> list[str]:
    """Reuse the info JSON already on disk so the captions call extracts nothing; else the watch URL."""
    info_path = os.path.join(work_dir, f'{video_id}.info.json')
    try:
        with open(info_path, encoding='utf-8') as fh:
            info = json.load(fh)
        # No webpage_url: a failed load must fail the call, not make yt-dlp quietly extract the page again.
        info.pop('webpage_url', None)
        loaded = os.path.join(work_dir, f'{video_id}.load.json')
        with open(loaded, 'w', encoding='utf-8') as fh:
            json.dump(info, fh)
    except (OSError, ValueError):
        return [watch_url(video_id)]
    return ['--load-info-json', loaded]


def _fetch_caption_track(video_id: str, work_dir: str, auth: list[str], override: str | None, info: dict,
                         fallback: str | None) -> str | None:
    """Caption file in the feed's language, else the video's own, else the instance's; None if there is none."""
    language = base_language(override) or video_language(info) or base_language(fallback)
    # --ignore-errors: a failed track (e.g. HTTP 429 on the machine-translated one) must not skip the next.
    flags = ['--skip-download', '--write-subs', '--write-auto-subs', '--sub-langs', _sub_langs(language),
             '--sub-format', 'json3', '--ignore-errors', '--sleep-requests', '1']
    target = _caption_target(video_id, work_dir)
    result = _run_captions(_ytdlp_args(flags, auth, *target), work_dir)
    if result.returncode != 0 and target[0] == '--load-info-json':
        logger.info(f"yt-dlp could not load the saved info for {video_id}; extracting again for captions: "
                     f"{ytdlp.trimmed_error(result.stderr)}")
        result = _run_captions(_ytdlp_args(flags, auth, watch_url(video_id)), work_dir)
    else:
        logger.debug(f"Captions for {video_id} fetched with {'saved info' if len(target) > 1 else 'a page extraction'}")
    path = pick_file(work_dir, video_id, language)
    if path:
        return path
    detail = ytdlp.trimmed_error(result.stderr).removeprefix('WARNING: ').removeprefix('ERROR: ')
    if result.returncode != 0:
        raise DownloadError(f"yt-dlp exited {result.returncode}: {detail}")
    if 'unable to download' in detail.lower():
        raise DownloadError(detail)
    logger.info(f"No caption track was downloaded for {video_id}")
    return None


def download(video_id: str, *, want_captions: bool, language: str | None, metadata_lang: str | None = None,
             fallback_language: str | None = None) -> DownloadResult:
    """Fetch audio as mp3 into a fresh temp dir the caller deletes; `metadata_lang` sets the title language."""
    _require_video_id(video_id)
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
        captions_path = captions_error = None
        if want_captions:
            # A separate call: a caption failure never costs the audio download.
            try:
                captions_path = _fetch_caption_track(video_id, work_dir, auth, language, info, fallback_language)
            except DownloadError as exc:
                captions_error = str(exc)
        return DownloadResult(audio_path=audio_path, info=info, captions_path=captions_path,
                              captions_error=captions_error)
    except BaseException:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise


def fetch_captions(video_id: str, *, language: str | None, fallback_language: str | None = None) -> str | None:
    """Fetch only the json3 captions; the caller deletes the returned file's directory."""
    _require_video_id(video_id)
    auth = auth_args()
    work_dir = tempfile.mkdtemp(prefix='minuspod-yt-')
    try:
        info = {}
        if not base_language(language):
            # No feed language: read the video's own before choosing tracks.
            probe = _run_captions(_ytdlp_args(['--skip-download', '--write-info-json'], auth, watch_url(video_id)),
                                  work_dir)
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
