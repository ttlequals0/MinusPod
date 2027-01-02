"""Client routes for listening sync and Up Next."""
from flask import g, request

import listening_sync
from api import get_database, json_response
from client_api import client
from client_api.auth import client_error
from client_api.limits import sync_limit
from client_api.playback import client_episodes
from utils.time import now_ms


@client.route('/listening/sync', methods=['POST'])
@sync_limit
def sync_listening():
    try:
        req = listening_sync.validate_request(request.get_json(silent=True))
    except RecursionError:
        return client_error('Request body is nested too deeply', 400)
    except ValueError as exc:
        return client_error(str(exc), 400)
    if req['deviceId'] != g.client_device['device_id']:
        return client_error('deviceId must be the device ID of the token', 400, 'device_mismatch')
    try:
        return json_response(listening_sync.sync(get_database(), req, now_ms(), profile_id=g.client_profile['id']))
    except listening_sync.QuotaError as exc:
        return client_error(str(exc), 413, 'limit_reached')


@client.route('/listening/up-next', methods=['GET'])
@sync_limit
def get_up_next():
    db, profile_id = get_database(), g.client_profile['id']
    episodes = db.get_client_up_next_episodes(profile_id)
    items = client_episodes(db, episodes, profile_id=profile_id, device=g.client_device)
    return json_response({'changedAt': db.listening_up_next_state(db.get_connection(), profile_id=profile_id)['changedAt'],
                          'items': items})
