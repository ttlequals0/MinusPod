"""Shared OPML 2.0 builder for feed export.

Shared by the admin download (`api/feeds.py`) and the public import-by-URL route
(`main_app/routes.py`) so their output stays identical. defusedxml has no
SubElement/tostring, so stdlib ET builds only; untrusted OPML is never parsed here.
"""
import xml.etree.ElementTree as ET

from culvert_urls import remote_slug


def modified_feed_url(base_url: str, slug: str, key: str | None, slug_key: str | None = None) -> str:
    """MinusPod-served feed URL, carrying ?key= while feed auth is enabled.

    api.feeds._public_feed_url delegates here so the export and the UI feedUrl never drift.
    slug_key swaps the slug for its Culvert hash; base_url is then the remote base.
    """
    if slug_key:
        slug = remote_slug(slug_key, slug, 'serve_rss')
    url = f"{base_url.rstrip('/')}/{slug}"
    return f"{url}?key={key}" if key else url


def podcast_title(podcast: dict) -> str:
    """Display title: the override when set, else the feed title, else the slug."""
    title_override = podcast.get('title_override')
    return (title_override if (title_override or '').strip()
            else podcast.get('title') or podcast.get('slug', ''))


def build_opml_xml(podcasts: list[dict], mode: str, base_url: str,
                   feed_auth_key: str | None = None, slug_key: str | None = None) -> str:
    """Render feeds as an OPML 2.0 document string.

    mode='modified' emits ad-free feed URLs (keyed when feed_auth_key is set);
    mode='original' emits upstream source URLs. Callers validate mode.
    """
    opml = ET.Element('opml', version='2.0')
    head = ET.SubElement(opml, 'head')
    ET.SubElement(head, 'title').text = 'MinusPod Feeds'
    body = ET.SubElement(opml, 'body')

    for podcast in podcasts:
        title = podcast_title(podcast)
        if mode == 'modified':
            feed_url = modified_feed_url(base_url, podcast['slug'], feed_auth_key, slug_key)
        else:
            # Local and recents feeds have no upstream to point at.
            if podcast.get('feed_type') in ('local', 'recents'):
                continue
            feed_url = podcast.get('source_url', '')
        ET.SubElement(body, 'outline', type='rss', text=title, title=title,
                      xmlUrl=feed_url)

    xml_bytes = ET.tostring(opml, encoding='unicode', xml_declaration=False)
    return '<?xml version="1.0" encoding="UTF-8"?>\n' + xml_bytes
