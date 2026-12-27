"""Streaming JIT run listing for the Queue page's Streaming tab."""
import logging
import re

from flask import Response, abort, request

import streaming_jit
from api import api, json_response
from database.stream_runs import UNFINISHED_STATES

logger = logging.getLogger('podcast.api')
_OPEN_ZERO_RANGE = re.compile(r'bytes=0-$', re.I)


@api.route('/streaming/streams', methods=['GET'])
def streaming_streams_route():
    """List streaming JIT runs, newest first; slug and episodeId narrow it. Empty while streaming is unusable."""
    from main_app import db

    if not streaming_jit.streams_usable(db):
        return json_response({'streams': []})
    try:
        return json_response({'streams': streaming_jit.list_streams(
            db, slug=request.args.get('slug'), episode_id=request.args.get('episodeId'))})
    except Exception as e:
        logger.warning(f"Streaming stream listing failed: {e}")
        return json_response({'streams': []})


@api.route('/streaming/<slug>/<episode_id>/audio', methods=['GET'])
def streaming_audio_route(slug: str, episode_id: str):
    """Serve the growing streamed cut to the episode page's player, open-ended so the browser never sees an early end.

    Operator-only: no feed key, user-agent or approval gate applies and a resume is always permitted.
    """
    from main_app import db, storage

    # Relay requests are feed-listener only and never reach this blueprint.
    podcast = db.get_podcast_by_slug(slug)
    episode = db.get_episode_stream_state(slug, episode_id)
    if (podcast is None or episode is None
            or not streaming_jit.stream_eligible(db, podcast, episode, relay=False)):
        abort(404)
    if not streaming_jit.holds_available(db):
        return Response('', status=503, headers={'Retry-After': '5'})
    path, _ = streaming_jit.stream_paths(storage, slug, episode_id)
    run = db.get_stream_run(slug, episode_id) or {}
    if run.get('state') in UNFINISHED_STATES:
        abort(404)
    if not path.exists() and (not run or run.get('error') or run.get('state') == 'done'):
        abort(404)
    range_header = request.headers.get('Range')
    if streaming_jit.stream_ends_early(db, slug, episode_id, run):
        size = streaming_jit._file_size(path)
        if size <= 0:
            if range_header:
                return Response('', status=416, headers={'Content-Range': 'bytes */0'})
            abort(404)
        if range_header and not _OPEN_ZERO_RANGE.fullmatch(range_header.strip()):
            try:
                parsed = streaming_jit.parse_range_header(range_header, size)
            except streaming_jit.RangeNotSatisfiable:
                return Response('', status=416, headers={'Content-Range': f'bytes */{size}'})
            if parsed is None:
                start, end, status, headers = 0, size - 1, 200, {'Content-Length': str(size)}
            else:
                start, end = parsed
                status = 206
                headers = {
                    'Content-Range': f'bytes {start}-{end}/{size}',
                    'Content-Length': str(end - start + 1),
                }
        else:
            start, end, status, headers = 0, size - 1, 200, {'Content-Length': str(size)}
    else:
        # Only a size already stored on the run is trusted; this read-only route never persists one.
        total = None
        if range_header and isinstance(run.get('declared_size'), int) and run['declared_size'] > 0:
            total = streaming_jit.canonical_identity(
                storage, db, slug, episode_id, persist=False)['declared_size']
        try:
            start, end, status, headers = streaming_jit.parse_open_range(range_header, total=total)
        except streaming_jit.RangeNotSatisfiable:
            return Response('', status=416, headers={'Content-Range': f'bytes */{total or "*"}'})
    headers['Accept-Ranges'] = 'bytes'
    headers['Cache-Control'] = 'no-store'
    if request.method == 'HEAD':  # a probe must not take a hold slot or register a listener
        head = Response(status=status, headers=headers, mimetype='audio/mpeg')
        head.automatically_set_content_length = False
        return head
    response = streaming_jit.build_hold_response(
        db, storage, slug, episode_id, start=start, end=end,
        status=status, headers=headers)
    if response is None:
        return Response('', status=503, headers={'Retry-After': '5'})
    return response
