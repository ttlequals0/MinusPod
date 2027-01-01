"""Validation of the address list that clients use to reach this server."""
import ipaddress
from urllib.parse import urlsplit

from utils.url import URL_INVALID, normalize_host, url_structure_problem
from utils.validation import is_public_ip_for_lockout

MAX_ADDRESS_LENGTH = 2048
_PROBLEMS = {'credentials': 'must not contain credentials', 'query': 'must not contain a query or fragment',
             'no_host': 'must include a host'}


def _plain_http_allowed(host: str) -> bool:
    """Loopback, private, link-local, CGNAT and mesh ranges by IP literal; a name only under .local or with no dot."""
    host = normalize_host(host)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return host.endswith('.local') or '.' not in host
    if ip.is_loopback:  # ::1 sits inside Python's reserved ::/8
        return True
    if ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return False
    return not is_public_ip_for_lockout(host)


def normalize_address(value) -> tuple[str | None, str | None]:
    """(clean address, None) or (None, reason): an absolute http or https URL, and https unless the host is private."""
    if not isinstance(value, str) or not value.strip():
        return None, 'must be a non-empty string'
    url = value.strip()
    if len(url) > MAX_ADDRESS_LENGTH or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return None, 'must be a URL without whitespace or control characters'
    parts, problem = url_structure_problem(url)
    if problem == URL_INVALID or parts.scheme.lower() not in ('http', 'https'):
        return None, 'must be an absolute http or https URL'
    if problem:
        return None, _PROBLEMS[problem]
    if parts.scheme.lower() == 'http' and not _plain_http_allowed(parts.hostname):
        return None, 'must use https unless the host is on a loopback, private, link-local, or mesh VPN address, or is a .local or single-label name'
    return urlsplit(url).geturl().rstrip('/'), None


def normalize_addresses(value) -> tuple[list[str] | None, str | None]:
    """(clean list without duplicates, None) or (None, error message)."""
    if not isinstance(value, list):
        return None, 'addresses must be an array of URLs'
    clean: list[str] = []
    for entry in value:
        address, problem = normalize_address(entry)
        if problem:
            return None, f'addresses: {problem}'
        if address not in clean:
            clean.append(address)
    return clean, None
