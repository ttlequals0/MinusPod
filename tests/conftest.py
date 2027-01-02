"""Shared pytest fixtures for podcast server tests."""
import logging
import os
import pkgutil
import re
import sys
import tempfile
import shutil
import threading
import pytest

# Add src to path for imports
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'src'))

# New installs default Authenticated feeds on; the suite's fresh databases keep the old open default.
os.environ.setdefault('FEED_AUTH_ENABLED', 'false')

from tests import credential_scrub  # noqa: F401  (scrubs provider credentials on import)
from database import Database
import secrets_crypto
from llm_client import clear_settings_cache
from storage import Storage
from tests.model_guard import _no_real_model_loads  # noqa: F401  (autouse fixture)
from tests import network_guard
from tests.background_stubs import _no_background_thread_work  # noqa: F401  (autouse fixture)
from tests.network_guard import (  # noqa: F401  (autouse fixtures and session hooks)
    _no_real_network, _offline_ssrf_resolution, _unreachable_default_adsieve_url,
    pytest_sessionfinish, pytest_terminal_summary, pytest_testnodedown,
)


_REPO_TEXT_RE = re.compile(
    r"docs/|\.md['\"]|README|CHANGELOG|openapi\.yaml|frontend/|design-guide|admin-dashboard"
    r"|Dockerfile|\.github|entrypoint|\.dockerignore|static/ui|repo_text"
)
_repo_text_cache = {}


def references_repo_text(source):
    """True when the module source mentions repo files outside src that a docs or UI change can break."""
    return bool(_REPO_TEXT_RE.search(source))


def pytest_collection_modifyitems(config, items):
    for item in items:
        path = str(item.fspath)
        if path not in _repo_text_cache:
            try:
                with open(path, encoding='utf-8') as f:
                    _repo_text_cache[path] = references_repo_text(f.read())
            except OSError:
                _repo_text_cache[path] = True
        if _repo_text_cache[path]:
            item.add_marker(pytest.mark.repo_text)


_GUNICORN_LOGGERS = ('gunicorn.error', 'gunicorn.access')
_pytest_excepthooks = None


@pytest.hookimpl(trylast=True)
def pytest_configure(config):
    config.addinivalue_line('markers', 'allow_network: the test may open sockets to non-loopback hosts')
    config.addinivalue_line(
        'markers', 'real_background(*names): keep the named thread work real (see tests/background_stubs.py); no names keeps all')
    network_guard.install()
    # After pytest's own threading.excepthook is in place, before collection imports the app.
    global _pytest_excepthooks
    _pytest_excepthooks = (threading.excepthook, sys.excepthook)


def _restore_excepthooks():
    if _pytest_excepthooks is not None:
        threading.excepthook, sys.excepthook = _pytest_excepthooks


def pytest_collection_finish(session):
    # Importing main_app routes uncaught exceptions to logging, which hides a thread failure from pytest.
    _restore_excepthooks()


@pytest.fixture
def stub_fingerprinting(monkeypatch):
    """fpcalc found, generation stubbed: no audio is decoded."""
    from audio_fingerprinter import AudioFingerprint, AudioFingerprinter
    calls = []

    def generate(self, audio_path, start=0, duration=None):
        calls.append((audio_path, start, duration))
        return AudioFingerprint(fingerprint=f'AQAA{start}', duration=duration)
    monkeypatch.setattr(AudioFingerprinter, '_find_fpcalc', lambda self: '/usr/bin/fpcalc')
    monkeypatch.setattr(AudioFingerprinter, 'generate_fingerprint', generate)
    return calls


@pytest.fixture
def held_widen_sixty(monkeypatch):
    """held_widen_seconds reads 60 on every Database."""
    real = Database.get_setting
    monkeypatch.setattr(
        Database, 'get_setting',
        lambda self, key: '60' if key == 'held_widen_seconds' else real(self, key))


@pytest.fixture(autouse=True)
def _keep_pytest_excepthooks():
    yield
    _restore_excepthooks()


# Third-party threads a test cannot own; matched on the thread name prefix.
_THREAD_ALLOWLIST = (
    'pytest_timeout',  # pytest-timeout's watchdog
    'ThreadPoolExecutor',  # stdlib pools owned by third-party clients
    'asyncio_',  # event-loop helpers of third-party clients
)
_THREAD_JOIN_TIMEOUT_S = 5.0


@pytest.fixture(autouse=True)
def _linux_first_run_backend(monkeypatch):
    """Platform defaults (first-run backend, data and cache dirs) behave as on Linux whatever the host; darwin tests opt in."""
    from utils import host
    monkeypatch.setattr(host, 'is_macos', lambda: False)


@pytest.fixture(autouse=True)
def _no_generated_encryption_key():
    """App import on a fresh test database generates a key file; tests that need one create it themselves."""
    secrets_crypto.key_file_path().unlink(missing_ok=True)
    secrets_crypto.reset_cache()
    yield


@pytest.fixture
def encrypted_db(temp_db, monkeypatch):
    """temp_db with a master passphrase set, so secrets can be stored and read."""
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-encrypted-db')
    secrets_crypto.reset_cache()
    yield temp_db
    secrets_crypto.reset_cache()


@pytest.fixture(autouse=True)
def _no_leaked_threads():
    """Fail a test that leaves a thread it started running, naming the thread."""
    before = set(threading.enumerate())
    yield
    leaked = []
    for thread in threading.enumerate():
        if thread in before or thread is threading.current_thread() or thread.name.startswith(_THREAD_ALLOWLIST):
            continue
        thread.join(timeout=_THREAD_JOIN_TIMEOUT_S)
        if thread.is_alive():
            leaked.append(f"{thread.name} (daemon={thread.daemon})")
    if leaked:
        pytest.fail(f"test left threads running: {', '.join(leaked)}", pytrace=False)


@pytest.fixture(autouse=True)
def _reset_gunicorn_loggers():
    """pytest attaches its capture handlers to every non-propagating logger, so gunicorn's must not outlive a test."""
    yield
    for name in _GUNICORN_LOGGERS:
        log = logging.Logger.manager.loggerDict.get(name)
        if isinstance(log, logging.Logger):
            for handler in [h for h in log.handlers if getattr(h, '_gunicorn', False)]:
                log.removeHandler(handler)
            log.propagate = True
            log.setLevel(logging.NOTSET)


def _restore_loaded_app_singletons():
    app_module = sys.modules.get('main_app')
    app_db = getattr(app_module, 'db', None) if app_module else None
    app_storage = getattr(app_module, 'storage', None) if app_module else None
    if app_db is not None:
        Database._instance = app_db
    if app_storage is not None:
        Storage._instance = app_storage


def _new_isolated_database(data_dir):
    db = object.__new__(Database)
    db._initialized = False
    Database.__init__(db, data_dir=data_dir)
    return db


@pytest.fixture(autouse=True)
def _align_loaded_app_singletons():
    """Keep constructor lookups aligned with imported app references."""
    _restore_loaded_app_singletons()
    yield
    _restore_loaded_app_singletons()


@pytest.fixture(autouse=True)
def _isolate_reviewer_calibration(request, monkeypatch, _reset_rate_limiter):
    """Only scheduler tests may start automatic calibration workers."""
    settings_module = sys.modules.get('api.settings')
    if settings_module is not None and 'calibration_runs' not in request.fixturenames:
        monkeypatch.setattr(settings_module.ad_detection, 'trigger_reviewer_calibration', lambda *args: None)


@pytest.fixture
def no_feed_fetch(monkeypatch):
    """Feed fetches return their failure shape instead of requesting the feed host."""
    import rss_parser
    monkeypatch.setattr(rss_parser.RSSParser, 'fetch_feed', lambda self, *a, **k: None)

    def conditional_failure(self, *args, meta=None, **kwargs):
        if meta is not None:
            meta.clear()
            meta.update(kind='connection', detail='Feed fetch blocked in tests')
        return None, None, None

    monkeypatch.setattr(rss_parser.RSSParser, 'fetch_feed_conditional', conditional_failure)


@pytest.fixture
def temp_dir():
    """Create a temporary directory for test data."""
    tmpdir = tempfile.mkdtemp(prefix='podcast_test_')
    yield tmpdir
    shutil.rmtree(tmpdir, ignore_errors=True)


@pytest.fixture
def temp_db(temp_dir):
    """Create a temporary database and restore the prior singleton."""
    previous = Database._instance
    db = _new_isolated_database(temp_dir)
    Database._instance = db
    yield db

    Database._instance = previous
    # The LLM settings cache is keyed by setting name only, so it outlives the database it read.
    clear_settings_cache()


@pytest.fixture
def storage(temp_db, tmp_path):
    """A fresh Storage on the temporary database; the singleton is reset around it."""
    from storage import Storage
    Storage._instance = None
    s = Storage(str(tmp_path))
    s._artwork_failure_cache.clear()
    yield s
    Storage._instance = None


@pytest.fixture
def patch_settings_db(temp_db, monkeypatch):
    """Point get_database at temp_db in every api.settings group module."""
    import api.settings
    for info in pkgutil.iter_modules(api.settings.__path__):
        module = getattr(api.settings, info.name, None)
        if hasattr(module, 'get_database'):
            monkeypatch.setattr(module, 'get_database', lambda: temp_db)
    return temp_db


def _settings_snapshot(db):
    rows = db.get_connection().execute("SELECT key, value, is_default FROM settings").fetchall()
    return {row['key']: (row['value'], bool(row['is_default'])) for row in rows}


# Lazily created key material: device_tokens ciphertext outlives a reverted salt row.
_KEPT_SETTING_KEYS = frozenset({'provider_crypto_salt'})


def revert_leaked_settings(db, before, after):
    """Put the settings table from `after` back to the `before` snapshot, except key material."""
    for key, (value, is_default) in before.items():
        if key not in _KEPT_SETTING_KEYS and after.get(key) != (value, is_default):
            db.set_setting(key, value, is_default)
    for key in after.keys() - before.keys() - _KEPT_SETTING_KEYS:
        db.clear_setting(key)


@pytest.fixture(autouse=True)
def _undo_leaked_settings():
    """Revert setting writes a test leaves behind: tests share one database,
    and under xdist a leaked value lands in another module's assertion."""
    db = Database._instance
    try:
        before = _settings_snapshot(db) if db is not None else None
    except Exception:
        before = None
    yield
    if before is None:
        return
    try:
        after = _settings_snapshot(db)
    except Exception:
        return
    revert_leaked_settings(db, before, after)
    clear_settings_cache()


@pytest.fixture
def preserve_setting():
    """Factory: snapshot a global setting's value and is_default, restore after.
    A leaked global value decides another module's assertion."""
    saved = []

    def _preserve(key):
        db = Database()
        row = db.get_connection().execute(
            "SELECT value, is_default FROM settings WHERE key = ?", (key,)).fetchone()
        saved.append((db, key, row))

    yield _preserve

    for db, key, row in reversed(saved):
        if row is None:
            db.clear_setting(key)
        else:
            db.set_setting(key, row['value'], bool(row['is_default']))


@pytest.fixture
def sample_transcript():
    """Sample transcript with ad segments for testing."""
    return [
        {'start': 0.0, 'end': 10.0, 'text': 'Welcome to the podcast.'},
        {'start': 10.0, 'end': 20.0, 'text': 'Today we have a great episode.'},
        {'start': 20.0, 'end': 30.0, 'text': 'But first, a word from our sponsors.'},
        {'start': 30.0, 'end': 45.0, 'text': 'This episode is brought to you by BetterHelp.'},
        {'start': 45.0, 'end': 60.0, 'text': 'Visit betterhelp.com/podcast for 10 percent off.'},
        {'start': 60.0, 'end': 75.0, 'text': 'BetterHelp is online therapy that fits your schedule.'},
        {'start': 75.0, 'end': 90.0, 'text': 'That is betterhelp.com/podcast.'},
        {'start': 90.0, 'end': 100.0, 'text': 'Alright, back to the show.'},
        {'start': 100.0, 'end': 200.0, 'text': 'So as I was saying about the topic...'},
        {'start': 200.0, 'end': 300.0, 'text': 'More content here about the episode topic.'},
    ]


@pytest.fixture
def mock_podcast(temp_db):
    """Create a test podcast in the database."""
    slug = 'test-podcast'
    source_url = 'https://example.com/feed.xml'
    title = 'Test Podcast'

    temp_db.create_podcast(slug, source_url, title)
    podcast = temp_db.get_podcast_by_slug(slug)

    return podcast


@pytest.fixture
def mock_episode(temp_db, mock_podcast):
    """Create a test episode in the database."""
    slug = mock_podcast['slug']
    episode_id = 'test-episode-001'

    temp_db.upsert_episode(
        slug,
        episode_id,
        original_url='https://example.com/episode.mp3',
        title='Test Episode',
        status='pending'
    )

    episode = temp_db.get_episode(slug, episode_id)
    return episode


@pytest.fixture
def app_client():
    """Flask test client for API integration tests."""
    hooks = (threading.excepthook, sys.excepthook)
    # Import here to avoid circular imports and allow test isolation
    from main_app import app
    threading.excepthook, sys.excepthook = hooks

    app.config['TESTING'] = True
    app.config['DEBUG'] = False

    with app.test_client() as client:
        yield client


@pytest.fixture
def no_served_rebuild():
    """Stub the served-feed rebuilds a feed PATCH, finalize or settings change triggers; yields the mocks."""
    from types import SimpleNamespace
    from unittest.mock import patch

    with patch('main_app.feeds.refresh_rss_feed') as refresh, \
         patch('main_app.feeds.rebuild_all_served_feeds', create=True) as rebuild_all, \
         patch('recents_feed.rebuild_recents_feed') as recents:
        yield SimpleNamespace(refresh_rss_feed=refresh, rebuild_all_served_feeds=rebuild_all,
                              rebuild_recents_feed=recents)


@pytest.fixture(autouse=True)
def _reset_rss_circuit_breakers():
    """Clear the host-keyed RSS breaker registry between tests.

    The registry is module-global, so a failed fetch in one test can open a host's
    breaker and make an unrelated test's fetch bail before its mocks run.
    """
    yield
    try:
        import rss_parser
        rss_parser._rss_circuit_breakers.clear()
    except ImportError:
        pass


@pytest.fixture(autouse=True)
def _reset_warned_invalid_values():
    """Clear the dedup set of already-warned bad setting values between tests:
    module-global by design, so one test's bad value cannot silently suppress
    a later test's warning assertion for the same value."""
    yield
    try:
        import database.settings as settings_mod
        settings_mod._warned_invalid_values.clear()
    except ImportError:
        pass


@pytest.fixture(autouse=True)
def _reset_rate_limiter():
    """Clear in-memory limiter counters before each test."""
    try:
        from api import limiter
        limiter.reset()
    except Exception:
        # Limiter may not be initialised yet when the first test of a
        # module runs (Flask app import is lazy). Safe to skip.
        pass
    yield
