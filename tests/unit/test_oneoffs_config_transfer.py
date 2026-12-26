import pytest

import audiobookshelf_sync
import config_transfer
import gpodder_sync
from config_transfer import ConfigTransferError
from database.podcasts import ONEOFF_KIND, ONEOFFS_SLUG
from tests.sync_helpers import sync_db
from utils.opml import build_opml_xml

SOURCE = f'youtube://{ONEOFF_KIND}/{ONEOFFS_SLUG}'
BASE = 'https://pods.example.com'


@pytest.fixture
def db(tmp_path, monkeypatch):
    yield from sync_db(
        tmp_path, monkeypatch, passphrase='test-pass-oneoffs', base_url=BASE,
        settings={'gpodder_enabled': 'true', 'gpodder_server_url': 'https://sync.example.com',
                  'gpodder_username': 'alice'},
        secrets={'gpodder_password': 'pw'})


def _create_oneoffs(db, prefix=0):
    db.create_podcast(ONEOFFS_SLUG, SOURCE, 'One-offs', feed_type='youtube')
    db.update_podcast(ONEOFFS_SLUG, youtube_source_kind=ONEOFF_KIND, youtube_source_id=ONEOFFS_SLUG,
                      only_expose_processed_episodes=1, title_prefix_author=prefix)


def _document(*feeds):
    return {
        'format': config_transfer.FORMAT, 'formatVersion': config_transfer.FORMAT_VERSION,
        'appVersion': '2.105.9', 'exportedAt': '2026-12-24T00:00:00+00:00',
        'containsSecrets': True, 'settings': {}, 'feeds': list(feeds),
    }


def _youtube_feed(slug, source, kind, source_id, **extra):
    return {'slug': slug, 'feedType': 'youtube',
            'settings': {'source_url': source, 'youtube_source_kind': kind,
                         'youtube_source_id': source_id, **extra}}


def _apply(db, document, monkeypatch):
    monkeypatch.setattr(config_transfer, '_after_feed_commit', lambda *_args: [])
    preview = config_transfer.build_preview(db, document, 'everything')
    config_transfer.apply_config(db, document, 'everything', None, preview['previewToken'])


def test_export_import_roundtrip_oneoffs(db, monkeypatch):
    _create_oneoffs(db, prefix=0)
    db.update_podcast(ONEOFFS_SLUG, author=ONEOFFS_SLUG, explicit=1)
    exported = config_transfer.export_config(db, '2.105.9')
    feed = next(f for f in exported['feeds'] if f['slug'] == ONEOFFS_SLUG)
    assert feed['feedType'] == 'youtube'
    assert feed['settings']['title_prefix_author'] == 0
    assert feed['settings']['youtube_source_kind'] == ONEOFF_KIND

    db.delete_podcast(ONEOFFS_SLUG)
    _apply(db, exported, monkeypatch)

    row = db.get_podcast_by_slug(ONEOFFS_SLUG)
    assert row['youtube_source_kind'] == ONEOFF_KIND and row['youtube_source_id'] == ONEOFFS_SLUG
    assert row['only_expose_processed_episodes'] == 1
    assert row['title_prefix_author'] == 0
    assert row['source_url'] == SOURCE
    assert row['author'] == ONEOFFS_SLUG and row['explicit'] == 1


def test_import_requires_the_builtin_address_in_both_directions(db):
    for feed in (_youtube_feed('other', SOURCE, ONEOFF_KIND, ONEOFFS_SLUG),
                 _youtube_feed(ONEOFFS_SLUG, 'youtube://channel/other', 'channel', 'other')):
        with pytest.raises(ConfigTransferError):
            config_transfer.build_preview(db, _document(feed), 'everything')


@pytest.mark.parametrize('source_id', ['other', 'one-offs-2'])
def test_import_rejects_other_oneoff_id(db, source_id):
    document = _document(_youtube_feed('one-offs', f'youtube://oneoff/{source_id}', 'oneoff', source_id))
    with pytest.raises(ConfigTransferError):
        config_transfer.build_preview(db, document, 'everything')


def test_import_rejects_oneoffs_id_on_other_kind(db):
    document = _document(_youtube_feed('example-channel', 'youtube://channel/one-offs', 'channel', 'one-offs'))
    with pytest.raises(ConfigTransferError):
        config_transfer.build_preview(db, document, 'everything')


def test_import_channel_feed_unchanged(db, monkeypatch):
    channel_id = 'UC' + 'a' * 22
    document = _document(_youtube_feed('example-channel', f'youtube://channel/{channel_id}', 'channel', channel_id))
    _apply(db, document, monkeypatch)
    assert db.get_podcast_by_slug('example-channel')['youtube_source_id'] == channel_id


def test_prefix_setting_rejected_on_non_youtube_feed(db):
    document = _document({'slug': 'example-feed', 'feedType': 'subscribed',
                          'settings': {'source_url': 'https://example.com/feed.xml', 'title_prefix_author': 1}})
    with pytest.raises(ConfigTransferError):
        config_transfer.build_preview(db, document, 'everything')


def test_sync_and_opml_tolerate_oneoffs(db):
    _create_oneoffs(db, prefix=1)
    db.create_podcast('example-show', 'https://example.com/feed.xml', 'Example Show')
    rows = db.get_all_podcast_rows()

    modified = build_opml_xml(rows, 'modified', BASE)
    original = build_opml_xml(rows, 'original', BASE)
    assert f'{BASE}/{ONEOFFS_SLUG}' in modified
    assert 'https://example.com/feed.xml' in original
    assert 'youtube://' not in original

    desired = gpodder_sync.desired_urls(db)
    entry = desired[f'{BASE}/{ONEOFFS_SLUG}']
    assert entry == {'slug': ONEOFFS_SLUG, 'feed_type': 'youtube', 'upstream': None}

    db.upsert_episode(ONEOFFS_SLUG, 'a1b2c3d4e5f6', title='Video', status='processed',
                      processed_file='a1b2c3d4e5f6.mp3', processed_version=1,
                      processed_at='2026-01-02T00:00:00Z')
    grouped = audiobookshelf_sync._eligible_by_feed(db, '2026-01-01T00:00:00Z', {'youtube'})
    assert isinstance(grouped, dict)
