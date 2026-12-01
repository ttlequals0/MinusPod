"""Ad platform detection from URL hosts only: the feed URL and the enclosure URLs."""
import re
from urllib.parse import unquote, urlsplit

from utils.url import host_matches, normalize_host

_ENCLOSURE_URL_RE = re.compile(r'<enclosure\b[^>]*?\burl\s*=\s*["\']([^"\']+)["\']', re.I)
MAX_ENCLOSURES = 200
# A host-shaped path segment: dotted labels ending in a letters-only or xn-- label, optional port. Longer exotic labels are out of scope.
_HOST_SEGMENT_RE = re.compile(r'^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+(?:[a-z]{2,24}|xn--[a-z0-9-]{1,59})(?::\d{1,5})?$')
_AUDIO_EXTENSIONS = frozenset({'wav', 'aac', 'ogg', 'flac', 'opus', 'mpeg', 'mpga'})


def enclosure_urls(feed_content: str | None) -> list[str]:
    """Enclosure URLs of a feed document, in order, capped."""
    if not feed_content:
        return []
    return [m.group(1).strip() for _, m in zip(range(MAX_ENCLOSURES), _ENCLOSURE_URL_RE.finditer(feed_content))]  # noqa: B905


def _signature_matches(signature: str, host: str, host_path: str) -> bool:
    if '/' in signature:
        return host_path.startswith(signature)
    return host_matches(host, signature)


def _match(platforms, host: str, host_path: str) -> str | None:
    for platform, signatures in platforms:
        if any(_signature_matches(sig.lower(), host, host_path) for sig in signatures):
            return platform
    return None


def _chain_candidates(url: str) -> list[tuple[str, str]]:
    """(host, host plus path) for the URL host and each later path segment that looks like a host, in order.

    Tracking prefixes carry the real URL in the path, with or without a scheme and percent-encoded; the query is ignored.
    """
    parts = urlsplit((url or '').strip())
    host = normalize_host(parts.hostname or '')
    if not host:
        return []
    path = unquote(parts.path).lower()
    candidates = [(host, host + path)]
    segments = [seg.split('?')[0].split('#')[0] for seg in path.split('/')]
    for i, seg in enumerate(segments):
        if not _HOST_SEGMENT_RE.match(seg) or seg.rsplit(':', 1)[0].rsplit('.', 1)[-1] in _AUDIO_EXTENSIONS:
            continue
        candidates.append((normalize_host(seg.rsplit(':', 1)[0] if ':' in seg else seg), '/'.join(segments[i:])))
    return candidates


def platform_for_urls(urls, platforms, enclosures=()) -> str | None:
    """The platform id a feed URL host names, else the one an enclosure URL names.

    `platforms` is (id, signatures) in match order; earlier URLs and platforms win. Only the URL host counts for `urls`.
    An enclosure whose own host is a platform is that platform's. Otherwise the host is a tracker or unknown, so every
    host-shaped path segment is a candidate and the last match wins, since the innermost URL serves the audio.
    Query strings, fragments and text never count.
    """
    for url in urls:
        try:
            parts = urlsplit((url or '').strip())
            host = normalize_host(parts.hostname or '')
        except ValueError:
            continue
        if host and (found := _match(platforms, host, host + parts.path.lower())):
            return found
    for url in enclosures:
        try:
            candidates = _chain_candidates(url)
        except ValueError:
            continue
        if not candidates:
            continue
        own = _match(platforms, *candidates[0])
        if own:
            return own
        found = [m for host, host_path in candidates[1:] if (m := _match(platforms, host, host_path))]
        if found:
            return found[-1]
    return None
