"""Passthrough of upstream feed elements MinusPod does not generate or rewrite (#1257)."""
import hashlib
import json
import re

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

# Declared on the served root; never re-declared per block.
_ROOT_PREFIXES = {ITUNES_NS: 'itunes', CONTENT_NS: 'content', **{uri: 'podcast' for uri in PODCAST_NS_URIS}}
_WELL_KNOWN_PREFIXES = {
    ATOM_NS: 'atom', MEDIA_NS: 'media', PSC_NS: 'psc',
    'http://purl.org/dc/elements/1.1/': 'dc',
    'http://purl.org/rss/1.0/modules/syndication/': 'sy',
    'http://www.google.com/schemas/play-podcasts/1.0': 'googleplay',
}
_RESERVED_PREFIXES = frozenset({'itunes', 'content', 'podcast', *_WELL_KNOWN_PREFIXES.values()})
_XMLNS_DECL = re.compile(r'xmlns:([A-Za-z_][\w.\-]*)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')

# Never passed through, at item or channel level: each points at the original (ad-carrying)
# audio, or carries timestamps and hashes that are wrong after cuts. podcast:guid is minted here.
STRIPPED_ELEMENTS = frozenset({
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

ITEM_OWNED = frozenset({
    ('', 'title'), ('', 'description'), ('', 'link'), ('', 'guid'), ('', 'pubDate'), ('', 'enclosure'),
    (CONTENT_NS, 'encoded'),
    (ITUNES_NS, 'summary'), (ITUNES_NS, 'duration'), (ITUNES_NS, 'episode'),
    (ITUNES_NS, 'episodeType'), (ITUNES_NS, 'explicit'), (ITUNES_NS, 'image'),
    (PODCAST_NS_CANONICAL, 'transcript'), (PODCAST_NS_CANONICAL, 'chapters'),
})
# Channel children MinusPod emits itself; itunes:block is added by the caller when it overrides.
CHANNEL_OWNED = frozenset({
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


def split_tag(tag) -> tuple[str, str]:
    """(namespace URI with podcast variants folded to canonical, local name); URI is '' when unnamespaced."""
    if tag.startswith('{'):
        uri, local = tag[1:].split('}', 1)
        return (PODCAST_NS_CANONICAL if uri in PODCAST_NS_URIS else uri), local
    return '', tag


class NamespaceRegistry:
    """Prefix assignment for passed-through namespaces; every non-root prefix used is declared on the root."""

    def __init__(self, feed_content=None):
        self.used: dict[str, str] = {}
        self._hints: dict[str, str] = {}
        if isinstance(feed_content, bytes):
            feed_content = feed_content.decode('utf-8', 'ignore')
        for prefix, double, single in _XMLNS_DECL.findall(feed_content or ''):
            self._hints.setdefault(double or single, prefix)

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
        if (hint and hint not in _RESERVED_PREFIXES and not hint.lower().startswith('xml')
                and self.used.get(hint, uri) == uri):
            return hint
        return 'x' + hashlib.sha1(uri.encode('utf-8'), usedforsecurity=False).hexdigest()[:6]

    def adopt(self, namespaces: dict) -> bool:
        """Register a stored block's prefixes; False when one clashes with this feed's mapping."""
        for prefix, uri in namespaces.items():
            if prefix in ('itunes', 'content', 'podcast', 'xml', 'xmlns') or self.used.get(prefix, uri) != uri:
                return False
        self.used.update(namespaces)
        return True

    def root_attrs(self) -> str:
        return ''.join(f' xmlns:{p}="{escape_xml(u)}"' for p, u in sorted(self.used.items()))


def _points_at(elem, urls) -> bool:
    return any((elem.get(attr) or '').strip() in urls for attr in ('url', 'href'))


def is_stripped(elem, level: str, enclosure_urls=()) -> bool:
    uri, local = split_tag(elem.tag)
    if (uri, local) in STRIPPED_ELEMENTS:
        return True
    if uri == PODCAST_NS_CANONICAL and local == 'txt' and elem.get('purpose') in TXT_STRIP_PURPOSES:
        return True
    if uri == ATOM_NS and local == 'link' and (elem.get('rel') or 'alternate') in _ATOM_STRIP_RELS[level]:
        return True
    return bool(enclosure_urls) and _points_at(elem, enclosure_urls)


def serialize_element(elem, registry: NamespaceRegistry, level: str, enclosure_urls=(),
                      seen: dict | None = None, _depth: int = 0) -> str:
    """Re-serialize a parsed element with registry prefixes; comments and processing instructions are gone."""
    if _depth > _MAX_DEPTH or not isinstance(elem.tag, str):
        return ""
    if is_stripped(elem, level, enclosure_urls):
        return ""

    def qname(tag):
        uri, local = (tag[1:].split('}', 1) if tag.startswith('{') else ('', tag))
        return f'{registry.prefix(uri, seen)}:{local}' if uri else local

    name = qname(elem.tag)
    attrs = ''.join(f' {qname(key)}="{escape_xml(value)}"' for key, value in elem.attrib.items())
    inner = []
    for child in elem:
        inner.append(serialize_element(child, registry, level, enclosure_urls, seen, _depth + 1))
        if (child.tail or '').strip():
            inner.append(escape_xml(child.tail))
    text = escape_xml(elem.text) if (elem.text or '').strip() else ''
    body = text + ''.join(inner)
    return f'<{name}{attrs}>{body}</{name}>' if body else f'<{name}{attrs} />'


def is_owned(elem, owned) -> bool:
    return isinstance(elem.tag, str) and split_tag(elem.tag) in owned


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
        return json.dumps({'x': self.xml, 'ns': self.namespaces}, separators=(',', ':'))


def render_item_extras(elements, registry: NamespaceRegistry, enclosure_urls=()) -> ItemExtras:
    """Serialize an item's unowned child elements, in upstream order."""
    seen: dict = {}
    urls = {u.strip() for u in enclosure_urls if u}
    xml = ''.join(serialize_element(e, registry, 'item', urls, seen) for e in elements or ())
    if len(xml.encode('utf-8')) > ITEM_EXTRAS_MAX_BYTES:
        return ItemExtras(oversized=True)
    return ItemExtras(xml, seen)


def stored_item_extras(raw_json, registry: NamespaceRegistry) -> str:
    """The stored block's XML, registering its prefixes; '' when absent, malformed or clashing."""
    if not raw_json:
        return ''
    try:
        data = json.loads(raw_json)
        xml, namespaces = data['x'], data['ns']
    except (TypeError, ValueError, KeyError):
        return ''
    if not isinstance(xml, str) or not isinstance(namespaces, dict) or not registry.adopt(namespaces):
        return ''
    return xml
