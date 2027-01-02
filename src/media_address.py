"""The media address: a second base URL for the file links of an episode, and the rule that keeps feed keys off it."""
import logging
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import config
from utils.address import normalize_address
from feed_build_support import feed_auth_enabled

logger = logging.getLogger(__name__)

MEDIA_BASE_URL_SETTING = 'media_base_url'
MEDIA_SEND_KEYS_SETTING = 'media_send_feed_keys'
MEDIA_BASE_URL_ENV = 'MEDIA_BASE_URL'
SOURCE_ENV = 'env'
SOURCE_SAVED = 'saved'
SOURCE_NONE = 'none'
_PATH_SEGMENT_TRICKS = re.compile(r'(^|/)(\.|\.\.|%2e|%2e\.|\.%2e|%2e%2e)(/|$)', re.IGNORECASE)
_warned: set[str] = set()


def normalize_media_address(value) -> tuple[str | None, str | None]:
    """(clean address, None) or (None, reason): a client-address URL whose path is a plain prefix."""
    address, problem = normalize_address(value)
    if problem:
        return None, problem
    path = urlsplit(address).path
    if '\\' in address or '//' in path or _PATH_SEGMENT_TRICKS.search(path) or '%2f' in path.lower():
        return None, 'must not contain a relative or encoded path segment'
    prefix = config.URL_PREFIX
    if prefix and not path.rstrip('/').endswith(prefix):
        return None, f'must end with the configured path prefix {prefix}'
    return address, None


def _usable(raw: str | None, origin: str) -> str | None:
    """The clean address, or None (warned once) when the stored or environment value no longer validates."""
    if not raw or not raw.strip():
        return None
    address, problem = normalize_media_address(raw)
    if problem and raw not in _warned:
        _warned.add(raw)
        logger.warning("Ignoring the media address from %s: %s", origin, problem)
    return address


def media_address_state(db) -> dict:
    """{value, source}: the environment value wins over the saved one; value is None when unset or invalid."""
    env = _usable(os.environ.get(MEDIA_BASE_URL_ENV), MEDIA_BASE_URL_ENV)
    if env is not None:
        return {'value': env, 'source': SOURCE_ENV}
    if (os.environ.get(MEDIA_BASE_URL_ENV) or '').strip():
        return {'value': None, 'source': SOURCE_ENV}
    saved = _usable(db.get_setting(MEDIA_BASE_URL_SETTING), 'the saved setting')
    return {'value': saved, 'source': SOURCE_SAVED if saved else SOURCE_NONE}


@dataclass(frozen=True)
class MediaLinks:
    """The media address, the key switch and whether links carry a feed key, read once per response."""
    address: str | None
    send_keys: bool
    keyed: bool

    def base(self, feed_override) -> str | None:
        """The address for one feed's file links, or None to stay on the server address.

        The only place the key switch is enforced: a feed whose links carry a key stays on the server
        address unless the operator allowed keys to leave it.
        """
        if not self.address or (feed_override is not None and not feed_override):
            return None
        if self.keyed and not self.send_keys:
            return None
        return self.address


def load_media_links(db) -> MediaLinks:
    return MediaLinks(media_address_state(db)['value'], db.get_setting_bool(MEDIA_SEND_KEYS_SETTING, False),
                      feed_auth_enabled(db))


_COVER_LINK = r'/([A-Za-z0-9_-]+)/cover-minuspod'


def move_file_links(rss: str, server: str, media: str) -> str:
    """Point the episode file links and the channel cover of a feed on `server` at `media`; the feed URL stays."""
    server, media = server.rstrip('/'), media.rstrip('/')
    if server == media:
        return rss
    rss = rss.replace(f'{server}/episodes/', f'{media}/episodes/')
    return re.sub(re.escape(server) + _COVER_LINK, lambda m: f'{media}/{m.group(1)}/cover-minuspod', rss)
