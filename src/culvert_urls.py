"""Culvert remote addresses: the relay base, hashed slugs, and the mapping of local feed links to them."""
import re
from typing import NamedTuple
from urllib.parse import unquote

from flask import current_app, g, has_request_context
from werkzeug.exceptions import HTTPException

from config import valid_server_url
from culvert_dispatch import RECENTS_ENDPOINTS, SLUG_ARGUMENT, UNHASHED_ENDPOINTS
from culvert_identity import IdentityState, load_identity
from culvert_slug import RECENTS_PATH, slug_hash
from utils.culvert_defaults import CULVERT_DEFAULT_SERVER_URL

_MEMO = 'culvert_remote_address'
_HOST = 'culvert.invalid'
# The text of a feed that is not markup to rewrite: CDATA sections and comments.
_INERT = re.compile(r'(<!\[CDATA\[.*?\]\]>|<!--.*?-->)', re.DOTALL)
# The only places a feed carries a link to this instance.
_ATTRIBUTE_LINK = re.compile(
    r'(<(?:enclosure|podcast:transcript|podcast:chapters) url="|<itunes:image href=")([^"]*)(")')
_ELEMENT_LINK = re.compile(r'(<(?:url|link)>)([^<]*)(</(?:url|link)>)')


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


def build_remote_address(db) -> RemoteAddress | None:
    """The address when Culvert is on and its identity is complete and readable; None otherwise."""
    if not db.get_setting_bool('culvert_enabled', False):
        return None
    result = load_identity(db)
    if result.state is not IdentityState.OK:
        return None
    server_url = db.get_setting('culvert_server_url') or CULVERT_DEFAULT_SERVER_URL
    if not valid_server_url(server_url):
        return None
    return RemoteAddress(server_url, result.identity.route_token, result.identity.slug_key)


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


def _allowed_endpoints():
    from main_app.routes import FEED_LISTENER_ENDPOINTS  # deferred: routes imports this module
    return FEED_LISTENER_ENDPOINTS


def to_remote(url: str, local_base: str, address: RemoteAddress, url_map=None) -> str:
    """The remote form of a local feed link or root-relative path; anything else is returned unchanged.

    The path is matched against the feed routes, so only a real route is rewritten.
    """
    base = local_base.rstrip('/')
    if url.startswith(base + '/'):
        rest = url[len(base):]
    elif url.startswith('/') and not url.startswith('//'):
        rest = url
    else:
        return url
    path, sep, query = rest.partition('?')
    url_map = url_map or current_app.url_map
    try:
        rule, args = url_map.bind(_HOST).match(unquote(path), method='GET', return_rule=True)
    except HTTPException:
        return url
    if rule.endpoint not in _allowed_endpoints():
        return url
    if SLUG_ARGUMENT in rule.arguments:
        hashed = remote_slug(address.slug_key, args[SLUG_ARGUMENT], rule.endpoint)
        built = rule.build({**args, SLUG_ARGUMENT: hashed}, append_unknown=False)
        if not built:
            return url
        path = built[1]
    elif rule.endpoint not in UNHASHED_ENDPOINTS:
        return url
    return f'{address.base}{path}{sep}{query}'


def rewrite_feed_links(rss: str, local_base: str, address: RemoteAddress, url_map=None) -> str:
    """Point a served feed's links to this instance at the remote address; the cached copy is never touched."""
    def link(match):
        return match.group(1) + to_remote(match.group(2), local_base, address, url_map) + match.group(3)

    parts = _INERT.split(rss)
    for index in range(0, len(parts), 2):  # odd entries are the inert sections
        parts[index] = _ELEMENT_LINK.sub(link, _ATTRIBUTE_LINK.sub(link, parts[index]))
    return ''.join(parts)
