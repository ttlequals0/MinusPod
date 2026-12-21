"""Which vendored Culvert transcripts are replayed against the real client, skipped, or only the relay's."""
from culvert_status import State

# name -> expected final client state, plus options: clients, worker_limit, protocol, error, delay, instant,
# rotate (the outcome of a rotate_secret call once connected), reconnect (the test drops the socket afterwards)
PLAYED = {
    'connect_first': {'state': State.CONNECTED},
    'connect_known': {'state': State.CONNECTED},
    'connect_bad_secret': {'state': State.SECRET_REJECTED, 'error': 'secret_rejected', 'terminal': True},
    'connect_expired': {'state': State.ADDRESS_LOST, 'error': 'expired', 'terminal': True},
    'connect_limited': {'state': State.LIMITED, 'error': 'limited', 'delay': 3600, 'instant': 0},
    'connect_protocol': {'state': State.VERSION_NOT_SUPPORTED, 'error': 'protocol', 'delay': 3600, 'protocol': 2, 'instant': 0},
    'connect_replaced': {'state': State.IN_USE_ELSEWHERE, 'error': 'replaced', 'terminal': True, 'clients': 2},
    'get_feed': {'state': State.CONNECTED},
    'head_feed': {'state': State.CONNECTED},
    'get_range': {'state': State.CONNECTED},
    'get_not_modified': {'state': State.CONNECTED},
    'get_origin_503': {'state': State.CONNECTED},
    'get_redirect': {'state': State.CONNECTED},
    'cancel': {'state': State.CONNECTED},
    'two_streams': {'state': State.CONNECTED},
    'window': {'state': State.CONNECTED},
    'origin_error': {'state': State.CONNECTED},
    'err_too_many_streams': {'state': State.CONNECTED, 'worker_limit': 0},
    'err_internal': {'state': State.CONNECTED},
    'listener_timeout': {'state': State.CONNECTED},
    'close_limited': {'state': State.LIMITED, 'error': 'limited', 'delay': 3600, 'instant': 0},
    'close_protocol_error': {'state': State.RECONNECTING, 'error': 'protocol_error', 'delay': 0.75, 'instant': 0},
    'close_expired': {'state': State.ADDRESS_LOST, 'error': 'expired', 'terminal': True},
    'close_restart': {'state': State.CONNECTED, 'delay': 0.75},
    'rotate_ok': {'state': State.CONNECTED, 'rotate': 'rotated', 'reconnect': True},
    'rotate_failed': {'state': State.CONNECTED, 'rotate': 'failed'},
}

SKIPPED = {
    'err_window_exceeded': 'shows an app sending past the window; a correct client waits for an ack, covered by scripted tests',
    'err_unknown_id': 'shows the app sending end for an id that is not open; a correct client never does, covered by scripted tests',
}

RELAY_ONLY = (
    'listener_expired', 'listener_limited', 'listener_method', 'listener_offline', 'listener_unavailable',
    'listener_unknown_token',
)
