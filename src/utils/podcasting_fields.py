"""Podcasting 2.0 fields as a client receives them: persons, the podroll and funding, read from what a refresh stored."""
import json

import feed_passthrough as fp
from utils.publisher_data import clean_text, clean_url

MAX_PERSONS = 50
MAX_PODROLL = 50
MAX_FUNDING = 20
# The stored channel tags, as JSON; what does not fit is dropped from the end.
CHANNEL_EXTRAS_MAX_BYTES = 32 * 1024
_PERSON_TAG = f'{{{fp.PODCAST_NS_CANONICAL}}}person'


def _person(name, attrs) -> dict | None:
    name = clean_text(name, 200)
    if name is None:
        return None
    return {'name': name, 'role': clean_text(attrs.get('role'), 100), 'group': clean_text(attrs.get('group'), 100),
            'img': clean_url(attrs.get('img')), 'href': clean_url(attrs.get('href'))}


def _remote(attrs) -> dict:
    """The feedGuid and feedUrl a mapping sets, cleaned; empty when it sets neither."""
    return {k: v for k, v in (('feedGuid', clean_text(attrs.get('feedGuid'), 100)), ('feedUrl', clean_url(attrs.get('feedUrl')))) if v}


def _funding(url, text) -> dict | None:
    url = clean_url(url)
    return {'url': url, 'text': clean_text(text, 200) or ''} if url else None


def item_persons(item_extras) -> list[dict]:
    """The podcast:person tags of an item's stored extras, in order; empty for none or a block that cannot be parsed."""
    if not item_extras or 'podcast:person' not in item_extras:
        return []
    parsed = fp.parse_stored_item_extras(item_extras)
    if parsed is None:
        return []
    persons = (_person(e.text, e.attrib) for e in parsed[0] if e.tag == _PERSON_TAG)
    return [p for p in persons if p][:MAX_PERSONS]


def _local(elem, namespace: str = fp.PODCAST_NS_CANONICAL) -> str | None:
    tag = getattr(elem, 'tag', None)
    if not isinstance(tag, str) or not tag.startswith('{'):
        return None
    uri, local = fp.split_tag(tag)
    return local if uri == namespace else None


def _podroll(container) -> list[dict]:
    items = []
    for child in container:
        if _local(child) != 'remoteItem':
            continue
        item = _remote(child.attrib)
        if item:
            items.append(item)
    return items[:MAX_PODROLL]


def channel_fields(channel) -> dict:
    """persons, podroll and funding of a <channel> element, cleaned and capped."""
    persons, podroll, funding = [], [], []
    for elem in channel if channel is not None else ():
        local = _local(elem)
        if local == 'person':
            persons.append(_person(elem.text, elem.attrib))
        elif local == 'podroll':
            podroll.extend(_podroll(elem))
        elif local == 'funding':
            funding.append(_funding(elem.attrib.get('url'), elem.text))
    return {'persons': [p for p in persons if p][:MAX_PERSONS], 'podroll': podroll[:MAX_PODROLL], 'funding': [f for f in funding if f][:MAX_FUNDING]}


def channel_extras_json(channel) -> str | None:
    """The channel fields as JSON for the podcasts row, None when the channel declares none; cut to fit the size cap."""
    fields = channel_fields(channel)
    while True:
        text = json.dumps(fields, separators=(',', ':'), ensure_ascii=False)
        if len(text.encode('utf-8')) <= CHANNEL_EXTRAS_MAX_BYTES:
            break
        longest = max(fields, key=lambda k: len(json.dumps(fields[k], ensure_ascii=False)))
        fields[longest] = fields[longest][:len(fields[longest]) // 2]
    return text if any(fields.values()) else None


def show_fields(podcast: dict) -> dict:
    """persons, podroll and funding of a show from the stored channel fields, cleaned again on the way out."""
    raw = podcast.get('channel_extras')
    try:
        stored = json.loads(raw) if raw and len(raw) <= 2 * CHANNEL_EXTRAS_MAX_BYTES else {}
    except ValueError:
        stored = {}
    stored = stored if isinstance(stored, dict) else {}
    rows = {key: [r for r in stored.get(key) or [] if isinstance(r, dict)] for key in ('persons', 'podroll', 'funding')}
    persons = (_person(r.get('name'), r) for r in rows['persons'])
    podroll = (_remote(r) for r in rows['podroll'])
    funding = (_funding(r.get('url'), r.get('text')) for r in rows['funding'])
    return {'persons': [p for p in persons if p][:MAX_PERSONS], 'podroll': [p for p in podroll if p][:MAX_PODROLL],
            'funding': [f for f in funding if f][:MAX_FUNDING]}
