"""The source show's podcast:guid: declared by the upstream feed, else derived from its canonical URL.

Pure helpers. A private or paid feed never gets one, so it cannot be identified outside this instance.
"""
import ipaddress
import re
import uuid
from urllib.parse import parse_qsl, unquote, urlsplit, urlunsplit

from utils.feed_guid import compute_feed_guid
from utils.url import get_private_feed_hosts, host_matches, normalize_host

STATUS_DECLARED = 'declared'
STATUS_DERIVED = 'derived'
STATUS_PRIVATE = 'private'
STATUS_SELF = 'self'

_PERMANENT_REDIRECTS = (301, 308)
# The generator this app writes is exactly "MinusPod"; the pattern also takes a version suffix or a spaced spelling.
_MINUSPOD_GENERATOR_RE = re.compile(r'minus\s*pod\b', re.I)
_DECLARED_RE = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
# A query parameter named like a credential, anywhere in the name.
_SECRET_PARAM_RE = re.compile(
    r'key|token|auth|secret|sig|pass|pwd|cred|session|sess|jwt|bearer|hmac|access|subscriber|member|'
    r'private|user|login|code|hash|sid|uid', re.I)
_OPAQUE_VALUE_RE = re.compile(r'^[A-Za-z0-9_~.%+=-]{24,}$')
_OPAQUE_SEGMENT_RE = re.compile(r'^[A-Za-z0-9_~=]{20,}$')
_MIXED_TOKEN_RE = re.compile(r'^[A-Za-z0-9_~=]{8,}$')
_UUID_SEGMENT_RE = re.compile(r'^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$', re.I)
_PRIVATE_HOST_RE = re.compile(
    r'patreon|supercast|memberful|supportingcast|supporting-cast|glow\.fm|steadyhq|steady\.fm|'
    r'memberspace|substack|(^|[.-])(private|premium|members?|subscribers?|paid|paywall|access|plus)([.-]|$)', re.I)
_PRIVATE_SUFFIXES = ('.local', '.lan', '.internal', '.home.arpa', '.ts.net', '.onion', '.localhost')
_NUMERIC_TLD_RE = re.compile(r'^(0x[0-9a-f]+|\d+)$', re.I)
_UUID = r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}'
# Public feed hosts that put a show id in the path and are not in the ad platform signatures.
# feeds.redcircle.com serves https://feeds.redcircle.com/<uuid> for a public show's feed.
PUBLIC_FEED_HOSTS = ('feeds.redcircle.com',)
# The one path shape on which a host's show id is public; a host not listed here has no exemption.
_PUBLIC_PATH_SHAPES = {
    'acast.com': re.compile(r'^/public/shows/[A-Za-z0-9_-]+/?$'),
    'redcircle.com': re.compile(rf'^/{_UUID}/?$', re.I),
    'omnycontent.com': re.compile(rf'^/d/playlist/{_UUID}/{_UUID}/{_UUID}/podcast\.rss$', re.I),
    'omny.fm': re.compile(rf'^/d/playlist/{_UUID}/{_UUID}/{_UUID}/podcast\.rss$', re.I),
    'anchor.fm': re.compile(r'^/s/[0-9a-f]{6,12}/podcast/rss$', re.I),
    'megaphone.fm': re.compile(r'^/[A-Za-z0-9]{6,19}/?$'),
    'simplecast.com': re.compile(r'^/[A-Za-z0-9_-]{6,19}/?$'),
}
_PRIVATE_PATH_WORDS = frozenset({'private', 'premium', 'member', 'members', 'subscriber',
                                 'subscribers', 'paid', 'paywall', 'secret', 'token', 'auth'})
_DEFAULT_PORTS = {'http': 80, 'https': 443}


def permanent_redirect_target(url: str, history: list, final_url: str) -> str:
    """The URL after the leading run of 301/308 hops; the first other hop ends it.

    `history` is the redirect responses in order (requests' Response.history), `final_url` where the chain ended.
    """
    current = url
    targets = [h.url for h in history[1:]] + [final_url]
    for hop, target in zip(history, targets):  # noqa: B905
        if hop.status_code not in _PERMANENT_REDIRECTS:
            break
        current = target
    return current


def _on_public_host(host: str, public_hosts) -> bool:
    return any(host_matches(host, h) for h in (*PUBLIC_FEED_HOSTS, *public_hosts))


def _public_shape(host: str, path: str, public_hosts) -> bool:
    """True when a listed public host serves this path in the shape of its known public feeds."""
    if not _on_public_host(host, public_hosts):
        return False
    return any(host_matches(host, family) and shape.match(path) for family, shape in _PUBLIC_PATH_SHAPES.items())


def _mixed(token: str) -> bool:
    return any(c.isdigit() for c in token) and any(c.isalpha() for c in token)


def _token_like(token: str) -> bool:
    """A long mix of letters and digits, or any run of 20+ characters with both, reads as an id or a secret."""
    return bool(_MIXED_TOKEN_RE.match(token)) and _mixed(token)


def _chunks(text: str):
    return [c for c in re.split(r'[-.]', text) if c]


def _decoded_path(path: str) -> str:
    for _ in range(3):
        decoded = unquote(path)
        if decoded == path:
            break
        path = decoded
    return path


def _ip_reason(host: str) -> str | None:
    try:
        ipaddress.ip_address(host)
        return 'ip address host'
    except ValueError:
        pass
    return 'ip address host' if _NUMERIC_TLD_RE.match(host.rsplit('.', 1)[-1]) else None


def private_reason(url: str | None, *, blocked: bool = False, public_hosts=()) -> str | None:
    """Why a feed URL (or feed) is treated as private, or None. Anything doubtful counts as private.

    `public_hosts` are ad platform signature hosts; a URL on one skips the id rules only when its path
    has that host's known public feed shape.
    """
    if blocked:
        return 'itunes:block'
    if not url or not isinstance(url, str):
        return 'no url'
    try:
        parts = urlsplit(url.strip())
        host = normalize_host(parts.hostname or '')
        port = parts.port
    except ValueError:
        return 'unparseable url'
    if parts.scheme not in ('http', 'https') or not host:
        return 'not an http url'
    if parts.username or parts.password:
        return 'credentials in url'
    if port is not None and port != _DEFAULT_PORTS[parts.scheme]:
        return 'non-default port'
    if parts.fragment:
        return 'fragment in url'
    if '.' not in host or host in get_private_feed_hosts().hostnames or host.endswith(_PRIVATE_SUFFIXES):
        return 'non-public host'
    if _ip_reason(host):
        return 'ip address host'
    if _PRIVATE_HOST_RE.search(host):
        return 'member or private host'
    path = _decoded_path(parts.path)
    shape_ok = _public_shape(host, path, public_hosts)
    if not shape_ok and not _on_public_host(host, public_hosts) and any(
            _token_like(chunk) for label in host.split('.')[:-2] for chunk in label.split('-')):
        return 'token-like host'
    for name, value in parse_qsl(parts.query, keep_blank_values=True):
        if (_SECRET_PARAM_RE.search(name) or _OPAQUE_VALUE_RE.match(value)
                or (len(name) <= 2 and value) or _token_like(value)):
            return 'credential-like query'
    if parts.query and not parse_qsl(parts.query, keep_blank_values=True):
        return 'credential-like query'
    if ';' in path:
        return 'path parameter'
    for segment in path.split('/'):
        stem = segment.split('.')[0]
        if stem.lower() in _PRIVATE_PATH_WORDS:
            return 'member or private path'
        if not shape_ok and (_UUID_SEGMENT_RE.match(stem) or _OPAQUE_SEGMENT_RE.match(stem) and _mixed(stem)
                             or any(_token_like(chunk) for chunk in re.split(r'[-]', stem))):
            return 'token-like path'
    return None


def listed_public_hosts(db) -> list:
    """The host signatures of the ad platforms whose feed addresses are known to be public."""
    return [sig for _, sigs in db.get_ad_scope_signatures('platforms') for sig in sigs]


def address_is_public(podcast: dict, public_hosts: list) -> bool:
    """Whether the publisher address may be shown: no status that says otherwise, and the current address passes the private check."""
    status = podcast.get('source_guid_status')
    if status and status not in (STATUS_DECLARED, STATUS_DERIVED):
        return False
    return private_reason(podcast.get('source_url'), public_hosts=public_hosts) is None


def _normalized(url: str) -> str:
    """The URL with a lowercase host and no explicit default port, so spelling variants derive one guid."""
    parts = urlsplit(url)
    host = normalize_host(parts.hostname or '')
    port = parts.port
    netloc = host if port is None or port == _DEFAULT_PORTS.get(parts.scheme) else f'{host}:{port}'
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, ''))


def derived_guid(url: str | None) -> str | None:
    """The guid derived from a feed address, for a feed that has no shareable source guid."""
    return compute_feed_guid(_normalized(url)) if url else None


def show_key(podcast: dict) -> str | None:
    """The source guid, else the one derived from the feed address as for a private feed."""
    return podcast.get('source_guid') or derived_guid(podcast.get('source_url'))


def declared_guid(raw: str | None) -> str | None:
    """A declared podcast:guid trimmed and lowercased when it is a valid, non-nil UUID."""
    value = (raw or '').strip().lower()
    if not _DECLARED_RE.match(value) or uuid.UUID(value).int == 0:
        return None
    return value


def resolve_source_guid(feed_url: str, *, permanent_url: str | None = None, moved_url: str | None = None,
                        declared: str | None = None, blocked: bool = False,
                        served_guid: str | None = None, public_hosts=(),
                        generator: str | None = None) -> tuple[str | None, str]:
    """(guid, status). Status is declared or derived with a guid, else private or self with None.

    A feed generated by MinusPod is self. Every URL involved, redirects and moved-feed notice included, must pass the private check.
    """
    canonical = (permanent_url or feed_url or '').strip()
    candidates = [feed_url, canonical]
    if moved_url and moved_url.strip():
        canonical = moved_url.strip()
        candidates.append(canonical)
    if any(private_reason(u, blocked=blocked, public_hosts=public_hosts) for u in candidates):
        return None, STATUS_PRIVATE
    if generator and _MINUSPOD_GENERATOR_RE.search(generator):
        return None, STATUS_SELF
    guid = declared_guid(declared)
    status = STATUS_DECLARED
    if guid is None:
        guid, status = compute_feed_guid(_normalized(canonical)), STATUS_DERIVED
    if not guid or guid == served_guid:
        return None, STATUS_SELF
    return guid, status


def device_feed_identity(feed_url: str, resolved_status: str) -> tuple[str | None, str]:
    """(stored guid, status) of a feed a device added: the key of its own address when the resolver judged it shareable, else no key and the resolver's status."""
    if resolved_status in (STATUS_DECLARED, STATUS_DERIVED):
        return derived_guid(feed_url), STATUS_DERIVED
    return None, resolved_status
