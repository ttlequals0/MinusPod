"""Passthrough of upstream feed elements MinusPod does not generate or rewrite (#1257)."""
import hashlib
import json
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

from defusedxml.ElementTree import fromstring as _safe_fromstring
from feedparser.sanitizer import _sanitize_html as _feedparser_sanitize

ITUNES_NS = "http://www.itunes.com/dtds/podcast-1.0.dtd"
CONTENT_NS = "http://purl.org/rss/1.0/modules/content/"
PODCAST_NS_CANONICAL = "https://podcastindex.org/namespace/1.0"
PODCAST_NS_URIS = (
    PODCAST_NS_CANONICAL,
    "http://podcastindex.org/namespace/1.0",
    "https://github.com/Podcastindex-org/podcast-namespace/blob/main/docs/1.0.md",
    "http://github.com/Podcastindex-org/podcast-namespace/blob/main/docs/1.0.md",
    "https://github.com/Podcastindex-org/podcast-namespace/blob/master/docs/1.0.md",
    "http://github.com/Podcastindex-org/podcast-namespace/blob/master/docs/1.0.md",
)
ATOM_NS = "http://www.w3.org/2005/Atom"
MEDIA_NS = "http://search.yahoo.com/mrss/"
PSC_NS = "http://podlove.org/simple-chapters"
_XML_NS = "http://www.w3.org/XML/1998/namespace"

# Serialized passthrough block per item; a larger block is dropped whole.
ITEM_EXTRAS_MAX_BYTES = 64 * 1024
_MAX_DEPTH = 16
# Guard on the stored JSON before parsing it; the block itself is held to ITEM_EXTRAS_MAX_BYTES.
_MAX_STORED_CHARS = 8 * ITEM_EXTRAS_MAX_BYTES
# XML 1.0 (5th ed.) NameStartChar and NameChar, without the colon an NCName excludes.
_NAME_START = ('A-Z_a-z\u00C0-\u00D6\u00D8-\u00F6\u00F8-\u02FF\u0370-\u037D\u037F-\u1FFF\u200C-\u200D'
               '\u2070-\u218F\u2C00-\u2FEF\u3001-\uD7FF\uF900-\uFDCF\uFDF0-\uFFFD\U00010000-\U000EFFFF')
_NAME_CHAR = _NAME_START + '\\-.0-9\u00B7\u0300-\u036F\u203F-\u2040'
_NCNAME = re.compile(f'[{_NAME_START}][{_NAME_CHAR}]*')


def is_ncname(name) -> bool:
    return isinstance(name, str) and _NCNAME.fullmatch(name) is not None


def sanitize_feed_html(html: str) -> str:
    """Strip scripts and event handlers from publisher markup."""
    if not html:
        return ''
    try:
        return _feedparser_sanitize(html, 'utf-8', 'text/html')
    except Exception:  # noqa: BLE001 - a sanitizer edge case must not drop the whole text
        return html


def fold_uri(uri) -> str:
    """Namespace URI trimmed, lower-cased, https folded to http and the trailing slash or hash dropped."""
    value = (uri or '').strip().lower().rstrip('/#')
    return 'http://' + value[8:] if value.startswith('https://') else value


# Folded URI -> (canonical URI, preferred prefix) for namespaces MinusPod knows; variants are re-emitted canonical.
_KNOWN = {fold_uri(u): (u, p) for u, p in (
    (ITUNES_NS, 'itunes'), (CONTENT_NS, 'content'),
    (ATOM_NS, 'atom'), (MEDIA_NS, 'media'), (PSC_NS, 'psc'),
    ('http://purl.org/dc/elements/1.1/', 'dc'),
    ('http://purl.org/rss/1.0/modules/syndication/', 'sy'),
    ('http://www.google.com/schemas/play-podcasts/1.0', 'googleplay'),
)}
_KNOWN.update({fold_uri(u): (PODCAST_NS_CANONICAL, 'podcast') for u in PODCAST_NS_URIS})

# Namespaces whose elements or attributes can run script or load resources in a browser that opens the
# feed (same origin as the web UI). They are dropped with their whole subtree, in any form of the URI.
DENIED_NAMESPACES = frozenset(fold_uri(u) for u in (
    'http://www.w3.org/1999/xhtml', 'http://www.w3.org/2000/svg', 'http://www.w3.org/1998/Math/MathML',
    'http://www.w3.org/1999/xlink', 'http://www.w3.org/1999/XSL/Transform', 'http://www.w3.org/2001/XInclude',
    'http://www.w3.org/2001/xml-events', 'http://www.w3.org/ns/xbl', 'http://www.mozilla.org/xbl',
    'http://www.mozilla.org/keymaster/gatekeeper/there.is.only.xul', 'http://www.w3.org/2002/06/xhtml2',
    'http://www.w3.org/ns/smil', 'http://www.w3.org/2001/SMIL20/Language',
))

# Declared on the served root; never re-declared per block.
_ROOT_PREFIXES = {ITUNES_NS: 'itunes', CONTENT_NS: 'content', PODCAST_NS_CANONICAL: 'podcast'}
_WELL_KNOWN_PREFIXES = {u: p for u, p in _KNOWN.values() if u not in _ROOT_PREFIXES and p != 'podcast'}
_RESERVED_PREFIXES = frozenset({'itunes', 'content', 'podcast', 'xml', 'xmlns', *_WELL_KNOWN_PREFIXES.values()})
_XMLNS_DECL = re.compile(r'xmlns:([A-Za-z_][\w.\-]*)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')


def canonical_uri(uri) -> str:
    """The canonical form of a well-known namespace URI, else the URI trimmed."""
    uri = (uri or '').strip()
    return _KNOWN.get(fold_uri(uri), (uri,))[0]


def split_tag(tag) -> tuple[str, str]:
    """(canonical namespace URI, local name); URI is '' when unnamespaced."""
    if tag.startswith('{'):
        uri, local = tag[1:].split('}', 1)
        return canonical_uri(uri), local
    return '', tag


def key(uri: str, local: str) -> tuple[str, str]:
    """Comparison key: well-known namespaces and `cloud` ignore local-name case, the rest of RSS does not."""
    if fold_uri(uri) in _KNOWN:
        return uri, local.lower()
    return uri, ('cloud' if local.lower() == 'cloud' else local)


def element_key(elem) -> tuple[str, str]:
    return key(*split_tag(elem.tag))


# Never passed through, at item or channel level: each points at the original (ad-carrying)
# audio, or carries timestamps and hashes that are wrong after cuts. podcast:guid is minted here.
STRIPPED_ELEMENTS = frozenset(key(u, l) for u, l in {
    (PODCAST_NS_CANONICAL, 'alternateEnclosure'), (PODCAST_NS_CANONICAL, 'soundbite'),
    (PODCAST_NS_CANONICAL, 'liveItem'), (PODCAST_NS_CANONICAL, 'source'),
    (PODCAST_NS_CANONICAL, 'integrity'), (PODCAST_NS_CANONICAL, 'podping'),
    (PODCAST_NS_CANONICAL, 'guid'),
    (PSC_NS, 'chapters'), (MEDIA_NS, 'content'), (MEDIA_NS, 'group'),
})
# podcast:txt purposes never forwarded: ownership tokens bound to the original publisher, and the
# ai-content flag MinusPod asserts itself.
TXT_STRIP_PURPOSES = frozenset({"verify", "applepodcastsverify", "ai-content"})
# atom:link rels that describe the upstream feed or audio rather than the served one.
_ATOM_STRIP_RELS = {
    'item': frozenset({'enclosure'}),
    'channel': frozenset({'enclosure', 'self', 'hub', 'next', 'prev', 'previous', 'first', 'last', 'current'}),
}
_URL_ATTRS = frozenset({'src', 'href', 'url', 'uri'})

ITEM_OWNED = frozenset(key(u, l) for u, l in {
    ('', 'title'), ('', 'description'), ('', 'link'), ('', 'guid'), ('', 'pubDate'), ('', 'enclosure'),
    (CONTENT_NS, 'encoded'),
    (ITUNES_NS, 'summary'), (ITUNES_NS, 'duration'), (ITUNES_NS, 'episode'),
    (ITUNES_NS, 'episodeType'), (ITUNES_NS, 'explicit'), (ITUNES_NS, 'image'),
    (PODCAST_NS_CANONICAL, 'transcript'), (PODCAST_NS_CANONICAL, 'chapters'),
})
# Channel children MinusPod emits itself; itunes:block is added by the caller when it overrides.
CHANNEL_OWNED = frozenset(key(u, l) for u, l in {
    ('', 'title'), ('', 'link'), ('', 'description'), ('', 'language'), ('', 'image'),
    ('', 'lastBuildDate'), ('', 'generator'), ('', 'item'),
    (ITUNES_NS, 'image'), (PODCAST_NS_CANONICAL, 'locked'),
    # rssCloud registers with the upstream host; itunes:new-feed-url would redirect subscribers.
    ('', 'cloud'), (ITUNES_NS, 'new-feed-url'),
})


def escape_xml(text) -> str:
    if not text:
        return ""
    return (text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            .replace('"', '&quot;').replace("'", '&apos;'))


class NamespaceRegistry:
    """Prefix assignment for passed-through namespaces; every non-root prefix used is declared on the root."""

    def __init__(self, feed_content=None):
        self.used: dict[str, str] = {}
        self._hints: dict[str, str] = {}
        if isinstance(feed_content, bytes):
            feed_content = feed_content.decode('utf-8', 'ignore')
        for prefix, double, single in _XMLNS_DECL.findall(feed_content or ''):
            self.hint(prefix, double or single)

    def hint(self, prefix: str, uri: str) -> None:
        """Remember the prefix a source used for a URI; it is only a preference and is vetted at use."""
        self._hints.setdefault(uri, prefix)

    def prefix(self, uri: str, seen: dict | None = None) -> str:
        if uri == _XML_NS:
            return 'xml'
        if uri in _ROOT_PREFIXES:
            return _ROOT_PREFIXES[uri]
        prefix = _WELL_KNOWN_PREFIXES.get(uri) or self._free_prefix(uri)
        self.used[prefix] = uri
        if seen is not None:
            seen[prefix] = uri
        return prefix

    def _free_prefix(self, uri: str) -> str:
        hint = self._hints.get(uri)
        if (hint and is_ncname(hint) and hint not in _RESERVED_PREFIXES
                and not hint.lower().startswith('xml') and self.used.get(hint, uri) == uri):
            return hint
        digest = hashlib.sha1(uri.encode('utf-8'), usedforsecurity=False).hexdigest()
        for length in (6, 10, 16, 40):
            candidate = 'x' + digest[:length]
            if self.used.get(candidate, uri) == uri:
                return candidate
        return 'x' + digest

    def root_attrs(self) -> str:
        return ''.join(f' xmlns:{p}="{escape_xml(u)}"' for p, u in sorted(self.used.items()))


_PCT = re.compile(r'%([0-9A-Fa-f]{2})')
_UNRESERVED = frozenset('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~')


def _normalize_pct(text: str) -> str:
    """Decode percent-encoded unreserved characters and upper-case the remaining escapes."""
    def fix(match):
        char = chr(int(match.group(1), 16))
        return char if char in _UNRESERVED else '%' + match.group(1).upper()
    return _PCT.sub(fix, text)


def normalize_url(value) -> str:
    """Comparable form of an absolute URL: http and https alike, default port, host dot and case, userinfo,
    fragment and percent-encoding case folded; the query stays significant. Non-URLs come back trimmed."""
    value = (value or '').strip()
    if value.startswith('//'):
        value = 'http:' + value
    try:
        parts = urlsplit(value)
        host, port = parts.hostname, parts.port
    except ValueError:
        return value
    if not parts.scheme or not host:
        return value
    scheme = parts.scheme.lower()
    host = host.lower().rstrip('.')
    if ':' in host:
        host = f'[{host}]'
    netloc = host if port is None or (scheme, port) in (('http', 80), ('https', 443)) else f'{host}:{port}'
    path = _normalize_pct(parts.path) or '/'
    query = f'?{_normalize_pct(parts.query)}' if parts.query else ''
    return f'http://{netloc}{path}{query}'


def _points_at(elem, urls) -> bool:
    for name, value in elem.attrib.items():
        if name.rsplit('}', 1)[-1].lower() in _URL_ATTRS and normalize_url(value) in urls:
            return True
    return bool(elem.text) and normalize_url(elem.text) in urls


def is_denied_namespace(uri) -> bool:
    return fold_uri(uri) in DENIED_NAMESPACES


def is_stripped(elem, level: str, enclosure_urls=()) -> bool:
    uri, local = split_tag(elem.tag)
    if element_key(elem) in STRIPPED_ELEMENTS:
        return True
    if level == 'channel' and local.lower() in ('item', 'entry'):
        return True
    if uri == PODCAST_NS_CANONICAL and local.lower() == 'txt' \
            and (elem.get('purpose') or '').strip().lower() in TXT_STRIP_PURPOSES:
        return True
    if uri == ATOM_NS and local.lower() == 'link':
        rels = set((elem.get('rel') or 'alternate').lower().split()) or {'alternate'}
        if rels & _ATOM_STRIP_RELS[level]:
            return True
    return bool(enclosure_urls) and _points_at(elem, enclosure_urls)


# Elements whose text apps may render as HTML; it gets the same sanitiser as descriptions.
HTML_BEARING = frozenset(key(u, l) for u, l in {
    (ITUNES_NS, 'subtitle'), (ITUNES_NS, 'summary'), (MEDIA_NS, 'description'),
    (CONTENT_NS, 'encoded'), (ATOM_NS, 'summary'), (ATOM_NS, 'content'),
})


def _too_deep(elem) -> bool:
    """True when the subtree nests past _MAX_DEPTH; walked without recursion."""
    level = [elem]
    for _ in range(_MAX_DEPTH):
        level = [child for node in level for child in node]
        if not level:
            return False
    return True


def _markup_text(elem) -> str:
    """Element text with its plain child elements as markup; namespaced and too-deep children are dropped."""
    parts = [elem.text or '']
    for child in elem:
        # ET.tostring recurses, so a deeply nested child would raise RecursionError.
        if isinstance(child.tag, str) and not child.tag.startswith('{') and not _too_deep(child):
            parts.append(ET.tostring(child, encoding='unicode'))
        else:
            parts.append(child.tail or '')
    return ''.join(parts)


def serialize_element(elem, registry: NamespaceRegistry, level: str, enclosure_urls=(),
                      seen: dict | None = None, _depth: int = 0) -> str:
    """Re-serialize a parsed element under registry prefixes, dropping denied, invalid and stripped nodes."""
    if _depth > _MAX_DEPTH or not isinstance(elem.tag, str):
        return ""
    uri, local = split_tag(elem.tag)
    if is_denied_namespace(uri) or not is_ncname(local) or is_stripped(elem, level, enclosure_urls):
        return ""

    name = f'{registry.prefix(uri, seen)}:{local}' if uri else local
    attrs = []
    names = set()
    for attr, value in elem.attrib.items():
        attr_uri, attr_local = split_tag(attr)
        if attr_uri and is_denied_namespace(attr_uri):
            continue
        if not is_ncname(attr_local) or (not attr_uri and attr_local.lower() == 'xmlns'):
            continue
        if (attr_uri, attr_local) in names:
            continue
        names.add((attr_uri, attr_local))
        qualified = f'{registry.prefix(attr_uri, seen)}:{attr_local}' if attr_uri else attr_local
        attrs.append(f' {qualified}="{escape_xml(value)}"')
    attr_str = ''.join(attrs)
    if element_key(elem) in HTML_BEARING:
        body = escape_xml(sanitize_feed_html(_markup_text(elem))) if (elem.text or len(elem)) else ''
        body = body if body.strip() else ''
        return f'<{name}{attr_str}>{body}</{name}>' if body else f'<{name}{attr_str} />'
    inner = []
    for child in elem:
        inner.append(serialize_element(child, registry, level, enclosure_urls, seen, _depth + 1))
        if (child.tail or '').strip():
            inner.append(escape_xml(child.tail))
    text = escape_xml(elem.text) if (elem.text or '').strip() else ''
    body = text + ''.join(inner)
    return f'<{name}{attr_str}>{body}</{name}>' if body else f'<{name}{attr_str} />'


def unwrap_core_namespace(channel):
    """Treat elements in the channel's own namespace as plain RSS (a default-namespaced feed), in place."""
    tag = getattr(channel, 'tag', '')
    if not (isinstance(tag, str) and tag.startswith('{')):
        return channel
    prefix = tag[:tag.index('}') + 1]
    for elem in channel.iter():
        if isinstance(elem.tag, str) and elem.tag.startswith(prefix):
            elem.tag = elem.tag[len(prefix):]
    return channel


def is_owned(elem, owned) -> bool:
    return isinstance(elem.tag, str) and element_key(elem) in owned


class ItemExtras:
    """A serialized item passthrough block and the prefixes it declares; oversized means dropped."""

    __slots__ = ('xml', 'namespaces', 'oversized')

    def __init__(self, xml: str = '', namespaces: dict | None = None, oversized: bool = False):
        self.xml = xml
        self.namespaces = namespaces or {}
        self.oversized = oversized

    def to_json(self) -> str | None:
        if not self.xml:
            return None
        return json.dumps({'x': self.xml, 'ns': self.namespaces}, separators=(',', ':'), ensure_ascii=False)


def url_set(urls) -> set:
    return {normalize_url(u) for u in urls if u and u.strip()}


def render_item_extras(elements, registry: NamespaceRegistry, enclosure_urls=()) -> ItemExtras:
    """Serialize an item's unowned child elements, in upstream order."""
    seen: dict = {}
    urls = url_set(enclosure_urls)
    xml = ''.join(serialize_element(e, registry, 'item', urls, seen) for e in elements or ())
    if len(xml.encode('utf-8')) > ITEM_EXTRAS_MAX_BYTES:
        return ItemExtras(oversized=True)
    return ItemExtras(xml, seen)


def parse_stored_item_extras(raw_json):
    """(wrapper element holding the stored items, declared prefixes) of a stored block; None when absent or malformed.

    Parsed with defusedxml, so a stored entity or DTD is refused and the block is dropped.
    """
    if not raw_json or len(raw_json) > _MAX_STORED_CHARS:
        return None
    try:
        data = json.loads(raw_json)
        xml, namespaces = data['x'], data['ns']
        if (not isinstance(xml, str) or not isinstance(namespaces, dict)
                or len(xml.encode('utf-8')) > ITEM_EXTRAS_MAX_BYTES):
            return None
        declared = ''.join(
            f' xmlns:{p}="{escape_xml(u)}"' for p, u in namespaces.items()
            if isinstance(p, str) and isinstance(u, str) and is_ncname(p)
            and p not in ('itunes', 'content', 'podcast') and not p.lower().startswith('xml'))
        wrapper = (f'<r xmlns:itunes="{ITUNES_NS}" xmlns:content="{CONTENT_NS}" '
                   f'xmlns:podcast="{PODCAST_NS_CANONICAL}"{declared}>{xml}</r>')
        return _safe_fromstring(wrapper.encode('utf-8')), namespaces
    except Exception:  # noqa: BLE001 - malformed or forbidden stored markup is just dropped
        return None


def stored_item_extras(raw_json, registry: NamespaceRegistry, enclosure_urls=()) -> str:
    """A stored block re-parsed and re-serialized under the current rules; '' when absent or malformed."""
    parsed = parse_stored_item_extras(raw_json)
    if parsed is None:
        return ''
    root, namespaces = parsed
    for p, u in namespaces.items():
        if isinstance(p, str) and isinstance(u, str):
            registry.hint(p, u)
    urls = url_set(enclosure_urls)
    return ''.join(serialize_element(child, registry, 'item', urls) for child in root)
