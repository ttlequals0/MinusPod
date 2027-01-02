"""Client route that asks the server to prepare episodes, counted against the profile's daily request limit."""
import logging
import re

from flask import g, request

from api import daily_limit_response, get_database, json_response
from api.episodes.runs import enqueue_pending_episodes
from client_api import client
from client_api.auth import client_error
from client_api.limits import status_limit
from client_api.playback import client_episodes, compute_playback, resolve_show_key
from config import episode_matches_feed_filters, is_direct_feed
from database.client_settings import client_limit
from database.podcasts import has_upstream_audio, is_youtube_feed
from episode_gate import start_refusal
from utils.constants import EpisodeStatus
from utils.time import utc_now_iso
from youtube import settings as yt_settings

logger = logging.getLogger('podcast.client')

MAX_EPISODES = 50
EPISODE_ID = re.compile(r'[0-9a-f]{12}')
# Playback states of an episode with a run ahead of it.
IN_PROGRESS_STATES = ('queued', 'processing', 'waiting')
RETRY_STATUSES = (EpisodeStatus.FAILED, EpisodeStatus.STREAMED)


class _Refused(Exception):
    def __init__(self, response):
        self.response = response


def _whole_number(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _named_episodes(db, entries) -> list[tuple[dict, dict]]:
    """(podcast, episode row) for each episodes entry, without repeats; raises _Refused for a bad or unknown one."""
    if not isinstance(entries, list) or not 1 <= len(entries) <= MAX_EPISODES:
        raise _Refused(client_error(f'episodes must be a list of 1 to {MAX_EPISODES} episode keys', 400))
    shows: dict[str, dict | None] = {}
    named: list[tuple[dict | None, str]] = []
    malformed = False
    for entry in entries:
        if not (isinstance(entry, dict) and isinstance(entry.get('showKey'), str)
                and isinstance(entry.get('episodeId'), str) and EPISODE_ID.fullmatch(entry['episodeId'])):
            malformed = True
            break
        if entry['showKey'] not in shows:
            shows[entry['showKey']] = resolve_show_key(db, entry['showKey'], g.client_profile['id'])
        named.append((shows[entry['showKey']], entry['episodeId']))
    rows = db.get_client_episodes_by_keys([(podcast['id'], episode_id) for podcast, episode_id in named if podcast])
    found: dict[tuple[int, str], tuple[dict, dict]] = {}
    for podcast, episode_id in named:
        episode = podcast and rows.get((podcast['id'], episode_id))
        if not episode:
            raise _Refused(client_error('Episode not found', 404, 'unknown_episode'))
        found.setdefault((podcast['id'], episode['episode_id']), (podcast, episode))
    if malformed:
        raise _Refused(client_error('Each episode needs a showKey and an episodeId of 12 hex characters', 400))
    return list(found.values())


def _latest_episodes(db, show_key, latest) -> list[tuple[dict, dict]]:
    if not isinstance(show_key, str):
        raise _Refused(client_error('showKey must be a string', 400))
    if not _whole_number(latest) or latest < 1:
        raise _Refused(client_error('latest must be a whole number of at least 1', 400))
    allowed = client_limit(db, 'latestPerRequest')
    if latest > allowed:
        raise _Refused(client_error(f'latest is at most {allowed} on this server', 400))
    podcast = resolve_show_key(db, show_key, g.client_profile['id'])
    if podcast is None:
        raise _Refused(client_error('Show not found', 404, 'unknown_show'))
    return [(podcast, episode) for episode in db.get_client_episode_page(podcast['id'], latest)]


def _resolve(db, body) -> list[tuple[dict, dict]]:
    if not isinstance(body, dict):
        raise _Refused(client_error('A JSON object is required', 400))
    if ('episodes' in body) == ('showKey' in body):
        raise _Refused(client_error('Send either episodes, or showKey with latest', 400))
    if 'episodes' in body:
        if 'latest' in body:
            raise _Refused(client_error('latest goes with showKey, not with episodes', 400))
        return _named_episodes(db, body['episodes'])
    return _latest_episodes(db, body['showKey'], body.get('latest'))


def _can_queue(db, podcast: dict, episode: dict, playback: dict) -> bool:
    """Whether a run may start: the audio route's start gate allows it, the state allows a run, and no feed rule stops it."""
    if is_direct_feed(podcast) or start_refusal(episode, published_exists=bool(episode.get('processed_file'))):
        return False
    state = playback['state']
    if state == 'passthrough':
        if episode['status'] != EpisodeStatus.DISCOVERED:
            return False
    elif state not in ('not_requested', 'audio_removed', 'failed'):
        return False
    if is_youtube_feed(podcast) and not yt_settings.enabled(db):
        return False
    return not (has_upstream_audio(podcast) and episode_matches_feed_filters(episode, podcast))


def _queue(db, picked: list[tuple[dict, dict]]) -> None:
    now = utc_now_iso()
    by_podcast: dict[int, tuple[dict, list[dict]]] = {}
    for podcast, episode in picked:
        by_podcast.setdefault(podcast['id'], (podcast, []))[1].append(episode)
    for podcast, episodes in by_podcast.values():
        # A retry keeps its count, so repeated requests cannot lift the retry cap.
        for retry in (False, True):
            ids = [e['episode_id'] for e in episodes if (e['status'] in RETRY_STATUSES) == retry]
            db.batch_set_episodes_pending(podcast['slug'], ids, reprocess_requested_at=now, keep_retry_state=retry)
        enqueue_pending_episodes(db, podcast, episodes)


@client.route('/episodes/prepare', methods=['POST'])
@status_limit
def prepare_episodes():
    db = get_database()
    try:
        named = _resolve(db, request.get_json(silent=True))
    except _Refused as refused:
        return refused.response
    profile_id, device_id = g.client_profile['id'], g.client_device['id']
    podcasts = {podcast['id']: podcast for podcast, _ in named}
    playbacks = compute_playback(db, [e for _, e in named], profile_id=profile_id, device=g.client_device,
                                 podcasts=podcasts)
    fresh = [(p, e) for (p, e), pb in zip(named, playbacks, strict=True) if _can_queue(db, p, e, pb)]
    running = [(p, e) for (p, e), pb in zip(named, playbacks, strict=True) if pb['state'] in IN_PROGRESS_STATES]
    if fresh:
        ids = db.record_client_requests(
            profile_id, device_id, [(p['id'], e['episode_id']) for p, e in fresh], 'prepare',
            limit=client_limit(db, 'requestsPerDay'))
        if ids is None:
            return daily_limit_response(db)
        try:
            _queue(db, fresh)
        except Exception:
            db.delete_client_requests(ids)
            raise
    if running:
        db.record_client_requests(
            profile_id, device_id, [(p['id'], e['episode_id']) for p, e in running], 'prepare', counted=False)
    found = db.get_client_episodes_by_keys([(p['id'], e['episode_id']) for p, e in named])
    remaining = db.requests_remaining_today(profile_id)
    return json_response({
        'episodes': client_episodes(db, [found[(p['id'], e['episode_id'])] for p, e in named], profile_id=profile_id,
                                    device=g.client_device, podcasts=podcasts, remaining=remaining),
        'requestsRemainingToday': remaining,
    }, 202)
