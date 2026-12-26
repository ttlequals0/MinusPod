"""Streaming JIT run listing for the Queue page's Streaming tab."""
import logging

from flask import Response, abort, request, send_file, stream_with_context

from api import api, json_response

logger = logging.getLogger('podcast.api')


@api.route('/streaming/streams', methods=['GET'])
def streaming_streams_route():
    """List streaming JIT runs (active, finished and failed); empty while streaming is unusable."""
    from main_app import db, storage
    from streaming_jit import list_streams, streams_usable

    if not streams_usable(db):
        return json_response({'streams': []})
    try:
        return json_response({'streams': list_streams(db, storage)})
    except Exception as e:
        logger.warning(f"Streaming stream listing failed: {e}")
        return json_response({'streams': []})


@api.route('/streaming/<slug>/<episode_id>/audio', methods=['GET'])
def streaming_audio_route(slug: str, episode_id: str):
    """Serve the streamed cut for the episode page's player.

    Session/token auth comes from the API blueprint's before_request. The file
    grows while the run processes, so it is served chunked with no
    Content-Length (a fixed length makes the browser treat the stream as a
    finite file: it fires 'ended' at the fetched edge and stalls). The
    generator tails the file and closes only at completion; a Range offset
    (browser re-requests while seeking) resumes at that byte.

    Once the run's cut is published, the streamed file exactly duplicates
    the published audio and is removed at publish; the route then serves the
    published file, so stream URLs keep working.

    Operator-only: no feed key, user-agent or approval gate applies and a resume is always
    permitted; eligibility, the feed filters and the episode-state checks still apply.
    """
    import re

    from main_app import db, storage
    from streaming_jit import (_read_manifest, published_stream_fallback,
                               stream_eligible, stream_hold_generator, stream_paths)

    # Relay requests are feed-listener only and never reach this blueprint.
    if not stream_eligible(db, db.get_podcast_by_slug(slug), db.get_episode(slug, episode_id), relay=False):
        abort(404)
    path, manifest_path = stream_paths(storage, slug, episode_id)
    manifest = _read_manifest(manifest_path)
    if not path.exists():
        fallback = published_stream_fallback(storage, db, slug, episode_id,
                                             manifest)
        if fallback is not None:
            published_path, declared = fallback
            response = send_file(published_path, mimetype='audio/mpeg',
                                 conditional=True)
            response.headers['Cache-Control'] = 'no-store'
            response.headers['Accept-Ranges'] = 'bytes'
            return response
        if not manifest or manifest.get('error') or manifest.get('done'):
            abort(404)
    match = re.match(r'bytes=(\d+)-(\d*)$',
                     request.headers.get('Range', '').strip())
    start = 0
    end = None
    headers = {'Cache-Control': 'no-store'}
    status = 200
    if match:
        start = int(match.group(1))
        if match.group(2):
            end = int(match.group(2))
            if end < start:
                return Response('', status=416,
                                headers={'Content-Range': 'bytes */*'})
        if end is not None or start > 0:
            status = 206
            headers['Content-Range'] = (
                f'bytes {start}-{end if end is not None else "*"}/*')
            if end is not None:
                headers['Content-Length'] = str(end - start + 1)
    return Response(
        stream_with_context(
            stream_hold_generator(storage, db, slug, episode_id,
                                  start=start, end=end)),
        mimetype='audio/mpeg',
        headers=headers,
        status=status,
    )
