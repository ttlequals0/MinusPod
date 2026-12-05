"""Episode thumbs rating; a thumbs up confirms every cut ad segment and dismisses held ones."""

import logging
import time

from flask import request

from api import api, log_request, json_response, error_response, get_database
from api.episodes.common import rating_json
from api.patterns import _dismiss_held_markers, _handle_confirm_correction
from config import (
    AD_CATEGORIES, is_keep_like, is_pending_review, normalize_segment_category,
)
from pattern_service import PatternService
from utils.markers import parse_ad_markers, spans_match
from utils.rating import parse_rating, stored_rating

logger = logging.getLogger('podcast.api')

MAX_NOTES_CHARS = 2000


def _needs_confirm(marker, existing) -> bool:
    """A cut ad span that is neither a community mark, held, kept, nor already confirmed."""
    start, end = marker.get('start'), marker.get('end')
    return not (not marker.get('was_cut') or is_pending_review(marker) or start is None or end is None
                or marker.get('source') == 'sponsorblock'
                or is_keep_like(marker.get('action_applied'))
                or normalize_segment_category(marker.get('category')) not in AD_CATEGORIES
                or (marker.get('validation') or {}).get('user_confirmed')
                or any(spans_match(start, end, c.get('start'), c.get('end')) for c in existing))


def _confirm_cut_markers(db, slug, episode_id) -> int:
    """Record a confirm correction for each cut ad marker not yet confirmed; returns how many."""
    episode = db.get_episode(slug, episode_id) or {}
    podcast = db.get_podcast_row(slug)
    existing = db.get_confirmed_corrections(podcast['id'], episode_id)
    transcript = db.get_transcript_for_timestamps(slug, episode_id)
    service = PatternService(db)
    confirmed = 0
    processed = 0
    started = time.monotonic()
    with service.pattern_snapshot():
        for marker in parse_ad_markers(episode.get('ad_markers_json')) or []:
            if not _needs_confirm(marker, existing):
                continue
            processed += 1
            original_ad = {'start': float(marker['start']), 'end': float(marker['end']),
                           'pattern_id': marker.get('pattern_id'), 'sponsor': marker.get('sponsor'),
                           'reason': marker.get('reason', '')}
            response = _handle_confirm_correction(
                db, service, slug, episode_id, original_ad, {}, addressing_mode=marker.get('addressing_mode'),
                podcast=podcast, transcript=transcript)
            if getattr(response, 'status_code', 500) < 400:
                confirmed += 1
            else:
                logger.warning(f"[{slug}:{episode_id}] Rating confirm skipped {marker['start']}-{marker['end']}: "
                               f"{response.status_code}")
    if processed and logger.isEnabledFor(logging.INFO):
        logger.info(f"[{slug}:{episode_id}] Rating confirm: {processed} markers attempted, {confirmed} confirmed "
                    f"in {time.monotonic() - started:.2f}s")
    return confirmed


@api.route('/feeds/<slug>/episodes/<episode_id>/rating', methods=['PUT'])
@log_request
def put_episode_rating(slug, episode_id):
    """Rate "up" or "down" (legacy 1-5 accepted); up confirms cut ads and dismisses held ones."""
    db = get_database()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return error_response('JSON body required', 400)
    rating, notes = data.get('rating'), data.get('notes')
    rating = parse_rating(rating)
    if rating is None:
        return error_response('rating must be "up" or "down" (or a legacy integer from 1 to 5)', 400)
    if notes is not None and not isinstance(notes, str):
        return error_response('notes must be a string or null', 400)
    confirm = data.get('confirm_markers')
    if confirm is not None and not isinstance(confirm, bool):
        return error_response('confirm_markers must be a boolean', 400)
    notes = (notes or '').strip() or None
    if notes and len(notes) > MAX_NOTES_CHARS:
        return error_response(f'notes must be at most {MAX_NOTES_CHARS} characters', 400)
    if rating == 'up':
        notes = None
    if not db.set_episode_rating(slug, episode_id, stored_rating(rating), notes):
        return error_response('Episode not found', 404)
    confirmed = dismissed = 0
    if rating == 'up' and confirm is not False:
        confirmed = _confirm_cut_markers(db, slug, episode_id)
        dismissed = _dismiss_held_markers(db, slug, episode_id, is_pending_review)
    return json_response({'rating': rating_json(db.get_episode(slug, episode_id)),
                          'confirmedMarkers': confirmed, 'dismissedMarkers': dismissed})


@api.route('/feeds/<slug>/episodes/<episode_id>/rating', methods=['DELETE'])
@log_request
def delete_episode_rating(slug, episode_id):
    """Clear the rating and its notes; earlier confirmations stay recorded."""
    db = get_database()
    if not db.set_episode_rating(slug, episode_id, None):
        return error_response('Episode not found', 404)
    return json_response({'rating': None})
