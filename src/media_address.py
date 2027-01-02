"""The media address: a second base URL for the file links of an episode, and the rule that keeps feed keys off it."""
import logging
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import config
from culvert_urls import IMAGE_URL_LINK, map_feed_links
from server_links import is_server_link
from utils.address import normalize_address
from utils.sources import SOURCE_ENV, SOURCE_NONE, SOURCE_SAVED

logger = logging.getLogger(__name__)

MEDIA_BASE_URL_SETTING = 'media_base_url'
MEDIA_SEND_KEYS_SETTING = 'media_send_feed_keys'
MEDIA_KEYS_ORIGIN_SETTING = 'media_keys_origin'
MEDIA_BASE_URL_ENV = 'MEDIA_BASE_URL'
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


_KEYED = re.compile(r'[?&;](?:amp;)?key=|[0-9a-f]{64}', re.IGNORECASE)

def has_feed_key(url: str) -> bool:
    """True if a link holds a feed key: `key=` in the query or a 64-hex token in the cover path."""
    return _KEYED.search(url) is not None


@dataclass(frozen=True)
class MediaLinks:
    """The media address and the key switch, read once per response."""
    address: str | None
    send_keys: bool

    def base(self, feed_override, has_key: bool) -> str | None:
        """The address for one link, or None to stay on the server address; a keyed link moves only when the operator allowed keys to leave."""
        if not self.address or (feed_override is not None and not feed_override):
            return None
        if has_key and not self.send_keys:
            return None
        return self.address


def origin_of(address: str | None) -> str:
    """scheme://host[:port] in lowercase with a default port dropped; empty for no address."""
    if not address:
        return ''
    parts = urlsplit(address)
    scheme, host = parts.scheme.lower(), (parts.hostname or '').lower()
    host = f'[{host}]' if ':' in host else host
    port = parts.port
    shown = f':{port}' if port and port != {'http': 80, 'https': 443}.get(scheme) else ''
    return f'{scheme}://{host}{shown}'


def _same_address(a: str, b: str) -> bool:
    """Whether two addresses are one origin and one path, so a move between them changes nothing."""
    return origin_of(a) == origin_of(b) and urlsplit(a).path.rstrip('/') == urlsplit(b).path.rstrip('/')


def record_keys_consent(db, send: bool, address: str | None) -> None:
    """Store the switch and the origin it was given for; a switch without an address is stored off."""
    send = send and bool(address)
    db.set_setting(MEDIA_SEND_KEYS_SETTING, 'true' if send else 'false', is_default=False)
    db.set_setting(MEDIA_KEYS_ORIGIN_SETTING, origin_of(address) if send else '', is_default=False)


def send_keys_enabled(db, address: str | None) -> bool:
    """The switch, valid only for the origin it was given for; a read, never a write."""
    return (db.get_setting_bool(MEDIA_SEND_KEYS_SETTING, False) and bool(address)
            and (db.get_setting(MEDIA_KEYS_ORIGIN_SETTING) or '') == origin_of(address))


def reset_stale_keys_consent(db) -> None:
    """Turn a stored consent off when it was given for another origin than the current address, so it cannot come back."""
    if db.get_setting_bool(MEDIA_SEND_KEYS_SETTING, False) and not send_keys_enabled(db, media_address_state(db)['value']):
        record_keys_consent(db, False, None)
        logger.info("Feed keys are no longer sent to the media address: it is not the host the switch was enabled for")


def load_media_links(db) -> MediaLinks:
    address = media_address_state(db)['value']
    return MediaLinks(address, send_keys_enabled(db, address))


class KeyWouldReachMedia(Exception):
    """A link holding a feed key would be served from the media address while the key switch is off."""


def _link_slug(path: str) -> str:
    """The feed a server link belongs to, from its path after the base address."""
    parts = path.split('/')
    return parts[1] if parts[0] == 'episodes' else parts[0]


def move_file_links(rss: str, server: str, links: MediaLinks, overrides: dict, slug: str, direct: bool = False) -> str:
    """Move this feed's own file links on `server` to the media address by each feed's override; raise KeyWouldReachMedia if a forbidden key would land there.

    Only links that are exactly what the renderer writes for the feed move or are checked; a direct feed's enclosures never are.
    """
    media = links.address
    if not media or _same_address(server, media):
        return rss
    server_prefix, media_prefix = server.rstrip('/') + '/', media.rstrip('/') + '/'
    same_origin = origin_of(server) == origin_of(media)  # keys reach no host that was not already receiving them

    def move(url):
        ours = is_server_link(url, server_prefix, slug)
        if ours:
            rest = url[len(server_prefix):]
            target = links.base(overrides.get(_link_slug(rest)), has_feed_key(url))
            if target is None:
                return url  # a server link that stays on the server base is never on the media address
            url = target.rstrip('/') + '/' + rest
        # A keyed link of ours that reached the media address, or one shaped like ours already under it.
        if (not links.send_keys and not same_origin and has_feed_key(url) and url.startswith(media_prefix)
                and (ours or is_server_link(url, media_prefix, slug))):
            raise KeyWouldReachMedia
        return url

    return map_feed_links(rss, move, IMAGE_URL_LINK, direct=direct)
