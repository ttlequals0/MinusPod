"""Client routes for a profile's export in the MinusPod import format and for the erase of its data."""
import logging

from flask import g, request

from api import get_database, json_response
from client_api import client
from client_api.auth import client_error
from client_api.limits import library_limit
from client_api.playback import show_key
from client_api.shapes import ms
from utils.app_version import APP_VERSION
from utils.opml import podcast_title
from utils.publisher_data import clean_url
from utils.source_guid import address_is_public, listed_public_hosts
from utils.time import now_ms

logger = logging.getLogger('podcast.client')

FORMAT = 'minuspod-import'
FORMAT_VERSION = 1


def _source_id(podcast: dict) -> str:
    return show_key(podcast) or podcast['slug']


def _show(podcast: dict, follow: dict | None, public: bool) -> dict:
    """A show of the format; a private feed that is not followed has no address."""
    out = {'sourceId': _source_id(podcast), 'title': podcast_title(podcast)}
    if show_key(podcast):
        out['podcastGuid'] = show_key(podcast)
    address = clean_url(podcast.get('source_url')) if public else None
    if address:
        out['feedUrl'] = address
    if podcast.get('author'):
        out['author'] = podcast['author']
    out['subscribed'] = follow is not None
    if follow is not None:
        out['route'] = follow['route']
    return out


def _episode(entry: dict | None, stored: dict | None, show_id: str, episode_id: str, public: bool) -> dict:
    """An episode of the format from its progress entry and episode row, each optional."""
    out = {'sourceId': f'{show_id}/{episode_id}', 'showSourceId': show_id}
    if stored:
        if stored.get('title'):
            out['title'] = stored['title']
        address = clean_url(stored.get('original_url')) if public else None
        if address:
            out['enclosureUrl'] = address
        published = ms(stored.get('published_at'))
        if published is not None:
            out['publishedAt'] = published
    if entry:
        out['positionSeconds'] = entry['positionSeconds']
        if entry['durationSeconds'] is not None:
            out['durationSeconds'] = entry['durationSeconds']
        out['played'] = entry['played']
        out['audio'] = 'publisher' if entry.get('audio') == 'publisher' else 'clean'
        # A position on the publisher's audio belongs to no cut.
        if out['audio'] == 'clean' and entry['processedVersion'] is not None:
            out['mediaVersion'] = entry['processedVersion']
        out['changedAt'] = entry['changedAt']
    return out


def build_export(db, profile: dict, exported_at: int) -> dict:
    """Everything stored for the profile in the import format; sessions, rollups and reports are not stored."""
    profile_id = profile['id']
    data = db.listening_export(statistics=False, profile_id=profile_id)
    follows = db.list_profile_follows(profile_id)
    podcasts = db.get_podcast_rows_by_ids([f['podcast_id'] for f in follows])
    by_slug = {p['slug']: p for p in podcasts.values()}
    progress, up_next = data['progress'], data.get('upNext', {}).get('items', [])
    for slug in dict.fromkeys(e['slug'] for e in [*progress, *up_next]):
        if slug not in by_slug:
            by_slug[slug] = db.get_podcast_row(slug)
    public_hosts = listed_public_hosts(db)
    followed = {f['podcast_id']: f for f in follows}
    # A followed show keeps its address, private or not; any other show follows the library rule.
    public = {slug: p['id'] in followed or address_is_public(p, public_hosts) for slug, p in by_slug.items()}
    ordered = [podcasts[f['podcast_id']] for f in follows if f['podcast_id'] in podcasts]
    ordered += [p for p in by_slug.values() if p['id'] not in followed]
    # Feeds that share a show key are one show of the format; the first, a followed one, stands.
    shows = list({_source_id(p): _show(p, followed.get(p['id']), public[p['slug']]) for p in reversed(ordered)}.values())[::-1]
    stored = db.get_client_episodes_by_keys([(by_slug[e['slug']]['id'], e['episodeId']) for e in [*progress, *up_next]])
    episodes: dict[str, dict] = {}
    for entry in progress:
        podcast = by_slug[entry['slug']]
        episode = _episode(entry, stored.get((podcast['id'], entry['episodeId'])), _source_id(podcast),
                           entry['episodeId'], public[entry['slug']])
        episodes[episode['sourceId']] = episode
    for ref in up_next:
        podcast = by_slug[ref['slug']]
        episode = _episode(None, stored.get((podcast['id'], ref['episodeId'])), _source_id(podcast),
                           ref['episodeId'], public[ref['slug']])
        episodes.setdefault(episode['sourceId'], episode)
    out = {'format': FORMAT, 'version': FORMAT_VERSION,
           'source': {'app': 'minuspod', 'appVersion': APP_VERSION, 'exportedAt': exported_at},
           'profile': {'username': profile['username']},
           'shows': shows, 'episodes': list(episodes.values()),
           'upNext': [{'episodeSourceId': f'{_source_id(by_slug[r["slug"]])}/{r["episodeId"]}'} for r in up_next],
           'items': [{'kind': i['kind'], 'id': i['id'], 'value': i['value'], 'changedAt': i['changedAt']}
                     for i in data['items'] if i['value'] is not None]}
    return out


@client.route('/me/export', methods=['GET'])
@library_limit
def export_my_data():
    return json_response(build_export(get_database(), g.client_profile, now_ms()))


@client.route('/me/data', methods=['DELETE'])
@library_limit
def erase_my_data():
    body = request.get_json(silent=True)
    username = body.get('username') if isinstance(body, dict) else None
    if not isinstance(username, str) or username.lower() != g.client_profile['username']:
        return client_error('username must be the username of this profile', 400)
    get_database().erase_profile_data(g.client_profile['id'])
    logger.info("Data of profile %d erased by its own request", g.client_profile['id'])
    return '', 204
