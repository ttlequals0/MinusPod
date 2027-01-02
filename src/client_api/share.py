"""The publisher's public link for a show or an episode: never a link of this server, never a keyed one."""
import math
from urllib.parse import urldefrag, urlsplit

from flask import request

from api import get_database, json_response
from base_url import get_base_url, served_base_url
from client_api import client
from client_api.auth import client_error
from client_api.limits import library_limit
from client_api.shapes import configured_addresses
from media_address import has_feed_key, load_media_links
from utils.publisher_data import clean_url
from utils.source_guid import address_is_public, listed_public_hosts, private_reason


def _own_hosts(db) -> set[str]:
    """Host names this server is reached at, so that a link to one of them is never passed on as the publisher's."""
    hosts = {urlsplit(a).hostname for a in (get_base_url(db), served_base_url(db), load_media_links(db).address,
                                           *configured_addresses(db)) if a}
    hosts.add(urlsplit('//' + request.host).hostname)
    return {h.lower() for h in hosts if h}


def public_link(link, public_hosts: list, own_hosts: set[str]) -> str | None:
    """The link when it is an http(s) address that is not ours, carries no key, and is shaped like a public page."""
    link = clean_url(link)
    if link is None or has_feed_key(link) or (urlsplit(link).hostname or '').lower() in own_hosts:
        return None
    return link if private_reason(link, public_hosts=public_hosts) is None else None


@client.route('/feeds/<slug>/episodes/<episode_id>/share', methods=['GET'])
@library_limit
def get_share_link(slug, episode_id):
    db = get_database()
    podcast = db.get_podcast_row(slug)
    if podcast is None:
        return client_error('Feed not found', 404, 'unknown_show')
    episode = db.get_client_episode(podcast['id'], episode_id)
    if episode is None:
        return client_error('Episode not found', 404, 'unknown_episode')
    seconds = 0
    position = request.args.get('t')
    if position is not None:
        try:
            value = float(position)
            if not (math.isfinite(value) and value >= 0):
                raise ValueError
            seconds = int(value)
        except ValueError:
            return client_error('t must be a number of seconds from 0', 400)
    hosts = listed_public_hosts(db)
    if not address_is_public(podcast, hosts):
        return json_response({'url': None, 'showUrl': None})
    own = _own_hosts(db)
    link = episode.get('item_link')
    # The public-link check refuses a fragment, and the position replaces it anyway.
    url = public_link(urldefrag(link).url if isinstance(link, str) else link, hosts, own)
    if url and seconds:
        url = f'{url}#t={seconds}'
    return json_response({'url': url,
                          'showUrl': public_link(podcast.get('website_url'), hosts, own)})
