"""Culvert startup wiring in main_app: leader only, background threads only, closed on shutdown."""
import signal
import threading
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('culvert_startup_test_', reset_storage=True)

import culvert_lifecycle  # noqa: E402
import main_app  # noqa: E402
from culvert_status import State  # noqa: E402
from tests.helper_fake_culvert import wait_for  # noqa: E402
from tests.unit.test_culvert_lifecycle import FakeClient, FakeDb  # noqa: E402


@pytest.fixture
def loop_runs(monkeypatch):
    """Replace the loop with one that records its arguments and exits."""
    runs = []
    monkeypatch.setattr(culvert_lifecycle, 'culvert_loop', lambda *args: runs.append(args))
    return runs


def test_the_leader_starts_one_lifecycle_thread(monkeypatch, loop_runs):
    monkeypatch.setattr(main_app, '_background_threads_enabled', lambda: True)
    thread = main_app._start_culvert(True)
    thread.join(5)
    assert len(loop_runs) == 1 and loop_runs[0][:3] == (main_app.app, main_app.db, main_app.shutdown_event)


def test_a_follower_never_starts_one(monkeypatch, loop_runs):
    monkeypatch.setattr(main_app, '_background_threads_enabled', lambda: True)
    assert main_app._start_culvert(False) is None
    assert loop_runs == []


def test_no_background_threads_means_no_client(monkeypatch, loop_runs):
    """The demo snapshot backend and the test suite run with background threads off."""
    monkeypatch.setenv('MINUSPOD_BACKGROUND_THREADS', '0')
    assert main_app._start_culvert(True) is None
    assert loop_runs == []


def test_the_real_loop_starts_and_stops_a_client_with_the_settings(monkeypatch):
    db = FakeDb(enabled=False)
    svc = culvert_lifecycle.CulvertService(main_app.app, db, status=culvert_lifecycle.CulvertStatus(), client_factory=FakeClient)
    monkeypatch.setattr(culvert_lifecycle, 'POLL_SECONDS', 0.05)
    monkeypatch.setattr(culvert_lifecycle, 'CulvertService', lambda app, database: svc)
    monkeypatch.setattr(main_app, '_background_threads_enabled', lambda: True)
    shutdown = threading.Event()
    FakeClient.instances = []
    thread = threading.Thread(target=culvert_lifecycle.culvert_loop, args=(main_app.app, db, shutdown), name='test-culvert-loop')
    thread.start()
    try:
        wait_for(lambda: svc._status.snapshot().state is State.DISABLED, what='the disabled state')
        assert FakeClient.instances == []
        db.settings['culvert_enabled'] = 'true'
        wait_for(lambda: len(FakeClient.instances) == 1, what='the client to start')
        db.settings['culvert_server_url'] = 'https://other.example.com'
        wait_for(lambda: len(FakeClient.instances) == 2, what='the restart')
        db.settings['culvert_enabled'] = 'false'
        wait_for(lambda: FakeClient.instances[1].stopped == 1, what='the client to stop')
    finally:
        shutdown.set()
        thread.join(5)


def test_graceful_shutdown_closes_the_relay_socket_first(monkeypatch):
    main_app.shutdown_event.clear()
    monkeypatch.setattr(main_app, '_shutdown_started', False)
    monkeypatch.setattr(main_app, '_previous_signal_handlers', {})
    monkeypatch.setenv('MINUSPOD_SHUTDOWN_DRAIN_SECONDS', '0')
    monkeypatch.setattr(main_app.processing_queue, 'owned_active_run_ids', lambda: [])
    order = []
    monkeypatch.setattr(culvert_lifecycle, 'stop_active', lambda: order.append('culvert'))
    with patch.object(main_app, 'terminate_all', side_effect=lambda timeout: order.append('terminate')), \
            patch.object(main_app.transcription_helper, 'get_client'), pytest.raises(SystemExit):
        main_app.graceful_shutdown(signal.SIGTERM, None)
    main_app.shutdown_event.clear()
    assert order == ['culvert', 'terminate']
