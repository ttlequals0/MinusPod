"""Streaming JIT run listing for the Queue page's Streaming tab."""
import logging

from flask import Response, abort, request, stream_with_context

import streaming_jit
from api import api, json_response

logger = logging.getLogger('podcast.api')


@api.route('/streaming/streams', methods=['GET'])
def streaming_streams_route():
    """List streaming JIT runs, newest first; slug and episodeId narrow it. Empty while streaming is unusable."""
    from main_app import db, storage

    if not streaming_jit.streams_usable(db):
        return json_response({'streams': []})
    try:
        return json_response({'streams': streaming_jit.list_streams(
            db, storage, slug=request.args.get('slug'),
            episode_id=request.args.get('episodeId'))})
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
    if (not streaming_jit.stream_eligible(db, db.get_podcast_by_slug(slug),
                                          db.get_episode_stream_state(slug, episode_id), relay=False)
            or not streaming_jit.holds_available()):
        abort(404)
    path, manifest_path = streaming_jit.stream_paths(storage, slug, episode_id)
    manifest = streaming_jit._read_manifest(manifest_path)
    if not path.exists() and (not manifest or manifest.get('error') or manifest.get('done')):
        abort(404)
    try:
        start, end, status, headers = streaming_jit.parse_open_range(
            request.headers.get('Range'), partial_from_zero=False)
    except streaming_jit.RangeNotSatisfiable:
        return Response('', status=416, headers={'Content-Range': 'bytes */*'})
    if end is not None and (manifest.get('state') in streaming_jit.FINISHED_STATES or manifest.get('retired')):
        # A bounded range past the end of a stream that will not grow is cut to the file, so Content-Length matches the body.
        size = streaming_jit._file_size(path)
        if start >= size:
            return Response('', status=416, headers={'Content-Range': 'bytes */*'})
        end = min(end, size - 1)
        headers = {'Content-Range': f'bytes {start}-{end}/*', 'Content-Length': str(end - start + 1)}
    headers['Cache-Control'] = 'no-store'
    response = streaming_jit.admit_hold(lambda release: Response(
        stream_with_context(
            streaming_jit.stream_hold_generator(storage, db, slug, episode_id,
                                                start=start, end=end, release=release)),
        mimetype='audio/mpeg',
        headers=headers,
        status=status,
    ))
    if response is None:
        abort(404)
    return response
