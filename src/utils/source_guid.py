"""The source show's podcast:guid: declared by the upstream feed, else derived from its canonical URL.

Pure helpers. A private or paid feed never gets one, so it cannot be identified outside this instance.
"""
import ipaddress
import re
import uuid
from urllib.parse import parse_qsl, urlsplit

from utils.feed_guid import compute_feed_guid
from utils.url import get_private_feed_hosts, normalize_host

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
_UUID_SEGMENT_RE = re.compile(r'^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$', re.I)
_PRIVATE_HOST_RE = re.compile(
    r'patreon|supercast|memberful|supportingcast|supporting-cast|glow\.fm|steadyhq|steady\.fm|'
    r'memberspace|substack|(^|[.-])(private|premium|members?|subscribers?|paid|paywall|access|plus)([.-]|$)', re.I)
# Public feed hosts that put a show id in the path and are not in the ad platform signatures.
# feeds.redcircle.com serves https://feeds.redcircle.com/<uuid> for a public show's feed.
PUBLIC_FEED_HOSTS = ('feeds.redcircle.com',)
_PRIVATE_PATH_WORDS = frozenset({'private', 'premium', 'member', 'members', 'subscriber',
                                 'subscribers', 'paid', 'paywall', 'secret', 'token', 'auth'})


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
    return any(host == h or host.endswith('.' + h) for h in (*PUBLIC_FEED_HOSTS, *public_hosts))


def private_reason(url: str | None, *, blocked: bool = False, public_hosts=()) -> str | None:
    """Why a feed URL (or feed) is treated as private, or None. Anything doubtful counts as private.

    `public_hosts` are host names (ad platform signatures) whose feeds carry a public show id in the
    path; a URL on one skips the token-like path rule only.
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
    if port is not None and port not in (80, 443):
        return 'non-default port'
    if '.' not in host or host in get_private_feed_hosts().hostnames:
        return 'non-public host'
    try:
        ipaddress.ip_address(host)
        return 'ip address host'
    except ValueError:
        pass
    if _PRIVATE_HOST_RE.search(host):
        return 'member or private host'
    for name, value in parse_qsl(parts.query, keep_blank_values=True):
        if _SECRET_PARAM_RE.search(name) or _OPAQUE_VALUE_RE.match(value):
            return 'credential-like query'
    if parts.query and not parse_qsl(parts.query, keep_blank_values=True):
        return 'credential-like query'
    id_in_path_ok = _on_public_host(host, public_hosts)
    for segment in parts.path.split('/'):
        stem = segment.split('.')[0]
        if stem.lower() in _PRIVATE_PATH_WORDS:
            return 'member or private path'
        if not id_in_path_ok and (_UUID_SEGMENT_RE.match(stem) or (
                _OPAQUE_SEGMENT_RE.match(stem) and any(c.isdigit() for c in stem)
                and any(c.isalpha() for c in stem))):
            return 'token-like path'
    return None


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

    A feed whose generator is MinusPod comes from another instance, whose guid is minted there: self.

    The canonical URL is the feed's URL after permanent redirects, then the feed's own moved-feed notice.
    Every URL involved must pass the private check, so a redirect cannot smuggle a token in.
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
        guid, status = compute_feed_guid(canonical), STATUS_DERIVED
    if not guid or guid == served_guid:
        return None, STATUS_SELF
    return guid, status
