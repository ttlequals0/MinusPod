"""MINUSPOD_LOG_FILE adds a rotating file handler beside the console one."""
import logging
import logging.handlers

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('log_file_test_')

import main_app  # noqa: E402


@pytest.fixture
def root_restored():
    root = logging.getLogger()
    saved = (list(root.handlers), root.level)
    yield root
    root.handlers[:] = saved[0]
    root.setLevel(saved[1])


def _file_handlers(root):
    return [h for h in root.handlers if isinstance(h, logging.handlers.RotatingFileHandler)]


@pytest.fixture
def run_setup(monkeypatch, root_restored):
    def run():
        monkeypatch.setattr(main_app, '_logging_configured', False)
        main_app.setup_logging()
        return root_restored
    yield run
    main_app._logging_configured = True


def test_unset_adds_no_file_handler(monkeypatch, run_setup):
    monkeypatch.delenv('MINUSPOD_LOG_FILE', raising=False)
    assert _file_handlers(run_setup()) == []


def test_set_adds_rotating_handler_with_console_formatter(monkeypatch, tmp_path, run_setup):
    target = tmp_path / 'nested' / 'app.log'
    monkeypatch.setenv('MINUSPOD_LOG_FILE', str(target))
    monkeypatch.setenv('GUNICORN_WORKERS', '1')
    root = run_setup()
    (handler,) = _file_handlers(root)
    console = next(h for h in root.handlers if type(h) is logging.StreamHandler)
    assert (handler.maxBytes, handler.backupCount) == (10 * 1024 * 1024, 5)
    assert type(handler.formatter) is type(console.formatter)
    assert [type(f) for f in handler.filters] == [type(f) for f in console.filters]
    logging.getLogger('podcast.test').info('hello file')
    handler.flush()
    assert 'hello file' in target.read_text()


def test_unopenable_file_falls_back_to_console(monkeypatch, tmp_path, run_setup):
    blocker = tmp_path / 'blocker'
    blocker.write_text('x')
    monkeypatch.setenv('MINUSPOD_LOG_FILE', str(blocker / 'app.log'))
    assert _file_handlers(run_setup()) == []


def test_multiple_workers_warn_about_rotation(monkeypatch, tmp_path, run_setup):
    target = tmp_path / 'app.log'
    monkeypatch.setenv('MINUSPOD_LOG_FILE', str(target))
    monkeypatch.setenv('GUNICORN_WORKERS', '2')
    (handler,) = _file_handlers(run_setup())
    handler.flush()
    assert 'rotation is not coordinated' in target.read_text()
