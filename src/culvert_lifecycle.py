"""Runs the Culvert client in the background leader and follows the enable and server URL settings."""
import functools
import logging
import threading

from culvert_client import CulvertClient
from culvert_dispatch import dispatch
from culvert_identity import IdentityState, load_identity
from culvert_status import CulvertStatus, Snapshot, State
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


class CulvertService:
    """Reconciles the running client with the settings; never creates or repairs identity values."""

    def __init__(self, app, db, *, status: CulvertStatus = STATUS, client_factory=CulvertClient):
        self._app = app
        self._db = db
        self._status = status
        self._factory = client_factory
        self._client = None
        self._key = None
        self._lock = threading.Lock()
        self._closed = False

    def reconcile(self):
        with self._lock:
            if not self._closed:
                self._reconcile()

    def _reconcile(self):
        if not self._db.get_setting_bool(ENABLED_SETTING, False):
            self._stop_client()
            self._status.set(State.DISABLED)
            return
        result = load_identity(self._db)
        if result.state is not IdentityState.OK:
            self._stop_client()
            self._status.set(State.ADDRESS_LOST, f'identity_{result.state.value}')
            return
        url = self._db.get_setting(SERVER_URL_SETTING) or CULVERT_DEFAULT_SERVER_URL
        key = (url, result.identity)
        if self._client is not None and key == self._key:
            return
        self._stop_client()
        dispatcher = functools.partial(dispatch, self._app, self._db, result.identity.slug_key)
        try:
            client = self._factory(url, result.identity, dispatcher, status=self._status)
        except ValueError:
            self._status.set(State.OFFLINE, 'bad_url')
            return
        self._client, self._key = client, key
        client.start()

    def stop(self):
        """Stop the client for good; later reconciles do nothing."""
        with self._lock:
            self._closed = True
            self._stop_client()

    def _stop_client(self):
        client, self._client, self._key = self._client, None, None
        if client is not None:
            client.stop()


def culvert_loop(app, db, shutdown_event, service=None):
    """Thread target for the leader: poll the settings and keep one client in step with them."""
    global _active
    service = service or CulvertService(app, db)
    with _active_lock:
        _active = service
    while not shutdown_event.is_set():
        try:
            service.reconcile()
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
