"""The playback object of the client API: what can be played now, for any number of episodes in a fixed number of queries."""
import logging
import math
import time

from flask import g, has_request_context

from api import get_storage
from base_url import served_base_url
from client_api.shapes import ms
from config import PROCESSING_MODE_DIRECT, PROCESSING_MODE_PASSTHROUGH, resolve_processing_mode
from database.podcasts import has_upstream_audio, is_youtube_feed
from episode_gate import failed_retry_refusal
from feed_build_support import feed_auth_enabled
from listening_position import convert_progress
from media_address import load_media_links
from processing_queue import is_processing_paused
from processing_schedule import schedule_state
from rate_limit_hold import (
    HOLD_REASON_ACCOUNT_CHANGED, HOLD_REASON_MANUAL, HOLD_REASON_PAUSED, HOLD_REASON_PROVIDER, HOLD_REASON_SCHEDULE,
)
from status_service import StatusService
from streaming_jit import _preview_file_exists, _preview_servable
from utils.constants import EpisodeStatus
from utils.episode_paths import episode_public_url, file_link, media_version
from utils.podcasting_fields import item_persons
from utils.source_guid import derived_guid
from youtube.sponsorblock import early_published
from youtube.watch import OPEN_STATES as SPONSORBLOCK_OPEN_STATES

logger = logging.getLogger('podcast.client')

# Seconds to wait before the next status request.
POLL_PROCESSING = 5
POLL_QUEUED = 30
POLL_IDLE = 300

# Hold reason of the admission check to the wait reason of the contract.
WAIT_REASONS = {
    HOLD_REASON_MANUAL: 'rate_limited',
    HOLD_REASON_PROVIDER: 'rate_limited',
    HOLD_REASON_ACCOUNT_CHANGED: 'rate_limited',
    HOLD_REASON_PAUSED: 'paused',
    HOLD_REASON_SCHEDULE: 'outside_schedule',
}
_MODE_COLUMNS = ('queue_lane', 'feed_passthrough_enabled', 'skip_ad_detection', 'skip_second_pass', 'detection_mode',
                 'chapters_mode', 'episode_passthrough_enabled', 'episode_reprocess_mode')


def _per_request(key: tuple, build):
    """`build()` once per request for `key`; every call builds inside no request."""
    if not has_request_context():
        return build()
    memo = g.setdefault('_playback_memo', {})
    if key not in memo:
        memo[key] = build()
    return memo[key]


def _device_key(db, device: dict | None) -> str | None:
    """The device's stored feed key, decrypted once per request; never kept past it."""
    if device is None:
        return None
    sealed = device.get('sealed_feed_key')
    return _per_request(('device_key', device['id']), lambda: (
        db.open_feed_key(*sealed) if sealed else db.device_feed_key(device['id'])))


def device_feed_key(db, device: dict | None) -> str | None:
    """The key to put in feed URLs for this device; None with feed authentication off or no stored secret."""
    if device is None or not feed_auth_enabled(db):
        return None
    return _device_key(db, device)


def show_key(podcast: dict) -> str | None:
    """The source guid, else the one derived from the feed address as for a private feed."""
    return podcast.get('source_guid') or derived_guid(podcast.get('source_url'))


def _request_profile_id() -> int | None:
    """The authenticated profile of this request; None outside a client request."""
    return g.client_profile['id'] if has_request_context() and g.get('client_profile') else None


def resolve_show_keys(db, keys, profile_id: int | None = None) -> dict[str, dict]:
    """{key, trimmed and lowercased: podcast row} for the keys that name a feed.

    The one lookup of a feed by key. Of the feeds that share a key it takes the one the request's profile follows
    (`profile_id` overrides it), then one the administrator added, then the oldest.
    """
    profile_id = _request_profile_id() if profile_id is None else profile_id
    sharing = db.get_podcast_rows_sharing_show_keys(
        keys, unkeyed_rows=lambda: _per_request(('unkeyed_rows',), db.get_podcast_rows_without_source_guid))
    followed = db.get_followed_podcast_ids(profile_id) if profile_id is not None and any(
        len(rows) > 1 for rows in sharing.values()) else set()
    return {key: next((row for row in rows if row['id'] in followed), rows[0]) for key, rows in sharing.items()}


def resolve_show_key(db, key: str, profile_id: int | None = None) -> dict | None:
    """The podcast row for one show key, or None; see resolve_show_keys."""
    return resolve_show_keys(db, [key], profile_id).get(key.strip().lower())


def _idle_hold() -> dict:
    return {'blocked': False, 'reason': None, 'resumesAt': None}


def _holds(db, places: dict) -> dict:
    """Admission explanation per queued row, computed once per distinct mode of run, never raising."""
    if not places:
        return {}
    # Inline: main_app imports the client blueprint, whose modules import this one.
    from main_app.pipeline.admission import _admission_gates, _resolve_route_snapshot, admission_explanation
    try:
        shared = {'snapshot': _resolve_route_snapshot(), 'gates': _admission_gates(db),
                  'paused': is_processing_paused(db), 'schedule': schedule_state(db), 'hold_cache': {}}
    except Exception as exc:
        logger.warning("Could not resolve queue admission state: %s", exc)
        return {key: _idle_hold() for key in places}
    by_mode: dict = {}
    holds = {}
    for key, row in places.items():
        mode = tuple(row.get(column) for column in _MODE_COLUMNS)
        if mode not in by_mode:
            try:
                by_mode[mode] = admission_explanation(db, key[0], key[1], queue_row=row, **shared)
            except Exception as exc:
                logger.warning("Could not explain admission: %s", exc)
                by_mode[mode] = _idle_hold()
        holds[key] = by_mode[mode]
    return holds


def _running_jobs(keys: set) -> dict:
    """(slug, episode_id) to the published job of a running episode, from the shared status file."""
    if not keys:
        return {}
    return {(j.slug, j.episode_id): j for j in StatusService().get_status().jobs if (j.slug, j.episode_id) in keys}


def _has_preview(storage, slug: str, episode: dict, run: dict | None) -> bool:
    """A streamed episode whose preview file is still there and did not end in error."""
    return (episode['status'] == EpisodeStatus.STREAMED and run is not None
            and _preview_servable(episode, run, _preview_file_exists(storage, slug, episode['episode_id'])))


def _poll_after(state: str, wait_until: int | None, now: float, requested: bool) -> int:
    """Poll fast only for an episode this profile asked for; a waiting episode is not polled before waitUntil."""
    if state == 'processing' and requested:
        return POLL_PROCESSING
    if state == 'queued' and requested:
        return POLL_QUEUED
    if state == 'waiting':
        ahead = None if wait_until is None else math.ceil(wait_until / 1000 - now)
        if ahead is not None and ahead > 0:
            return ahead
        return POLL_QUEUED if requested else POLL_IDLE
    return POLL_IDLE


def _waiting_on_sponsorblock(episode: dict, podcast: dict) -> bool:
    return (is_youtube_feed(podcast) and episode['status'] == EpisodeStatus.DISCOVERED
            and episode.get('sb_state') in SPONSORBLOCK_OPEN_STATES)


def _audio_removed(episode: dict) -> bool:
    return (episode['status'] == EpisodeStatus.DISCOVERED and bool(episode.get('has_been_processed'))
            and not episode.get('processed_file') and not episode.get('original_file'))


def _state_fields(episode, podcast, *, job, place, hold, job_detail, preview) -> dict:
    """The state and its state-only fields. Order: feed mode, preview, job, then the episode's status."""
    status = episode['status']
    mode = resolve_processing_mode(podcast, episode)
    if mode == PROCESSING_MODE_DIRECT:
        return {'state': 'direct'}
    if mode == PROCESSING_MODE_PASSTHROUGH:
        return {'state': 'passthrough'}
    if preview:
        return {'state': 'streaming_preview'}
    earlier = ({'replacesVersion': episode.get('processed_version') or 0}
               if episode.get('has_been_processed') or episode.get('processed_file') else {})
    if job == 'processing' or status == EpisodeStatus.PROCESSING:
        progress = None if job_detail is None else round(max(0.0, min(100.0, job_detail.progress)) / 100, 4)
        return {'state': 'processing', **earlier, 'queuePosition': None,
                'stage': getattr(job_detail, 'stage', None), 'progress': progress}
    if job == 'queued' or status == EpisodeStatus.PENDING:
        if hold and hold.get('blocked'):
            return {'state': 'waiting', **earlier, 'waitReason': WAIT_REASONS.get(hold.get('reason'), 'rate_limited'),
                    'waitUntil': ms(hold.get('resumesAt'))}
        return {'state': 'queued', **earlier, 'queuePosition': place['position'] - 1 if place else None,
                'stage': None, 'progress': None}
    if status == EpisodeStatus.DEFERRED:
        return {'state': 'waiting', **earlier, 'waitReason': 'service_offline', 'waitUntil': None}
    if _waiting_on_sponsorblock(episode, podcast):
        return {'state': 'waiting', **earlier, 'waitReason': 'sponsorblock',
                'waitUntil': ms(episode.get('sb_next_check_at'))}
    if status == EpisodeStatus.PROCESSED and episode.get('approval_pending_at'):
        return {'state': 'awaiting_approval'}
    if status == EpisodeStatus.PROCESSED and episode.get('processed_file'):
        return {'state': 'ready'}
    if status == EpisodeStatus.PERMANENTLY_FAILED:
        return {'state': 'failed', 'retryable': False}
    if status == EpisodeStatus.FAILED:
        refusal = failed_retry_refusal(episode)
        return {'state': 'failed', 'retryable': not (refusal and refusal[0] == 'max_retries')}
    if _audio_removed(episode):
        return {'state': 'audio_removed'}
    return {'state': 'not_requested'}


def _audio_fields(state: str, episode, podcast, base: str, flags, key) -> dict:
    """mediaVersion, the cut's numbers and the feed route URLs, present when the audio can be fetched now."""
    has_cut = bool(episode.get('processed_file'))
    preview = state == 'streaming_preview'
    if state in ('queued', 'processing', 'waiting'):
        fetchable = has_cut and not has_upstream_audio(podcast)
    else:
        fetchable = state in ('ready', 'passthrough', 'streaming_preview')
    if not fetchable:
        return {}
    slug, episode_id = podcast['slug'], episode['episode_id']
    version = media_version(episode) if has_cut else None
    out = {}
    if has_cut or preview:
        early = state == 'ready' and early_published(episode)
        out.update(mediaVersion=episode.get('processed_version') or 0, provisional=preview or early,
                   provisionalReason='preview' if preview else ('known_ads_only' if early else None))
    out['audioUrl'] = episode_public_url(base, slug, episode_id, version, key=key)
    if flags[0]:
        out['transcriptUrl'] = file_link(base, slug, episode_id, 'transcript', key)
    if flags[1]:
        out['chaptersUrl'] = file_link(base, slug, episode_id, 'chapters', key)
    new, original = episode.get('new_duration'), episode.get('original_duration')
    if has_cut and new is not None:
        out['durationSeconds'] = new
        if original is not None:
            out['adSecondsRemoved'] = max(0.0, original - new)
    return out


def compute_playback(db, episodes: list[dict], *, profile_id: int, device: dict | None = None,
                     podcasts: dict | None = None, remaining: int | None = None) -> list[dict]:
    """The playback object of each episode row in order, in a fixed number of queries; `remaining` is read lazily when unknown."""

    if not episodes:
        return []
    podcasts = podcasts or db.get_podcast_rows_by_ids(sorted({e['podcast_id'] for e in episodes}))
    slugs = {e['podcast_id']: podcasts[e['podcast_id']]['slug'] for e in episodes}
    job_states = db.get_episode_job_states([e['episode_id'] for e in episodes])
    queued = [(slugs[e['podcast_id']], e['episode_id']) for e in episodes
              if job_states.get((slugs[e['podcast_id']], e['episode_id'])) == 'queued']
    places = db.get_pending_queue_places(queued)
    holds = _holds(db, places)
    runs = db.get_stream_runs_for(
        [(e['podcast_id'], e['episode_id']) for e in episodes if e['status'] == EpisodeStatus.STREAMED])
    running = _running_jobs({key for key, state in job_states.items() if state == 'processing'})
    flags = db.get_episode_asset_flags([e['id'] for e in episodes])
    base, key, now, storage = served_base_url(db), device_feed_key(db, device), time.time(), get_storage()
    media_links = _per_request(('media_links',), lambda: load_media_links(db))
    # The original route always needs a credential, so its link carries the key whatever the feed authentication setting is.
    original_key = _device_key(db, device)
    requested = db.open_requests_of_profile(profile_id, [(e['podcast_id'], e['episode_id']) for e in episodes])
    out = []
    for episode in episodes:
        podcast = podcasts[episode['podcast_id']]
        where = (podcast['slug'], episode['episode_id'])
        fields = _state_fields(
            episode, podcast, job=job_states.get(where), place=places.get(where), hold=holds.get(where),
            job_detail=running.get(where),
            preview=_has_preview(storage, where[0], episode, runs.get((episode['podcast_id'], where[1]))))
        if fields['state'] == 'audio_removed':
            if remaining is None:
                remaining = db.requests_remaining_today(profile_id)
            fields['canRequest'] = remaining > 0
        playback = {**fields, **_audio_fields(
            fields['state'], episode, podcast, media_links.base(podcast.get('media_address_override'), bool(key)) or base, flags.get(episode['id'], (False, False)), key)}
        playback['publisherAudioUrl'] = episode.get('original_url') or None
        playback['originalUrl'] = file_link(base, *where, 'original', original_key) if episode.get('original_file') else None
        playback['pollAfter'] = _poll_after(
            fields['state'], playback.get('waitUntil'), now, (episode['podcast_id'], episode['episode_id']) in requested)
        out.append(playback)
    return out


def client_episodes(db, episodes: list[dict], *, profile_id: int | None = None, device: dict | None = None,
                    podcasts: dict | None = None, remaining: int | None = None) -> list[dict]:
    """ClientEpisode objects for episode rows: the playback object and the progress of the request's profile and device."""
    profile_id = _request_profile_id() if profile_id is None else profile_id
    device = g.get('client_device') if device is None and has_request_context() else device
    podcasts = podcasts or db.get_podcast_rows_by_ids(sorted({e['podcast_id'] for e in episodes}))
    playbacks = compute_playback(db, episodes, profile_id=profile_id, device=device, podcasts=podcasts,
                                 remaining=remaining)
    progress = db.get_profile_progress_for(profile_id, [(e['podcast_id'], e['episode_id']) for e in episodes])
    contexts = db.listening_cut_context(db.get_connection(), list(progress))
    return [_client_episode(e, podcasts[e['podcast_id']], playback, _progress_json(
                progress.get((e['podcast_id'], e['episode_id'])), e, contexts.get((e['podcast_id'], e['episode_id']))))
            for e, playback in zip(episodes, playbacks, strict=True)]


def _progress_json(row: dict | None, episode: dict, context: tuple | None) -> dict | None:
    """This profile's position on the current cut; converted and approximate say how far to trust it."""
    if row is None:
        return None
    done = convert_progress(row, media_version(episode), context)
    return {'positionSeconds': done['positionSeconds'], 'played': bool(row['played']),
            'approximate': done['approximate'], 'converted': done['converted'], 'changedAt': row['changed_at']}


def _client_episode(episode: dict, podcast: dict, playback: dict, progress: dict | None) -> dict:
    """progress is the converted progress object, or None."""
    artwork = episode.get('artwork_url') or ''
    return {
        'showKey': show_key(podcast),
        'slug': podcast['slug'],
        'episodeId': episode['episode_id'],
        'title': episode.get('title') or '',
        'showTitle': podcast.get('title_override') or podcast.get('title'),
        'publishedAt': ms(episode.get('published_at') or episode.get('created_at')),
        'artworkUrl': artwork if artwork.startswith(('https://', 'http://')) else None,
        'description': episode.get('description'),
        'persons': item_persons(episode.get('item_extras')),
        'playback': playback,
        'progress': progress,
    }
