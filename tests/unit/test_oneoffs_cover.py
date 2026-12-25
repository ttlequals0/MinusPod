import os
import sys
import tempfile
from unittest.mock import patch

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='oneoffs-cover-test-'))

from database.podcasts import ONEOFFS_SLUG
from utils.paths import ONEOFFS_ARTWORK_PATH, RECENTS_ARTWORK_PATH

RECENTS_BYTES = b'recents-default-cover'
ONEOFFS_BYTES = b'oneoffs-own-cover'


def _reset_gate(db, feeds):
    conn = db.get_connection()
    conn.execute('DELETE FROM schema_migrations WHERE name = ?', (feeds.ONEOFFS_COVER_GATE,))
    conn.commit()


@pytest.fixture
def env(app_client, tmp_path, monkeypatch):
    import main_app.feeds as feeds
    from main_app import db, storage
    recents, oneoffs = tmp_path / 'recents.png', tmp_path / 'oneoffs.png'
    recents.write_bytes(RECENTS_BYTES)
    oneoffs.write_bytes(ONEOFFS_BYTES)
    monkeypatch.setattr(feeds, 'RECENTS_ARTWORK_PATH', recents)
    monkeypatch.setattr(feeds, 'ONEOFFS_ARTWORK_PATH', oneoffs)
    db.delete_podcast(ONEOFFS_SLUG)
    _reset_gate(db, feeds)
    db.create_podcast(ONEOFFS_SLUG, 'youtube://one-offs', 'One-offs', feed_type='youtube')
    with patch.object(feeds, 'rebuild_served_rss') as rebuild, patch.object(feeds, 'invalidate_feed_cache') as inval:
        yield feeds, storage, rebuild, inval, oneoffs
    db.delete_podcast(ONEOFFS_SLUG)
    _reset_gate(db, feeds)


def _stored(storage):
    return storage.artwork_file(ONEOFFS_SLUG)[0].read_bytes()


def test_default_cover_replaced_once(env):
    feeds, storage, rebuild, inval, _ = env
    storage.save_artwork(ONEOFFS_SLUG, RECENTS_BYTES, 'image/png')
    assert feeds.replace_default_oneoffs_artwork() is True
    assert _stored(storage) == ONEOFFS_BYTES
    rebuild.assert_called_once_with(ONEOFFS_SLUG)
    inval.assert_called_once()
    assert feeds.replace_default_oneoffs_artwork() is False
    assert rebuild.call_count == 1


def test_user_cover_left_alone_and_a_later_default_is_not_touched(env):
    feeds, storage, rebuild, _, _ = env
    storage.save_artwork(ONEOFFS_SLUG, b'user-upload', 'image/png')
    assert feeds.replace_default_oneoffs_artwork() is False
    assert _stored(storage) == b'user-upload'
    rebuild.assert_not_called()
    storage.save_artwork(ONEOFFS_SLUG, RECENTS_BYTES, 'image/png')
    assert feeds.replace_default_oneoffs_artwork() is False
    assert _stored(storage) == RECENTS_BYTES


def test_missing_asset_is_noop_and_retries_later(env):
    feeds, storage, _, _, oneoffs = env
    storage.save_artwork(ONEOFFS_SLUG, RECENTS_BYTES, 'image/png')
    oneoffs.unlink()
    assert feeds.replace_default_oneoffs_artwork() is False
    assert _stored(storage) == RECENTS_BYTES
    oneoffs.write_bytes(ONEOFFS_BYTES)
    assert feeds.replace_default_oneoffs_artwork() is True


def test_no_feed_is_noop_and_looks_again_later(env):
    feeds, storage, rebuild, _, _ = env
    from main_app import db
    db.delete_podcast(ONEOFFS_SLUG)
    with patch.object(storage, 'artwork_file', return_value=None):
        assert feeds.replace_default_oneoffs_artwork() is False
    rebuild.assert_not_called()
    recorded = db.get_connection().execute(
        'SELECT 1 FROM schema_migrations WHERE name = ?', (feeds.ONEOFFS_COVER_GATE,)).fetchone()
    assert recorded is None


def test_failure_does_not_raise(env):
    feeds, storage, _, _, _ = env
    storage.save_artwork(ONEOFFS_SLUG, RECENTS_BYTES, 'image/png')
    with patch.object(storage, 'save_artwork', side_effect=OSError('disk')):
        assert feeds.replace_default_oneoffs_artwork() is False


def test_new_feed_gets_oneoffs_cover(app_client):
    from api import get_database, get_storage
    from api.youtube import _create_oneoffs_feed
    db = get_database()
    db.delete_podcast(ONEOFFS_SLUG)
    with app_client.application.test_request_context():
        assert _create_oneoffs_feed(db, 'One-offs') is True
    assert get_storage().artwork_file(ONEOFFS_SLUG)[0].read_bytes() == ONEOFFS_ARTWORK_PATH.read_bytes()
    assert ONEOFFS_ARTWORK_PATH.read_bytes() != RECENTS_ARTWORK_PATH.read_bytes()
    db.delete_podcast(ONEOFFS_SLUG)
