"""Runs the Culvert client in the background leader and follows the enable and server URL settings."""
import contextlib
import functools
import logging
import threading

from culvert_client import CulvertClient, RotationOutcome, RotationResult
from culvert_dispatch import dispatch
from culvert_identity import ROUTE_TOKEN_KEY, IdentityState, load_identity
from culvert_status import CulvertStatus, State
import culvert_status_store as store
from culvert_urls import culvert_state
from utils.culvert_defaults import SettingRows

logger = logging.getLogger('podcast.culvert')

POLL_SECONDS = 5
SETTINGS_PREFIX = 'culvert_'

STATUS = CulvertStatus()
_active_lock = threading.Lock()
_active = None


class CulvertService:
    """Reconciles the running client with the settings; never creates or repairs identity values."""

    def __init__(self, app, db, *, status: CulvertStatus = STATUS, client_factory=CulvertClient):
        self._app = app
        self._db = db
        self._status = status
        self._factory = client_factory
        self._client = None
        self._url = None
        self._lock = threading.Lock()
        self._closed = False
        self._publisher = store.StatusPublisher(db)
        self._fingerprint = None
        self._seen_token = None
        self._rotation_thread = None

    def reconcile(self):
        """Follow the settings; returns the culvert_ rows it read, or None once stopped."""
        with self._lock:
            if not self._closed:
                return self._reconcile()
        return None

    def tick(self):
        """One leader iteration, on one read of the culvert_ rows: follow the settings, publish, serve requests."""
        rows = self.reconcile() or SettingRows(self._db.settings_with_prefix(SETTINGS_PREFIX))
        self._publisher.publish(self._status.snapshot(), self._fingerprint)
        self._serve_rotation_request(rows.get_setting(store.ROTATE_SETTING))
        if rows.get_setting(store.RECONNECT_SETTING) and store.claim_reconnect(self._db):
            self.reconnect_now()

    def reconnect_now(self):
        """Wake the current client out of its backoff; nothing when none is running."""
        with self._lock:
            client = self._client
        if client is not None:
            client.reconnect_now()

    def restore_history(self):
        """Seed the last connect time from the stored status so it survives a restart."""
        result = load_identity(self._db)
        self._fingerprint = store.fingerprint(result.identity)
        self._status.restore(*store.load_history(self._db, self._fingerprint))

    def _track_identity(self, result):
        """Forget the connection history once the address it belongs to is replaced or removed."""
        current = store.fingerprint(result.identity)
        replaced = current is not None or result.state is IdentityState.MISSING
        if self._fingerprint is not None and replaced and current != self._fingerprint:
            self._status.forget_connection()
        if replaced:
            self._fingerprint = current

    def _serve_rotation_request(self, raw):
        if (self._rotation_thread is not None and self._rotation_thread.is_alive()
                or not store.rotation_requested(raw)):
            return
        request_id = store.claim_rotation(self._db)
        if request_id is None:
            return
        self._rotation_thread = threading.Thread(
            target=self._run_rotation, args=(request_id,), name='culvert-rotation', daemon=True)
        self._rotation_thread.start()

    def _run_rotation(self, request_id):
        try:
            result = self.rotate_secret()
            outcome, reason = result.outcome.value, result.reason
        except Exception:
            logger.exception('Culvert secret rotation failed')
            outcome, reason = RotationOutcome.FAILED.value, 'internal_error'
        store.finish_rotation(self._db, request_id, outcome, reason)

    def _read(self, client):
        """The culvert_ rows and the running client's identity, read together under its guard."""
        # a rotation updates the stored and the client's identity under this guard, so they are compared as one
        with client.identity_guard if client is not None else contextlib.nullcontext():
            rows = SettingRows(self._db.settings_with_prefix(SETTINGS_PREFIX))
            running = client.identity if client is not None else None
        return rows, running

    def _track_while_off(self, rows):
        """While off, decrypt the identity only when the stored route token changed."""
        token = rows.get_setting(ROUTE_TOKEN_KEY)
        if token and self._fingerprint is not None and token == self._seen_token:
            return
        self._track_identity(load_identity(self._db, rows))
        self._seen_token = token

    def _reconcile(self):
        client = self._client
        rows, running = self._read(client)
        state = culvert_state(self._db, rows)
        if not state.enabled:
            self._track_while_off(rows)
            self._stop_client()
            self._status.set(State.DISABLED)
            return rows
        result = state.identity
        self._track_identity(result)
        if result.state is not IdentityState.OK:
            self._stop_client()
            self._status.set(State.ADDRESS_LOST, f'identity_{result.state.value}')
        elif not state.url_valid:
            self._stop_client()
            self._status.set(State.OFFLINE, 'bad_url')
        elif client is None or state.server_url != self._url or result.identity != running:
            self._start_client(state.server_url, result.identity)
        return rows

    def _start_client(self, url, identity):
        self._stop_client()
        dispatcher = functools.partial(dispatch, self._app, self._db, identity.slug_key)
        try:
            client = self._factory(url, identity, dispatcher, status=self._status, db=self._db)
        except ValueError:
            self._status.set(State.OFFLINE, 'bad_url')
            return
        self._client, self._url = client, url
        client.start()

    def rotate_secret(self) -> RotationResult:
        """Rotate on the current client; the wait for the relay happens outside the reconcile lock."""
        with self._lock:
            client = self._client
        if client is None:
            return RotationResult(RotationOutcome.NOT_CONNECTED, 'not_running')
        return client.rotate_secret()

    def stop(self):
        """Stop the client for good; later reconciles do nothing."""
        with self._lock:
            self._closed = True
            self._stop_client()

    def _stop_client(self):
        client, self._client, self._url = self._client, None, None
        if client is not None:
            client.stop()


def culvert_loop(app, db, shutdown_event, service=None):
    """Thread target for the leader: poll the settings and keep one client in step with them."""
    global _active
    service = service or CulvertService(app, db)
    with _active_lock:
        _active = service
    try:
        service.restore_history()
    except Exception:
        logger.exception('Culvert status history restore failed')
    while not shutdown_event.is_set():
        db.clear_leaked_transaction(logger, 'culvert lifecycle')  # a swallowed write failure can leave one open (#566)
        try:
            service.tick()
        except Exception:
            logger.exception('Culvert lifecycle iteration failed')
        shutdown_event.wait(POLL_SECONDS)
    service.stop()


def stop_active():
    """Close the relay socket now; called as shutdown starts."""
    with _active_lock:
        service = _active
    if service is not None:
        service.stop()
