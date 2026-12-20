"""Culvert status shared across workers: the background leader publishes it, every worker reads it.

The relay client runs only in the leader process, so its in-memory state is stored as one settings
row. A rotation or reconnect request is a further row the leader picks up on its poll.
"""
import hashlib
import json
import logging
import uuid
from datetime import timedelta

from culvert_status import State
from utils.time import ISO_FORMAT, parse_iso_utc, utc_now, utc_now_iso

logger = logging.getLogger('podcast.culvert')

STATUS_SETTING = 'culvert_status'
ROTATE_SETTING = 'culvert_rotate_request'
HEARTBEAT_SECONDS = 30
STALE_SECONDS = 90
REQUEST_EXPIRY_SECONDS = 60
RECONNECT_SETTING = 'culvert_reconnect_request'
UNKNOWN = 'unknown'  # the leader is not reporting; never a client state


def fingerprint(identity) -> str | None:
    """Short digest naming one address, so history from an earlier address is never reused."""
    if identity is None:
        return None
    return hashlib.sha256(identity.route_token.encode()).hexdigest()[:16]


def _parse(raw) -> dict:
    """The stored JSON object, or {} when the value is missing or malformed."""
    try:
        value = json.loads(raw or '{}')
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _load(db, key) -> dict:
    return _parse(db.get_setting(key))


def load_history(db, current_fingerprint) -> tuple[str | None, int | None]:
    """Last connected time and idle expiry of the stored address, or Nones when they belong to another."""
    row = _load(db, STATUS_SETTING)
    if current_fingerprint is None or row.get('identity') != current_fingerprint:
        return None, None
    return row.get('lastConnectedAt'), row.get('idleExpiryDays')


class StatusPublisher:
    """Leader side: writes the snapshot when it changes and at least every HEARTBEAT_SECONDS."""

    def __init__(self, db):
        self._db = db
        self._last = None
        self._last_at = None

    def publish(self, snapshot, identity_fingerprint) -> None:
        body = {
            'state': snapshot.state.value,
            'lastError': snapshot.last_error,
            'lastConnectedAt': snapshot.last_connected_at,
            'idleExpiryDays': snapshot.idle_expiry_days,
            'rotationPending': snapshot.rotation_pending,
            'identity': identity_fingerprint,
        }
        now = utc_now()
        due = self._last_at is None or (now - self._last_at).total_seconds() >= HEARTBEAT_SECONDS
        if body == self._last and not (due and snapshot.state is not State.DISABLED):  # nothing reads a disabled heartbeat
            return
        self._db.set_setting(STATUS_SETTING, json.dumps({**body, 'observedAt': now.strftime(ISO_FORMAT)}))
        self._last, self._last_at = body, now


def _fresh(stamp, seconds) -> bool:
    parsed = parse_iso_utc(stamp)
    return parsed is not None and (utc_now() - parsed).total_seconds() <= seconds


def _expires_at(last_connected_at, idle_expiry_days):
    parsed = parse_iso_utc(last_connected_at)
    if parsed is None or not isinstance(idle_expiry_days, int) or idle_expiry_days <= 0:
        return None
    return (parsed + timedelta(days=idle_expiry_days)).strftime(ISO_FORMAT)


def rotation_view(db) -> dict | None:
    """The latest rotation request and its outcome, without the request id."""
    row = _load(db, ROTATE_SETTING)
    if not row:
        return None
    status = row.get('status')
    if status in ('pending', 'running') and not _fresh(row.get('requestedAt'), REQUEST_EXPIRY_SECONDS):
        status = 'done'
        row = {**row, 'outcome': 'failed', 'reason': 'expired'}
    return {
        'status': status,
        'outcome': row.get('outcome'),
        'reason': row.get('reason'),
        'requestedAt': row.get('requestedAt'),
        'finishedAt': row.get('finishedAt'),
    }


def _state(row, enabled) -> str:
    if not enabled:
        return State.DISABLED.value
    if not _fresh(row.get('observedAt'), STALE_SECONDS):
        return UNKNOWN
    if row.get('state') == State.DISABLED.value:
        return State.CONNECTING.value  # enabled, leader has not reconciled yet
    return row.get('state', UNKNOWN)


def current_state(db, enabled) -> str:
    """Just the connection state of status_view."""
    return _state(_load(db, STATUS_SETTING), enabled)


def status_view(db, enabled, identity_exists) -> dict:
    """The connection status any worker reports; no secret, token or digest leaves here."""
    row = _load(db, STATUS_SETTING)
    last_connected = row.get('lastConnectedAt')
    days = row.get('idleExpiryDays')
    return {
        'state': _state(row, enabled),
        'lastError': row.get('lastError') if enabled else None,
        'lastConnectedAt': last_connected,
        'idleExpiryDays': days,
        'rotationPending': bool(row.get('rotationPending')) and enabled,
        'expiresAt': _expires_at(last_connected, days) if identity_exists and not enabled else None,
        'rotation': rotation_view(db),
    }


def request_rotation(db) -> str:
    """Ask the leader to rotate: accepted, busy (one is already queued or running) or not_connected."""
    row = _load(db, STATUS_SETTING)
    if not (_fresh(row.get('observedAt'), STALE_SECONDS) and row.get('state') == State.CONNECTED.value):
        return 'not_connected'
    outcome = 'accepted'

    def create_or_reuse(raw):
        nonlocal outcome
        current = _parse(raw)
        if current.get('status') in ('pending', 'running') and _fresh(current.get('requestedAt'), REQUEST_EXPIRY_SECONDS):
            outcome = 'busy'
            return raw
        return json.dumps({'requestId': uuid.uuid4().hex, 'status': 'pending', 'requestedAt': utc_now_iso()})

    db.merge_setting(ROTATE_SETTING, create_or_reuse)
    return outcome


def rotation_requested(raw) -> bool:
    """True when the stored rotation row is a request waiting for the leader."""
    return _parse(raw).get('status') == 'pending'


def claim_rotation(db) -> str | None:
    """Leader side: move a pending request to running and return its id, or None."""
    raw = db.get_setting(ROTATE_SETTING)
    row = _parse(raw)
    if row.get('status') != 'pending':
        return None
    claimed = json.dumps({**row, 'status': 'running'})
    return row.get('requestId') if db.replace_setting_if_equal(ROTATE_SETTING, raw, claimed) == claimed else None


def finish_rotation(db, request_id, outcome, reason) -> None:
    """Leader side: record the result of the request it claimed."""
    def done(raw):
        row = _parse(raw)
        if row.get('requestId') != request_id:
            return raw or ''
        return json.dumps({**row, 'status': 'done', 'outcome': outcome, 'reason': reason,
                           'finishedAt': utc_now_iso()})

    db.merge_setting(ROTATE_SETTING, done)


def request_reconnect(db) -> None:
    """Ask the leader to reconnect (a healthy connection is kept); repeated requests collapse into one."""
    db.set_setting(RECONNECT_SETTING, json.dumps({'requestId': uuid.uuid4().hex, 'requestedAt': utc_now_iso()}))


def claim_reconnect(db) -> bool:
    """Leader side: consume a fresh reconnect request; a stale one is dropped unserved."""
    raw = db.get_setting(RECONNECT_SETTING)
    if not raw:
        return False
    row = _parse(raw)
    claimed = db.clear_setting_if_equal(RECONNECT_SETTING, raw)
    return claimed and _fresh(row.get('requestedAt'), REQUEST_EXPIRY_SECONDS)
