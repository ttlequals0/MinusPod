"""Listening progress sync routes for playback clients: /listening/*."""
from flask import request

import listening_sync
from api import api, error_response, get_database, json_response, limiter, log_request
from utils.time import now_ms


@api.route('/listening/sync', methods=['POST'])
@limiter.limit('120 per minute')
@log_request
def sync_listening():
    try:
        req = listening_sync.validate_request(request.get_json(silent=True))
    except RecursionError:
        return error_response('Request body is nested too deeply', 400)
    except ValueError as exc:
        return error_response(str(exc), 400)
    db = get_database()
    try:
        return json_response(listening_sync.sync(db, req, now_ms(), profile_id=db.first_profile_id()))
    except listening_sync.QuotaError as exc:
        return error_response(str(exc), 413)


@api.route('/feeds/<slug>/episodes/<episode_id>/listening', methods=['GET'])
@log_request
def get_episode_listening(slug, episode_id):
    db = get_database()
    entry = db.get_listening_progress(slug, episode_id, profile_id=db.first_profile_id())
    if entry is None:
        return error_response('No listening progress stored for this episode', 404)
    return json_response(entry)


@api.route('/listening/up-next', methods=['GET'])
@log_request
def get_listening_up_next():
    db = get_database()
    return json_response(db.get_listening_up_next(profile_id=db.first_profile_id()))


@api.route('/listening', methods=['DELETE'])
@limiter.limit('6 per minute')
@log_request
def clear_listening():
    db = get_database()
    slug = request.args.get('slug')
    if slug is not None:
        if slug == '':
            return error_response('slug must not be empty', 400)
        if not db.get_podcast_by_slug(slug):
            return error_response('Feed not found', 404)
    return json_response({'cleared': db.listening_clear(now_ms(), slug, profile_id=db.first_profile_id())})
