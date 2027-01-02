"""Culvert remote addresses: the relay base, hashed slugs, and the mapping of local feed links to them."""
import functools
import re
from typing import NamedTuple
from urllib.parse import unquote

from flask import current_app, g, has_request_context
from werkzeug.exceptions import HTTPException

from config import valid_server_url
from culvert_dispatch import (
    RECENTS_ENDPOINTS, SLUG_ARGUMENT, allowed_endpoints,
)
from culvert_identity import IdentityResult, IdentityState, load_identity
from culvert_slug import RECENTS_PATH, slug_hash
from utils.culvert_defaults import SettingRows, culvert_enabled, culvert_server_url

_MEMO = 'culvert_remote_address'
_HOST = 'culvert.invalid'
# The text of a feed that is not markup to rewrite: CDATA sections and comments.
_INERT_MARKS = (('<![CDATA[', ']]>'), ('<!--', '-->'))
# The only places a feed carries a link to this instance.
_ATTRIBUTE_LINK = re.compile(
    r'(<(?:enclosure|podcast:transcript|podcast:chapters) url="|<itunes:image href=")([^"]*)(")')
# A direct feed's enclosure is the publisher's own URL, never one of ours.
_DIRECT_ATTRIBUTE_LINK = re.compile(
    r'(<(?:podcast:transcript|podcast:chapters) url="|<itunes:image href=")([^"]*)(")')
_ELEMENT_LINK = re.compile(r'(<(?:url|link)>)([^<]*)(</(?:url|link)>)')
# The channel image link the renderer writes, the only element link that carries a feed key.
IMAGE_URL_LINK = re.compile(r'(<image>\s*<url>)([^<]*)(</url>)')
# A channel or image <link>, the only element that holds the feed's own address without a key.
LINK_ELEMENT = re.compile(r'(<link>)([^<]*)(</link>)')


class RemoteAddress(NamedTuple):
    server_url: str
    route_token: str
    slug_key: str

    @property
    def base(self) -> str:
        return remote_base(self.server_url, self.route_token)


def remote_base(server_url: str, route_token: str) -> str:
    """The address that replaces the instance's local base for relayed requests."""
    return f"{server_url.rstrip('/')}/r/{route_token}"


def remote_slug(slug_key: str, slug: str, endpoint: str | None = None) -> str:
    """The slug as it appears in a remote path; the Recents feed and its cover keep their fixed path."""
    if slug == RECENTS_PATH and (endpoint is None or endpoint in RECENTS_ENDPOINTS):
        return RECENTS_PATH
    return slug_hash(slug_key, slug)


def remote_feed_url(address: RemoteAddress, slug: str, key: str | None = None) -> str:
    url = f'{address.base}/{remote_slug(address.slug_key, slug, "serve_rss")}'
    return f'{url}?key={key}' if key else url


class CulvertState(NamedTuple):
    """Whether Culvert is on and usable, read once; every consumer derives its answer from this."""
    enabled: bool
    identity: IdentityResult | None  # None while off, unless the caller asked for it
    server_url: str
    url_valid: bool

    @property
    def address(self) -> RemoteAddress | None:
        """The address when Culvert is on with a readable identity and a valid server URL."""
        if not (self.enabled and self.url_valid and self.identity is not None
                and self.identity.state is IdentityState.OK):
            return None
        return RemoteAddress(self.server_url, self.identity.identity.route_token, self.identity.identity.slug_key)


def culvert_state(db, rows=None, *, identity_when_off=False) -> CulvertState:
    """Read the on switch, server URL and identity (decrypted only when on or identity_when_off); rows is a SettingRows."""
    source = rows if rows is not None else SettingRows(db.settings_with_prefix('culvert_'))
    enabled = culvert_enabled(source)
    url = culvert_server_url(source)
    identity = load_identity(db, source) if (enabled or identity_when_off) else None
    return CulvertState(enabled, identity, url, valid_server_url(url))


def build_remote_address(db) -> RemoteAddress | None:
    """The address when Culvert is on and its identity is complete and readable; None otherwise."""
    return culvert_state(db).address


def remote_address(db) -> RemoteAddress | None:
    """build_remote_address, read once per request so the settings and secrets are not decrypted per feed."""
    if not has_request_context():
        return build_remote_address(db)
    if _MEMO not in g:
        setattr(g, _MEMO, build_remote_address(db))
    return getattr(g, _MEMO)


def forget_remote_address() -> None:
    """Drop the per-request memo after a write so the same request reads the new state."""
    if has_request_context():
        g.pop(_MEMO, None)


def culvert_active(db) -> bool:
    """True only when Culvert is enabled and its identity is usable."""
    return remote_address(db) is not None


def remote_feed_url_for(db, slug: str, key: str | None = None) -> str | None:
    """The remote feed URL, or None when Culvert is not active."""
    address = remote_address(db)
    return remote_feed_url(address, slug, key) if address else None


def to_remote(url: str, local_base: str, address: RemoteAddress, adapter=None) -> str:
    """The remote form of a local feed link or root-relative path matching a feed route; anything else is unchanged."""
    base = local_base.rstrip('/')
    if url.startswith(base + '/'):
        rest = url[len(base):]
    elif url.startswith('/') and not url.startswith('//'):
        rest = url
    else:
        return url
    path, sep, query = rest.partition('?')
    adapter = adapter or current_app.url_map.bind(_HOST)
    try:
        rule, args = adapter.match(unquote(path), method='GET', return_rule=True)
    except HTTPException:
        return url
    if rule.endpoint not in allowed_endpoints():
        return url
    if SLUG_ARGUMENT not in rule.arguments:
        return url
    hashed = remote_slug(address.slug_key, args[SLUG_ARGUMENT], rule.endpoint)
    built = rule.build({**args, SLUG_ARGUMENT: hashed}, append_unknown=False)
    if not built:
        return url
    path = built[1]
    return f'{address.base}{path}{sep}{query}'


def _split_inert(rss: str) -> list[str]:
    """Markup and inert sections in turn, markup first; one pass, so a hostile feed cannot make it quadratic."""
    parts, start, pos = [], 0, 0
    nearest = {opener: rss.find(opener) for opener, _ in _INERT_MARKS}  # -1 once an opener can no longer match
    while True:
        for opener in nearest:  # search again only when the known position fell inside a consumed section
            if -1 < nearest[opener] < pos:
                nearest[opener] = rss.find(opener, pos)
        found = [(nearest[opener], opener, closer) for opener, closer in _INERT_MARKS if nearest[opener] != -1]
        if not found:
            break
        at, opener, closer = min(found)
        end = rss.find(closer, at + len(opener))
        if end == -1:  # no closer from here on, so none for any later opener of this kind
            nearest[opener] = -1
            continue
        end += len(closer)
        parts += [rss[start:at], rss[at:end]]
        start = pos = end
    parts.append(rss[start:])
    return parts


def map_feed_links(rss: str, change, element_link=_ELEMENT_LINK, attribute_link=_ATTRIBUTE_LINK, direct=False) -> str:
    """Apply change(url) to each link the renderer writes, outside CDATA sections and comments; nothing else is touched.

    direct: a direct feed's enclosures are publisher data and are skipped.
    """
    if direct and attribute_link is _ATTRIBUTE_LINK:
        attribute_link = _DIRECT_ATTRIBUTE_LINK
    def link(match):
        return match.group(1) + change(match.group(2)) + match.group(3)

    parts = _split_inert(rss)
    for index in range(0, len(parts), 2):  # odd entries are the inert sections
        text = attribute_link.sub(link, parts[index]) if attribute_link else parts[index]
        parts[index] = element_link.sub(link, text)
    return ''.join(parts)


def rewrite_feed_links(rss: str, local_base: str, address: RemoteAddress, url_map=None, direct: bool = False) -> str:
    """Point a served feed's links to this instance at the remote address; the cached copy is never touched."""
    adapter = functools.cache(lambda: (url_map or current_app.url_map).bind(_HOST))  # bound once, and only if a link needs it
    return map_feed_links(rss, lambda url: to_remote(url, local_base, address, adapter()), direct=direct)
