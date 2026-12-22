"""Check GitHub Releases for newer MinusPod versions.

Channels: 'stable' (newest non-prerelease) and 'edge' (newest release of any
kind); drafts are ignored. Owns the release fetch, cache, version comparison,
the /system/updates payload, and the daily tick that notifies once per new version.
"""
import json
import logging
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

from config import HTTP_TIMEOUT_API
import pairing_tokens
from utils.app_version import APP_VERSION as __version__, app_user_agent
from utils.community_tags import GITHUB_REPO
from utils.safe_http import URLTrust, get_capped

logger = logging.getLogger('update_checker')

NOTES_MAX_CHARS = 2000
MAC_DMG_ARCH = 'arm64'
MAC_DMG_HOSTS = frozenset({'github.com', 'objects.githubusercontent.com'})


def parse_version(text):
    """'v2.73.0' or '2.73.0' -> (2, 73, 0); None when not three ints."""
    if not text:
        return None
    parts = str(text).strip().lstrip('v').split('.')
    if len(parts) != 3:
        return None
    try:
        return tuple(int(p) for p in parts)
    except ValueError:
        return None


def _release_info(release):
    date = (release.get('published_at') or '')[:10] or None
    return {
        'version': (release.get('tag_name') or '').lstrip('v'),
        'releaseDate': date,
        'url': release.get('html_url'),
        'notes': (release.get('body') or '')[:NOTES_MAX_CHARS],
    }


def mac_download_url(release):
    """The https URL of the release's Mac DMG asset, else None.

    The name is the one macos-app.yml uploads: MinusPod-<version>-arm64.dmg.
    """
    version = (release.get('tag_name') or '').lstrip('v')
    if not version:
        return None
    wanted = f'MinusPod-{version}-{MAC_DMG_ARCH}.dmg'
    for asset in release.get('assets') or []:
        if not isinstance(asset, dict) or asset.get('name') != wanted or asset.get('state') != 'uploaded':
            continue
        url = asset.get('browser_download_url')
        if not isinstance(url, str):
            continue
        parts = urlsplit(url)
        if (parts.scheme == 'https' and parts.hostname in MAC_DMG_HOSTS
                and parts.port is None and not parts.username):
            return url
    return None


def build_status(releases, channel, current_version=__version__, mac_app=False):
    """Assemble the /system/updates payload from a GitHub releases list.

    The releases list is newest-first, as GitHub returns it. Under the Mac app
    an update is announced only once its DMG is attached, and carries its URL.
    """
    published = [r for r in releases if not r.get('draft')]
    stable = next((r for r in published if not r.get('prerelease')), None)
    edge = published[0] if published else None

    current = {'version': current_version}
    for r in published:
        if (r.get('tag_name') or '').lstrip('v') == current_version:
            date = (r.get('published_at') or '')[:10]
            if date:
                current['releaseDate'] = date
            break

    status = {
        'current': current,
        'stable': _release_info(stable) if stable else None,
        'edge': _release_info(edge) if edge else None,
        'channel': channel,
        'updateAvailable': False,
    }
    target = status['stable'] if channel == 'stable' else status['edge']
    cur = parse_version(current_version)
    if target and cur:
        remote = parse_version(target['version'])
        if remote and remote > cur:
            status['updateAvailable'] = True
    if mac_app and status['updateAvailable']:
        source = stable if channel == 'stable' else edge
        dmg = mac_download_url(source)
        if dmg:
            status['macDownloadUrl'] = dmg
        else:
            status['updateAvailable'] = False
    return status


RELEASES_URL = f'https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=100'
RELEASES_MAX_BYTES = 2 * 1024 * 1024
CACHE_TTL_S = 6 * 3600
REFRESH_MIN_INTERVAL_S = 30
FAILURE_BACKOFF_S = 300

_cache_lock = threading.Lock()
_fetch_lock = threading.Lock()
_cache = {'at': 0.0, 'releases': None, 'failure': None}


def fetch_releases():
    """Fetch the releases list from the GitHub API (newest first)."""
    body = get_capped(
        RELEASES_URL, URLTrust.OPERATOR_CONFIGURED, RELEASES_MAX_BYTES,
        timeout=HTTP_TIMEOUT_API,
        headers={'Accept': 'application/vnd.github+json',
                 'User-Agent': app_user_agent()})
    releases = json.loads(body.decode('utf-8'))
    if not isinstance(releases, list):
        detail = releases.get('message') if isinstance(releases, dict) else None
        suffix = f': {detail[:200]}' if isinstance(detail, str) and detail else ''
        raise ValueError(f'unexpected GitHub releases payload{suffix}')
    return releases


def get_releases(force=False):
    """Cached releases list. force bypasses the TTL but a live fetch is
    still throttled. A failed fetch is not retried for FAILURE_BACKOFF_S."""

    def _cached(force_inner):
        with _cache_lock:
            have = _cache['releases'] is not None
            age = time.time() - _cache['at']
            if have and (age < REFRESH_MIN_INTERVAL_S
                         or (not force_inner and age < CACHE_TTL_S)):
                return _cache['releases']
        return None

    cached = _cached(force)
    if cached is not None:
        return cached
    with _fetch_lock:
        # another thread may have fetched while we waited on the lock
        cached = _cached(force)
        if cached is not None:
            return cached
        with _cache_lock:
            failure, stale = _cache['failure'], _cache['releases']
        if failure is not None and time.time() - failure[0] < FAILURE_BACKOFF_S:
            if stale is not None:
                return stale
            raise ValueError(failure[1])
        try:
            releases = fetch_releases()
        except Exception as e:
            with _cache_lock:
                _cache['failure'] = (time.time(), (str(e) or type(e).__name__)[:200])
            raise
        with _cache_lock:
            _cache['releases'] = releases
            _cache['at'] = time.time()
            _cache['failure'] = None
        return releases


def get_update_status(db, force=False):
    """The /system/updates payload for this instance's channel setting."""
    mac_app = pairing_tokens.launcher_secret() is not None
    channel = db.get_setting('update_channel') or 'stable'
    if channel not in ('stable', 'edge'):
        channel = 'stable'
    if not force and not db.get_setting_bool('update_check_enabled', default=True):
        # Checks are off: answer from the cache, never the network.
        with _cache_lock:
            releases = _cache['releases'] or []
        return build_status(releases, channel, mac_app=mac_app)
    return build_status(get_releases(force=force), channel, mac_app=mac_app)


CHECK_INTERVAL_S = 24 * 3600


def _parse_iso(text):
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def update_check_tick(db):
    """Daily update check. Fires the Update Available notification once
    per newly seen version on the selected channel. Never raises."""
    if not db.get_setting_bool('update_check_enabled', default=True):
        return
    last_run = _parse_iso(db.get_setting('update_check_last_run'))
    now = datetime.now(timezone.utc)
    if last_run is not None and (now - last_run).total_seconds() < CHECK_INTERVAL_S:
        return
    try:
        status = get_update_status(db)
    except Exception as e:
        logger.warning(f"Update check failed: {e}")
        return
    with _cache_lock:
        outage = _cache['failure'] is not None
    if outage:
        # Answered from an old list; leave the run unstamped so the next tick retries.
        return
    db.set_setting('update_check_last_run', now.isoformat())
    if not status['updateAvailable']:
        return
    target = status['stable'] if status['channel'] == 'stable' else status['edge']
    remote = parse_version(target['version'])
    last_notified = parse_version(db.get_setting('update_check_last_notified'))
    if last_notified and remote and remote <= last_notified:
        return
    import webhook_service
    webhook_service.fire_update_available_event(
        target['version'], status['channel'],
        target.get('releaseDate'), target.get('url'))
    db.set_setting('update_check_last_notified', target['version'])
