"""Runs the Culvert client in the background leader and follows the enable and server URL settings."""
import contextlib
import functools
import logging
import threading

from culvert_client import CulvertClient, RotationOutcome, RotationResult
from culvert_dispatch import dispatch
from culvert_identity import IdentityState, load_identity
from culvert_status import CulvertStatus, Snapshot, State
import culvert_status_store as store
from utils.culvert_defaults import CULVERT_DEFAULT_SERVER_URL

logger = logging.getLogger('podcast.culvert')

POLL_SECONDS = 5
ENABLED_SETTING = 'culvert_enabled'
SERVER_URL_SETTING = 'culvert_server_url'

STATUS = CulvertStatus()
_active_lock = threading.Lock()
_active = None


def status_snapshot() -> Snapshot:
    """The connection state for the status API."""
    return STATUS.snapshot()


def rotate_secret() -> RotationResult:
    """Rotate the instance secret on the running client; not_connected when none is running."""
    with _active_lock:
        service = _active
    if service is None:
        return RotationResult(RotationOutcome.NOT_CONNECTED, 'not_running')
    return service.rotate_secret()


def reconnect_now() -> None:
    """Ask the running client to reconnect at once; a no-op when none is running."""
    with _active_lock:
        service = _active
    if service is not None:
        service.reconnect_now()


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
        self._rotation_thread = None

    def reconcile(self):
        with self._lock:
            if not self._closed:
                self._reconcile()

    def tick(self):
        """One leader iteration: follow the settings, publish the status, serve a queued rotation or reconnect."""
        self.reconcile()
        self._publisher.publish(self._status.snapshot(), self._fingerprint)
        self._serve_rotation_request()
        if store.claim_reconnect(self._db):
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

    def _serve_rotation_request(self):
        if self._rotation_thread is not None and self._rotation_thread.is_alive():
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

    def _reconcile(self):
        if not self._db.get_setting_bool(ENABLED_SETTING, False):
            self._track_identity(load_identity(self._db))
            self._stop_client()
            self._status.set(State.DISABLED)
            return
        client = self._client
        # a rotation updates the stored and the client's identity under this guard, so they are compared as one
        with client.identity_guard if client is not None else contextlib.nullcontext():
            result = load_identity(self._db)
            running = client.identity if client is not None else None
        self._track_identity(result)
        if result.state is not IdentityState.OK:
            self._stop_client()
            self._status.set(State.ADDRESS_LOST, f'identity_{result.state.value}')
            return
        url = self._db.get_setting(SERVER_URL_SETTING) or CULVERT_DEFAULT_SERVER_URL
        if client is not None and url == self._url and result.identity == running:
            return
        self._stop_client()
        dispatcher = functools.partial(dispatch, self._app, self._db, result.identity.slug_key)
        try:
            client = self._factory(url, result.identity, dispatcher, status=self._status, db=self._db)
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
