"""The per-device rate limit groups of the client path: one shared allowance per group, counted per device."""
from api import limiter
from client_api.auth import device_rate_key

STATUS_PER_MINUTE = 60
SYNC_PER_MINUTE = 120
SEARCH_PER_MINUTE = 30
FEEDBACK_PER_MINUTE = 30
LIBRARY_PER_MINUTE = 60


def _group(per_minute: int, scope: str):
    return limiter.shared_limit(f'{per_minute} per minute', scope=scope, key_func=device_rate_key)


status_limit = _group(STATUS_PER_MINUTE, 'client-status')
sync_limit = _group(SYNC_PER_MINUTE, 'client-sync')
search_limit = _group(SEARCH_PER_MINUTE, 'client-search')
feedback_limit = _group(FEEDBACK_PER_MINUTE, 'client-feedback')
library_limit = _group(LIBRARY_PER_MINUTE, 'client-library')
