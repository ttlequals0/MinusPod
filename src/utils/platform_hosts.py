"""Ad platform detection from URL hosts only: the feed URL and the enclosure URLs."""
import re
from urllib.parse import urlsplit

from utils.url import normalize_host

_ENCLOSURE_URL_RE = re.compile(r'<enclosure\b[^>]*?\burl\s*=\s*["\']([^"\']+)["\']', re.I)
MAX_ENCLOSURES = 200


def enclosure_urls(feed_content: str | None) -> list[str]:
    """Enclosure URLs of a feed document, in order, capped."""
    if not feed_content:
        return []
    return [m.group(1).strip() for _, m in zip(range(MAX_ENCLOSURES), _ENCLOSURE_URL_RE.finditer(feed_content))]  # noqa: B905


def _signature_matches(signature: str, host: str, host_path: str) -> bool:
    if '/' in signature:
        return host_path.startswith(signature)
    return host == signature or host.endswith('.' + signature)


def platform_for_urls(urls, platforms) -> str | None:
    """First platform id whose signature names the host of a URL; earlier URLs and platforms win.

    `platforms` is (id, signatures) in match order. Query strings, fragments and text elsewhere never count.
    """
    for url in urls:
        try:
            parts = urlsplit((url or '').strip())
            host = normalize_host(parts.hostname or '')
        except ValueError:
            continue
        if not host:
            continue
        host_path = host + parts.path.lower()
        for platform, signatures in platforms:
            if any(_signature_matches(sig.lower(), host, host_path) for sig in signatures):
                return platform
    return None
