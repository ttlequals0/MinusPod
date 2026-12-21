"""yt-dlp binary lifecycle: baked floor, self-updating data-dir copy, subprocess wrapper."""
import logging
import os
import shlex
import shutil
import subprocess
import tempfile
import threading
from datetime import timedelta
from pathlib import Path
from urllib.parse import unquote, urlsplit

from utils.http import redact_exc, redact_log_text
from utils.time import parse_iso_utc, utc_now, utc_now_iso

logger = logging.getLogger(__name__)

BAKED_PATH = os.environ.get('MINUSPOD_YTDLP_PATH') or '/usr/local/bin/yt-dlp'
RUNTIME_NOT_EXECUTABLE = 'runtime yt-dlp copy is not executable; using the image copy'
UPDATE_INTERVAL = timedelta(hours=24)
FAILURE_UPDATE_COOLDOWN = timedelta(hours=1)
# A 403 on the media request is most often an outdated extractor, so it asks for an update too.
_UPDATE_HINTS = ('please report this issue', 'unable to extract',
                 'requested format is not available', 'nsig extraction failed')
_booted = False
_ensured_path: Path | None = None
_baked_version: tuple[str, str | None] | None = None
_baked_lock = threading.Lock()
_warmup_thread: threading.Thread | None = None
_fallback_for: Path | None = None
_update_lock = threading.Lock()
_warned_extra_args: set[str] = set()
_warned_proxy: set[str] = set()
MAX_EXTRA_ARGS_LENGTH = 1000
MAX_PROXY_LENGTH = 500
PROXY_SCHEMES = frozenset({'http', 'https', 'socks4', 'socks5', 'socks5h'})
PROXY_ERROR = 'proxy URL must start with http://, https://, socks4://, socks5:// or socks5h:// and name a host'
DENIED_FLAGS = frozenset({
    '--exec', '--exec-before-download', '--no-exec', '-o', '--output', '-P', '--paths', '-a', '--batch-file',
    '--load-info-json', '--config-location', '--config-locations', '--cookies', '--cookies-from-browser',
    '--download-archive', '-j', '--dump-json', '-J', '--dump-single-json', '--print', '--print-to-file',
    '--ffmpeg-location', '--downloader', '--external-downloader', '--downloader-args',
    '--external-downloader-args', '--postprocessor-args', '--ppa', '--use-postprocessor', '--js-runtimes',
    '--remote-components', '--plugin-dirs', '--netrc', '--netrc-location', '--netrc-cmd', '--cache-dir',
    '--alias', '-U', '--update', '--update-to', '--write-link', '--write-url-link', '--write-webloc-link',
    '--write-desktop-link', '--write-lnk-link',
    '-u', '--username', '-p', '--password', '-2', '--twofactor', '--ap-username', '--ap-password',
    '--video-password', '--client-certificate-password', '--client-certificate-key-password',
})


# The `lang` values yt-dlp's YouTube extractor accepts; any other value fails the extraction.
YOUTUBE_LANG_CODES = frozenset({
    'af', 'az', 'id', 'ms', 'bs', 'ca', 'cs', 'da', 'de', 'et', 'en-IN', 'en-GB', 'en', 'es', 'es-419', 'es-US',
    'eu', 'fil', 'fr', 'fr-CA', 'gl', 'hr', 'zu', 'is', 'it', 'sw', 'lv', 'lt', 'hu', 'nl', 'no', 'uz', 'pl',
    'pt-PT', 'pt', 'ro', 'sq', 'sk', 'sl', 'sr-Latn', 'fi', 'sv', 'vi', 'tr', 'be', 'bg', 'ky', 'kk', 'mk', 'mn',
    'ru', 'sr', 'uk', 'el', 'hy', 'iw', 'ur', 'ar', 'fa', 'ne', 'mr', 'hi', 'as', 'bn', 'pa', 'gu', 'or', 'ta',
    'te', 'kn', 'ml', 'si', 'th', 'lo', 'my', 'ka', 'am', 'km', 'zh-CN', 'zh-TW', 'zh-HK', 'ja', 'ko',
})
# Whisper codes YouTube spells differently.
_YOUTUBE_LANG_ALIASES = {'he': 'iw', 'zh': 'zh-CN', 'nb': 'no', 'nn': 'no', 'tl': 'fil'}


def youtube_lang(code: str | None) -> str | None:
    """yt-dlp's `lang` for a Whisper-style code; None for auto, English or a language YouTube lacks."""
    # English is omitted: `lang=en` would turn other-language videos' titles and chapters into English.
    code = (code or '').strip().lower()
    code = _YOUTUBE_LANG_ALIASES.get(code, code)
    if code == 'en' or code not in YOUTUBE_LANG_CODES:
        return None
    return code


def feed_lang(db, language_override: str | None) -> str | None:
    """yt-dlp `lang` for a feed: its language override, else the global Whisper language."""
    code = (language_override or '').strip()
    if not code:
        try:
            code = db.get_setting('whisper_language') or ''
        except Exception:
            code = ''
    return youtube_lang(code if isinstance(code, str) else '')


def with_lang(tokens: list[str], lang: str | None) -> list[str]:
    """Add `lang` to the YouTube extractor arguments in tokens; an operator's own `lang` wins."""
    # yt-dlp keeps only the last --extractor-args per extractor, so append to the operator's entry.
    if not lang:
        return list(tokens)
    out = list(tokens)
    for i in range(len(out) - 1, -1, -1):
        token = out[i]
        if token == '--extractor-args' and i + 1 < len(out):
            index, value, prefix = i + 1, out[i + 1], ''
        elif token.startswith('--extractor-args='):
            index, value, prefix = i, token.split('=', 1)[1], '--extractor-args='
        else:
            continue
        key, _, rest = value.partition(':')
        if 'youtube' not in [k.strip().lower() for k in key.split(',')]:
            continue
        if any(part.split('=', 1)[0].strip().lower() == 'lang' for part in rest.split(';')):
            return out
        out[index] = f'{prefix}{key}:{rest};lang={lang}' if rest else f'{prefix}{key}:lang={lang}'
        return out
    return [*out, '--extractor-args', f'youtube:lang={lang}']


class YtDlpNotInstalled(RuntimeError):
    pass


def runtime_dir(storage) -> Path:
    return Path(storage.data_dir) / 'youtube' / 'bin'


def runtime_path(storage) -> Path:
    return runtime_dir(storage) / 'yt-dlp'


def binary_version(path) -> str | None:
    try:
        out = subprocess.run([str(path), '--version'], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    text = out.stdout.strip()
    return text if out.returncode == 0 and text else None


def baked_version() -> str | None:
    """Version of the image copy, probed once per process (the image does not change under it)."""
    global _baked_version
    cached = _baked_version
    if cached is None or cached[0] != BAKED_PATH:
        # Concurrent callers wait here and reuse the one probe.
        with _baked_lock:
            if _baked_version is None or _baked_version[0] != BAKED_PATH:
                _baked_version = (BAKED_PATH, binary_version(BAKED_PATH))
            cached = _baked_version
    return cached[1]


def warm_baked_version() -> None:
    """Fill the baked-version cache off the request path; a cold yt-dlp can take seconds to start."""
    try:
        baked_version()
    except Exception as exc:
        logger.warning("yt-dlp version warm-up failed: %s", redact_exc(exc))


def start_baked_version_warmup() -> threading.Thread:
    """Start the version warm-up thread once per process; later calls return it."""
    global _warmup_thread
    with _baked_lock:
        if _warmup_thread is None:
            _warmup_thread = threading.Thread(
                target=warm_baked_version, name='ytdlp-version-warmup', daemon=True)
            _warmup_thread.start()
        return _warmup_thread


def _version_tuple(text: str | None) -> tuple:
    try:
        return tuple(int(p) for p in (text or '').split('.'))
    except ValueError:
        return ()


def _install_baked(target: Path) -> None:
    """Copy the baked binary next to target, then rename over it (safe under concurrent workers)."""
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix='.yt-dlp-')
    os.close(fd)
    try:
        shutil.copyfile(BAKED_PATH, tmp)
        os.chmod(tmp, 0o755)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def ensure_runtime_binary(storage, db) -> Path:
    global _ensured_path, _fallback_for
    target = runtime_path(storage)
    if _fallback_for == target:
        return Path(BAKED_PATH)
    baked = baked_version()
    if not os.path.exists(target):
        if baked is None:
            raise YtDlpNotInstalled('yt-dlp is not installed in this image')
        _install_baked(target)
        _ensured_path = target
        return target
    target.chmod(0o755)
    current = binary_version(target)
    if current is None:
        db.set_setting('youtube_ytdlp_last_error', RUNTIME_NOT_EXECUTABLE, is_default=False)
        logger.warning(RUNTIME_NOT_EXECUTABLE)
        _fallback_for = target
        return Path(BAKED_PATH)
    if _version_tuple(baked) > _version_tuple(current):
        _install_baked(target)
    _ensured_path = target
    return target


def parse_extra_args(text: str) -> list[str]:
    """Split the extra-arguments setting like a shell; reject unsafe or unparseable input."""
    if len(text) > MAX_EXTRA_ARGS_LENGTH:
        raise ValueError(f'extra yt-dlp arguments: at most {MAX_EXTRA_ARGS_LENGTH} characters')
    try:
        tokens = shlex.split(text)
    except ValueError:
        raise ValueError('extra yt-dlp arguments: unbalanced quotes') from None
    expects_value = False
    for token in tokens:
        if '://' in token or (not token.startswith('-') and not expects_value):
            raise ValueError(f'extra yt-dlp arguments: unexpected value {token}')
        expects_value = token.startswith('-') and '=' not in token
        if token.startswith('-') and not token.startswith('--') and len(token) > 2:
            raise ValueError(f'extra yt-dlp arguments: use the long form for {token}')
        flag = token.split('=', 1)[0]
        if flag in DENIED_FLAGS or (
                flag.startswith('--') and (flag == '--' or any(d.startswith(flag) for d in DENIED_FLAGS))):
            raise ValueError(f'extra yt-dlp arguments: {flag} is not allowed')
    return tokens


def parse_proxy_url(text: str) -> str:
    """Validate the proxy URL setting; the error text never echoes the value (it may carry credentials)."""
    text = (text or '').strip()
    if not text:
        return ''
    if len(text) > MAX_PROXY_LENGTH:
        raise ValueError(f'proxy URL: at most {MAX_PROXY_LENGTH} characters')
    try:
        parsed = urlsplit(text)
        valid = (parsed.scheme.lower() in PROXY_SCHEMES and bool(parsed.hostname) and parsed.port != 0
                 and not any(c.isspace() for c in text))
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(PROXY_ERROR)
    return text


def mask_proxy_url(text: str) -> str:
    """The proxy URL with any password replaced by ***, safe to return from the API."""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ''
    if parts.password is None:
        return text
    host = parts.netloc.rsplit('@', 1)[1]
    return parts._replace(netloc=f'{parts.username}:***@{host}').geturl()


def restore_proxy_password(submitted: str, stored: str) -> str:
    """Swap a masked *** password in `submitted` for the stored one; the scheme, host and user must be unchanged."""
    try:
        parts = urlsplit(submitted)
        prior = urlsplit(stored)
    except ValueError:
        return submitted
    old = prior.password
    if parts.password != '***' or old is None:
        return submitted
    if (parts.scheme.lower(), (parts.hostname or '').lower(), parts.username) != (
            prior.scheme.lower(), (prior.hostname or '').lower(), prior.username):
        raise ValueError('proxy host or user changed: enter the proxy password again')
    host = parts.netloc.rsplit('@', 1)[1]
    return parts._replace(netloc=f'{parts.username}:{old}@{host}').geturl()


def scrub_proxy(text: str, proxy_url: str) -> str:
    """Mask the proxy URL and its password wherever they appear in `text`."""
    try:
        password = urlsplit(proxy_url).password
    except ValueError:
        return text
    if not password or not text:
        return text
    text = text.replace(proxy_url, mask_proxy_url(proxy_url))
    for secret in {password, unquote(password)}:
        text = text.replace(secret, '***')
    return text


def _configured(db, key: str, parser, warned: set, label: str):
    """Parse a stored setting; an invalid value is logged once and ignored."""
    text = db.get_setting(key) or ''
    try:
        return parser(text)
    except ValueError as exc:
        if text not in warned:
            warned.add(text)
            logger.warning('Ignoring stored %s: %s', label, exc)
        return parser('')


def configured_proxy(db) -> str:
    return _configured(db, 'youtube_proxy_url', parse_proxy_url, _warned_proxy, 'YouTube proxy URL')


def _configured_extra_args(db) -> list[str]:
    return _configured(db, 'youtube_ytdlp_extra_args', parse_extra_args, _warned_extra_args,
                       'yt-dlp extra arguments')


def run(args: list[str], *, timeout: int, cwd=None, storage=None, db=None,
        extra_args: bool = True, proxy: bool = True, lang: str | None = None) -> subprocess.CompletedProcess:
    """Run yt-dlp; `lang` (from youtube_lang) asks YouTube for titles, descriptions and chapters in that language."""
    # Lazy import: main_app imports this package at startup.
    from main_app import db as app_db, storage as app_storage
    from utils.subprocess_registry import tracked_run
    storage = storage or app_storage
    db = db or app_db
    if _ensured_path is not None and _ensured_path == runtime_path(storage) and _ensured_path.exists():
        binary = _ensured_path
    else:
        binary = ensure_runtime_binary(storage, db)
    proxy_url = configured_proxy(db) if proxy else ''
    leading = [*(['--proxy', proxy_url] if proxy_url else []), *(_configured_extra_args(db) if extra_args else [])]
    leading = with_lang(leading, lang)
    try:
        result = tracked_run([str(binary), *leading, *args], capture_output=True, text=True,
                             timeout=timeout, cwd=cwd)
    except FileNotFoundError as exc:
        raise YtDlpNotInstalled(str(exc)) from exc
    if proxy_url:
        result.stdout = scrub_proxy(result.stdout, proxy_url)
        result.stderr = scrub_proxy(result.stderr, proxy_url)
    return result


def trimmed_error(stderr: str) -> str:
    lines = [ln.strip() for ln in (stderr or '').splitlines() if ln.strip()]
    errors = [ln for ln in lines if ln.startswith('ERROR:')]
    text = (errors or lines or ['yt-dlp failed'])[-1]
    return redact_log_text(text)[:500]


def needs_update(stderr: str) -> bool:
    low = (stderr or '').lower()
    if any(hint in low for hint in _UPDATE_HINTS):
        return True
    # A 403 counts only as a final ERROR; a retried one is a warning.
    return any('http error 403' in ln for ln in low.splitlines() if ln.strip().startswith('error:'))


def update_binary(storage, db, target: Path | None = None) -> dict:
    """Self-update the runtime copy; `target` is the already-ensured binary path."""
    if not _update_lock.acquire(blocking=False):
        return {'updated': False, 'version': db.get_setting('youtube_ytdlp_version'), 'error': 'update already running'}
    try:
        return _update_binary_locked(storage, db, target)
    finally:
        _update_lock.release()


def _update_failed(db, version, error) -> dict:
    """Store and log an update failure; error is already redacted."""
    db.set_setting('youtube_ytdlp_last_error', error, is_default=False)
    logger.warning(f"yt-dlp update failed (version {version}): {error}")
    return {'updated': False, 'version': version, 'error': error}


def _update_binary_locked(storage, db, target) -> dict:
    now = utc_now_iso()
    db.set_setting('youtube_ytdlp_last_check_at', now, is_default=False)
    target = target or ensure_runtime_binary(storage, db)
    if str(target) == BAKED_PATH:
        # ensure_runtime_binary already stored and logged this.
        return {'updated': False, 'version': baked_version(), 'error': RUNTIME_NOT_EXECUTABLE}
    before = binary_version(target)
    result = run(['-U'], timeout=300, storage=storage, db=db, extra_args=False)
    if result.returncode != 0:
        return _update_failed(db, before, trimmed_error(result.stderr or result.stdout))
    after = binary_version(target)
    if after is None:
        return _update_failed(db, before, 'version probe failed after update')
    updated = after != before or 'updated yt-dlp' in (result.stdout or '').lower()
    db.set_setting('youtube_ytdlp_version', after, is_default=False)
    db.set_setting('youtube_ytdlp_last_error', '', is_default=False)
    if updated:
        db.set_setting('youtube_ytdlp_last_update_at', now, is_default=False)
        logger.info(f"yt-dlp updated {before} -> {after}")
    else:
        logger.info(f"yt-dlp is current ({after})")
    return {'updated': updated, 'version': after, 'error': None}


def update_tick(db):
    """Daily self-update, once at boot then every 24 h. Never raises."""
    global _booted
    try:
        if not db.get_setting_bool('youtube_enabled', False):
            return
        from main_app import storage  # lazy: avoids an import cycle
        if not db.get_setting_bool('youtube_ytdlp_auto_update', True):
            return
        last = parse_iso_utc(db.get_setting('youtube_ytdlp_last_check_at'))
        if _booted and last and utc_now() - last < UPDATE_INTERVAL:
            return
        _booted = True
        update_binary(storage, db, ensure_runtime_binary(storage, db))
    except Exception as exc:
        logger.warning(f"yt-dlp update failed: {exc}")
        try:
            db.set_setting('youtube_ytdlp_last_error', redact_exc(exc, 500), is_default=False)
        except Exception:
            logger.warning("could not record yt-dlp error", exc_info=True)


def status(db) -> dict:
    return {'bakedVersion': baked_version(), 'version': db.get_setting('youtube_ytdlp_version')}


def update_after_failure(db, log, prefix=''):
    """Self-update the binary after an outdated-extractor failure; never raises."""
    from main_app import storage  # lazy: main_app instantiates Storage on import
    try:
        if not db.get_setting_bool('youtube_ytdlp_auto_update', True):
            return
        last = parse_iso_utc(db.get_setting('youtube_ytdlp_last_check_at'))
        if last and utc_now() - last < FAILURE_UPDATE_COOLDOWN:
            return
        update_binary(storage, db)
    except Exception as exc:
        log.warning(f"{prefix}yt-dlp update failed: {exc}")
