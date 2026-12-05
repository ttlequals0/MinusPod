"""The pattern server never blocks, pauses or fails episode processing."""
import ast
import pathlib
import threading
import time

import pytest

import community_client
import community_consent
import community_hold
import community_outbox
import community_sync_engine as engine
import rate_limit_hold
import secrets_crypto
from api import status
from database import Database

SRC = pathlib.Path(__file__).resolve().parents[2] / 'src'
FUTURE = '2099-01-01T00:00:00Z'
PROVIDERS = ('anthropic', 'openrouter', 'openai', 'ollama', 'whisper')
SLOTS = ('primary', 'secondary')


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    instance.set_setting('community_consent', 'contribute', is_default=False)
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


class Exploding:
    """Every call raises, like a network stack gone wrong."""

    def __getattr__(self, name):
        def call(*args, **kwargs):
            raise ConnectionError(f'{name} exploded')
        return call


def test_an_active_pattern_server_hold_pauses_nothing_in_the_queue(db):
    community_hold.record_hold(db, FUTURE)
    assert community_hold.active_hold(db)[0] == FUTURE
    assert rate_limit_hold.is_queue_paused(db) is False
    assert rate_limit_hold.get_any_active_hold(db) == (None, None)
    assert rate_limit_hold.any_hold_active(db) is False
    assert rate_limit_hold.active_held_pairs(db) == set()
    for provider in PROVIDERS:
        for slot in SLOTS:
            assert rate_limit_hold.is_queue_paused(db, provider, slot) is False
    block = status._build_hold_block(db)
    assert block['queuePaused'] is False and block['holdUntil'] is None and block['holdSince'] is None


def test_a_failing_client_changes_no_queue_state(db):
    community_hold.record_hold(db, FUTURE)
    summary = engine.sync_now(db, client=Exploding())
    assert 'error' in summary
    assert engine.sync_shows(db, client=Exploding())['failed'] == 0  # no feeds, nothing to look up
    assert rate_limit_hold.get_any_active_hold(db) == (None, None)
    assert status._build_hold_block(db)['queuePaused'] is False


class Hanging:
    def __init__(self):
        self.gate = threading.Event()

    def get_changes(self, base_url, since):
        self.gate.wait(5)
        return community_client.Result('error', None, None, None, 'late')

    def get_shows(self, base_url, prefix):
        self.gate.wait(5)
        return community_client.Result('error', None, None, None, 'late')


def test_the_sync_tick_returns_in_under_half_a_second_while_the_client_blocks(db):
    client = Hanging()
    started = time.monotonic()
    assert engine.community_sync_tick(db, client=client) == 'sync'
    assert time.monotonic() - started < 0.5
    client.gate.set()
    for thread in threading.enumerate():
        if thread.name == 'adsieve-sync':
            thread.join(timeout=10)


class HangingVotes:
    def __init__(self):
        self.gate = threading.Event()

    def vote(self, base_url, instance_id, community_id, body):
        self.gate.wait(5)
        return community_client.Result('error', None, None, None, 'late')


@pytest.mark.real_background('outbox_tick')
def test_the_outbox_tick_returns_in_under_half_a_second_while_the_client_blocks(db, monkeypatch):
    monkeypatch.setenv('MINUSPOD_MASTER_PASSPHRASE', 'test-pass-never-blocks')
    secrets_crypto.reset_cache()
    community_consent.store_instance_id(db, 'ab' * 32)
    db.enqueue_outbox('vote', '{"vote": "up"}', community_id='11111111-1111-4111-8111-111111111111')
    client = HangingVotes()
    started = time.monotonic()
    community_outbox.outbox_tick(db, client=client)
    assert time.monotonic() - started < 0.5
    assert rate_limit_hold.is_queue_paused(db) is False and status._build_hold_block(db)['queuePaused'] is False
    client.gate.set()
    for thread in threading.enumerate():
        if thread.name == 'adsieve-outbox':
            thread.join(timeout=10)
    secrets_crypto.reset_cache()


def _imports(path: pathlib.Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
        if isinstance(node, ast.Import):
            names.update(alias.name.split('.')[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split('.')[0])
            names.update(alias.name for alias in node.names)
    return names


def test_the_processing_pipeline_never_imports_the_pattern_server_modules():
    forbidden = {'community_client', 'community_sync_engine', 'community_outbox', 'community_hold', 'community_status'}
    files = [SRC / 'main_app' / 'processing.py', *sorted((SRC / 'main_app' / 'pipeline').glob('*.py'))]
    assert len(files) > 5
    for path in files:
        assert not _imports(path) & forbidden, path


def test_the_hold_keys_cannot_collide_with_queue_holds():
    assert not community_hold.HOLD_UNTIL_KEY.startswith('rate_limit_hold_until')
    assert not community_hold.HOLD_SINCE_KEY.startswith('rate_limit_hold')
