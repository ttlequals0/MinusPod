"""Client route that turns references from outside, a feed address or podcast guid with an item guid or enclosure, into episodes."""
from flask import g, request

from api import get_database, json_response
from client_api import client
from client_api.auth import client_error
from client_api.limits import library_limit
from client_api.playback import client_episodes, resolve_show_keys
from rss_parser import RSSParser
from utils.source_guid import derived_guid

MAX_REFERENCES = 500


def _text(raw, key: str) -> str | None:
    value = raw.get(key) if isinstance(raw, dict) else None
    return value.strip() if isinstance(value, str) and value.strip() else None


@client.route('/resolve', methods=['POST'])
@library_limit
def resolve_references():
    db = get_database()
    body = request.get_json(silent=True)
    references = body.get('references') if isinstance(body, dict) else None
    if not isinstance(references, list) or len(references) > MAX_REFERENCES:
        return client_error(f'references must be a list of at most {MAX_REFERENCES}', 400)
    parsed = [(_text(r, 'feedUrl'), _text(r, 'podcastGuid'), _text(r, 'itemGuid'), _text(r, 'enclosureUrl')) for r in references]
    by_url = db.get_podcast_rows_by_source_urls([url for url, _, _, _ in parsed if url])
    keys = [guid for _, guid, _, _ in parsed if guid] + [derived_guid(url) for url, _, _, _ in parsed if url]
    by_key = resolve_show_keys(db, keys, g.client_profile['id'])
    ids = RSSParser()
    wanted = []
    for (url, guid, item_guid, enclosure) in parsed:
        podcast = by_url.get(url) if url else None
        podcast = podcast or (by_key.get(guid.lower()) if guid else None)
        podcast = podcast or (by_key.get((derived_guid(url) or '').lower()) if url else None)
        if podcast is None:
            wanted.append((None, [], None))
            continue
        candidates = [ids.generate_episode_id(enclosure or '', item_guid)] if item_guid else []
        candidates += [ids.generate_episode_id(enclosure)] if enclosure else []
        wanted.append((podcast, candidates, enclosure))
    by_episode = db.get_client_episodes_by_keys([(p['id'], eid) for p, candidates, _ in wanted if p for eid in candidates])
    by_enclosure = db.get_client_episodes_by_enclosures([(p['id'], enc) for p, _, enc in wanted if p and enc])
    found = []
    for podcast, candidates, enclosure in wanted:
        row = None
        if podcast is not None:
            row = next((by_episode[(podcast['id'], eid)] for eid in candidates if (podcast['id'], eid) in by_episode), None)
            row = row or by_enclosure.get((podcast['id'], enclosure))
        found.append(row)
    unique = list({(r['podcast_id'], r['episode_id']): r for r in found if r}.values())
    rendered = client_episodes(db, unique, profile_id=g.client_profile['id'], device=g.client_device) if unique else []
    episodes = {(r['podcast_id'], r['episode_id']): e for r, e in zip(unique, rendered, strict=True)}
    return json_response({'results': [
        {'found': True, 'episode': episodes[(r['podcast_id'], r['episode_id'])]} if r else {'found': False}
        for r in found]})
