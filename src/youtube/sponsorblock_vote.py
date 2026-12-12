"""Vote on SponsorBlock segments used in an episode; manual votes and automatic upvotes."""
import logging
import threading
from urllib.parse import urlencode

import requests

from config import is_cut_marker
from utils.app_version import app_user_agent
from utils.json_fields import load_json_dict, load_json_list
from utils.markers import find_marker_in_list, parse_ad_markers
from utils.safe_http import URLTrust, safe_post
from utils.time import utc_now_iso
from youtube import settings as yt_settings
from youtube.sponsorblock import VOTE_API
from youtube.sponsorblock_submit import retry_after_seconds

logger = logging.getLogger('podcast.api')

VOTE_TYPES = {'up': 1, 'down': 0}
_TIMEOUT_S = 15
_DETAIL_MAX = 200


class VoteRefused(Exception):
    """A vote this instance will not send; carries the HTTP status and a stable code."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


def block_reason(db) -> str | None:
    """Why no vote may be sent right now: 'disabled' or 'no_user_id'; None when allowed."""
    if not db.get_setting_bool('youtube_sb_vote_enabled', yt_settings.DEFAULTS['youtube_sb_vote_enabled']):
        return 'disabled'
    if not yt_settings.sb_user_id(db):
        return 'no_user_id'
    return None


def own_uuids(episode: dict) -> set[str]:
    """UUIDs of segments this instance submitted for the episode."""
    return {r['uuid'] for r in load_json_list(episode.get('sb_submissions'))
            if isinstance(r, dict) and r.get('uuid')}


def is_sponsorblock_marker(marker: dict) -> bool:
    """A marker that came from SponsorBlock and carries a segment UUID."""
    return marker.get('source') == 'sponsorblock' and bool(marker.get('sb_uuid'))


def sponsorblock_markers(episode: dict) -> list[dict]:
    return [m for m in parse_ad_markers(episode.get('ad_markers_json')) or [] if is_sponsorblock_marker(m)]


def eligibility(db, episode: dict | None, uuid: str | None = None, user_id: str | None = None) -> str | None:
    """Why a vote is blocked: disabled, no_user_id, not_found, unknown_segment or own_submission; None when allowed."""
    if not db.get_setting_bool('youtube_sb_vote_enabled', yt_settings.DEFAULTS['youtube_sb_vote_enabled']):
        return 'disabled'
    if not (user_id or yt_settings.sb_user_id(db)):
        return 'no_user_id'
    if uuid is None:
        return None
    if not episode:
        return 'not_found'
    if uuid not in {m['sb_uuid'] for m in sponsorblock_markers(episode)}:
        return 'unknown_segment'
    return 'own_submission' if uuid in own_uuids(episode) else None


def cut_uuids(episode: dict) -> list[str]:
    """UUIDs of SponsorBlock segments cut from the episode, in time order."""
    markers = sorted((m for m in sponsorblock_markers(episode) if is_cut_marker(m)),
                     key=lambda m: m.get('start') or 0)
    return list(dict.fromkeys(m['sb_uuid'] for m in markers))


def votes_cast(episode: dict) -> dict:
    """Recorded votes keyed by segment UUID."""
    return load_json_dict(episode.get('sb_votes_cast'))


def downvote_offer(db, slug: str, episode_id: str, start, end) -> dict | None:
    """What the UI needs to offer a downvote on a rejected SponsorBlock segment at a span, or None."""
    episode = db.get_episode(slug, episode_id) or {}
    marker = find_marker_in_list(parse_ad_markers(episode.get('ad_markers_json')), start, end)
    if not marker or not is_sponsorblock_marker(marker) or eligibility(db, episode, marker['sb_uuid']):
        return None
    if (votes_cast(episode).get(marker['sb_uuid']) or {}).get('vote') == 'down':
        return None
    return {'uuid': marker['sb_uuid'], 'category': marker.get('category')}


def send_vote(uuid: str, user_id: str, vote: str, *, timeout: float = _TIMEOUT_S) -> tuple[dict, int | None]:
    """POST one vote; returns (outcome fields, retry seconds on a 429), never raising on HTTP or network errors."""
    agent = app_user_agent()
    query = urlencode({'UUID': uuid, 'userID': user_id, 'type': VOTE_TYPES[vote]})
    try:
        resp = safe_post(f'{VOTE_API}?{query}', URLTrust.OPERATOR_CONFIGURED, timeout=timeout,
                         headers={'X-CLIENT-NAME': agent, 'User-Agent': agent})
    except (requests.RequestException, OSError) as exc:
        return {'status': 'failed', 'httpStatus': None, 'detail': f'request failed: {type(exc).__name__}'}, None
    if resp.status_code == 200:
        return {'status': 'sent', 'httpStatus': 200, 'detail': None}, None
    detail = ((resp.text or '')[:_DETAIL_MAX]).replace(user_id, '')
    retry = retry_after_seconds(resp) if resp.status_code == 429 else None
    return {'status': 'failed', 'httpStatus': resp.status_code,
            'detail': detail or f'HTTP {resp.status_code}'}, retry


_REFUSALS = {
    'disabled': (409, 'vote_disabled', 'SponsorBlock voting is off in Settings'),
    'no_user_id': (409, 'no_user_id', 'Voting needs a SponsorBlock user ID in Settings'),
    'not_found': (404, 'not_found', 'Episode not found'),
    'unknown_segment': (404, 'unknown_segment', 'No SponsorBlock segment with that UUID on this episode'),
    'own_submission': (409, 'own_submission', 'This instance submitted that segment'),
}


def cast(db, slug: str, episode_id: str, uuid: str, vote: str, origin: str = 'manual', *,
         episode: dict | None = None, user_id: str | None = None) -> tuple[dict, int | None]:
    """Send and record one vote; returns (record, retry seconds). Raises VoteRefused before anything is sent."""
    if not isinstance(vote, str) or vote not in VOTE_TYPES:
        raise VoteRefused(400, 'invalid_vote', 'vote must be "up" or "down"')
    user_id = user_id or yt_settings.sb_user_id(db)
    episode = episode or db.get_episode(slug, episode_id)
    code = eligibility(db, episode, uuid, user_id)
    if code:
        raise VoteRefused(*_REFUSALS[code])
    earlier = votes_cast(episode).get(uuid)
    if earlier and earlier.get('status') == 'sent' and (earlier.get('vote') == vote or origin == 'auto'):
        return earlier, None
    outcome, retry = send_vote(uuid, user_id, vote)
    record = {'vote': vote, **outcome, 'at': utc_now_iso(), 'origin': origin}
    db.record_sponsorblock_vote(slug, episode_id, uuid, record)
    logger.info(f"[{slug}:{episode_id}] SponsorBlock vote {vote} {record['status']} origin={origin}")
    return record, retry


_in_flight: set[str] = set()
_in_flight_lock = threading.Lock()


def _auto_upvote(db, slug: str, episode_id: str, span: tuple | None, key: str) -> None:
    """Upvote the cut SponsorBlock segments, or the one at span; a failure is logged and never raised."""
    try:
        episode = db.get_episode(slug, episode_id) or {}
        if span is None:
            uuids = cut_uuids(episode)
        else:
            marker = find_marker_in_list(parse_ad_markers(episode.get('ad_markers_json')), *span)
            uuids = [marker['sb_uuid']] if marker and is_sponsorblock_marker(marker) else []
        user_id = yt_settings.sb_user_id(db)
        for uuid in uuids:
            try:
                cast(db, slug, episode_id, uuid, 'up', 'auto', episode=episode, user_id=user_id)
            except VoteRefused as exc:
                logger.debug(f"[{slug}:{episode_id}] SponsorBlock auto upvote skipped: {exc.code}")
    except Exception:
        logger.exception(f"[{slug}:{episode_id}] SponsorBlock auto upvote stopped")
    finally:
        with _in_flight_lock:
            _in_flight.discard(key)


def start_auto_upvote(db, slug: str, episode_id: str, span: tuple | None = None) -> None:
    """Upvote on a daemon thread so the request never waits on SponsorBlock; one run per target at a time."""
    if block_reason(db):
        return
    key = f'{slug}/{episode_id}/{span}'
    with _in_flight_lock:
        if key in _in_flight:
            return
        _in_flight.add(key)
    try:
        threading.Thread(target=_auto_upvote, args=(db, slug, episode_id, span, key),
                         name=f'sb-upvote-{episode_id}', daemon=True).start()
    except Exception:
        with _in_flight_lock:
            _in_flight.discard(key)
        logger.exception(f"[{slug}:{episode_id}] Could not start the SponsorBlock upvote thread")
