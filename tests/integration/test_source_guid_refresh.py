"""source_guid filled by feed refresh: declared, derived, behind a permanent redirect, private, never the served one."""
import logging
import os
import sys
import tempfile
from types import SimpleNamespace

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))
os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='source-guid-test-'))

import rss_parser as rss_parser_module  # noqa: E402
from main_app import feeds as feeds_mod  # noqa: E402
from utils.feed_guid import compute_feed_guid  # noqa: E402

DECLARED = '3f8b7c1e-0d2a-5b6c-9e4f-1a2b3c4d5e6f'
NS = 'xmlns:podcast="https://podcastindex.org/namespace/1.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd"'


def _xml(extra=''):
    return (f'<?xml version="1.0"?><rss version="2.0" {NS}><channel><title>Show</title>'
            f'<description>d</description><link>https://example.com</link>{extra}</channel></rss>')


@pytest.fixture
def refresh(app_client, monkeypatch):
    from api import get_database
    db = get_database()
    monkeypatch.setattr('main_app.feeds.db', db)
    created = []

    def run(slug, url, body, permanent_url=None):
        if not db.get_podcast_row(slug):
            db.create_podcast(slug, url, 'Show')
            created.append(slug)

        def fake_fetch(u, meta=None, **kwargs):
            meta.clear()
            if permanent_url:
                meta['permanent_url'] = permanent_url
            return body, None, None

        monkeypatch.setattr('main_app.feeds.rss_parser.fetch_feed_conditional', fake_fetch)
        feeds_mod.refresh_rss_feed(slug, url, force=True)
        return db.get_podcast_row(slug)

    yield run, db
    for slug in created:
        db.delete_podcast(slug)


def test_declared_guid_is_stored(refresh):
    run, _ = refresh
    row = run('sg-declared', 'https://feeds.example.com/a.xml', _xml(f'<podcast:guid>{DECLARED}</podcast:guid>'))
    assert (row['source_guid'], row['source_guid_status']) == (DECLARED, 'declared')


def test_derived_guid_when_none_is_declared(refresh):
    run, _ = refresh
    url = 'https://feeds.example.com/b.xml'
    row = run('sg-derived', url, _xml())
    assert (row['source_guid'], row['source_guid_status']) == (compute_feed_guid(url), 'derived')


def test_invalid_declared_guid_is_derived(refresh):
    run, _ = refresh
    url = 'https://feeds.example.com/c.xml'
    row = run('sg-invalid', url, _xml('<podcast:guid>nope</podcast:guid>'))
    assert (row['source_guid'], row['source_guid_status']) == (compute_feed_guid(url), 'derived')


def test_feed_behind_a_permanent_redirect_uses_the_target(refresh):
    run, _ = refresh
    new = 'https://new.example.com/feed.xml'
    row = run('sg-moved', 'https://old.example.com/feed.xml', _xml(), permanent_url=new)
    assert row['source_guid'] == compute_feed_guid(new) and row['source_guid_status'] == 'derived'


def test_moved_feed_notice_uses_the_new_url(refresh):
    run, _ = refresh
    new = 'https://moved.example.com/feed.xml'
    row = run('sg-notice', 'https://old.example.com/n.xml',
              _xml(f'<itunes:new-feed-url>{new}</itunes:new-feed-url>'))
    assert row['source_guid'] == compute_feed_guid(new)


@pytest.mark.parametrize('url, extra', [
    ('https://feeds.example.com/p.xml?key=abc123', ''),
    ('https://user:pw@feeds.example.com/p.xml', ''),
    ('https://www.patreon.com/rss/show', ''),
    ('https://feeds.example.com/q.xml', '<itunes:block>Yes</itunes:block>'),
])
def test_private_feed_stores_nothing_and_logs_no_guid(refresh, caplog, url, extra):
    run, _ = refresh
    with caplog.at_level(logging.DEBUG):
        row = run('sg-private', url, _xml(f'<podcast:guid>{DECLARED}</podcast:guid>' + extra))
    assert (row['source_guid'], row['source_guid_status']) == (None, 'private')
    assert DECLARED not in caplog.text
    assert compute_feed_guid(url) not in caplog.text
    assert 'abc123' not in caplog.text and 'pw@' not in caplog.text


def test_stored_source_guid_never_equals_the_served_one(refresh):
    run, db = refresh
    base = rss_parser_module.RSSParser()._resolved_base_url().rstrip('/')
    served_url = f'{base}/sg-self'
    row = run('sg-self', served_url, _xml())
    served = compute_feed_guid(served_url)
    assert row['source_guid'] is None and row['source_guid_status'] in ('self', 'private')
    served = compute_feed_guid(f'{base}/sg-declared-self')
    row = run('sg-declared-self', 'https://feeds.example.com/s.xml', _xml(f'<podcast:guid>{served}</podcast:guid>'))
    assert row['source_guid'] is None and row['source_guid_status'] == 'self'
    other = run('sg-other', 'https://feeds.example.com/o.xml', _xml())
    assert other['source_guid'] != compute_feed_guid(f'{base}/sg-other')


def test_only_a_changed_value_is_written_and_a_change_is_logged_once(refresh, monkeypatch, caplog):
    run, db = refresh
    url = 'https://feeds.example.com/w.xml'
    run('sg-writes', url, _xml())
    writes = []
    real = db.update_podcast
    monkeypatch.setattr(db, 'update_podcast',
                        lambda slug, **f: (writes.append(f) if 'source_guid' in f else None, real(slug, **f))[1])
    run('sg-writes', url, _xml())
    assert writes == []
    with caplog.at_level(logging.INFO):
        run('sg-writes', url, _xml(f'<podcast:guid>{DECLARED}</podcast:guid>'))
    assert len(writes) == 1
    assert sum('Source guid changed' in r.getMessage() for r in caplog.records) == 1


def test_feed_api_exposes_both_fields(app_client, refresh):
    run, db = refresh
    run('sg-api', 'https://feeds.example.com/api.xml', _xml(f'<podcast:guid>{DECLARED}</podcast:guid>'))
    with app_client.session_transaction() as sess:
        sess['authenticated'] = True
    body = app_client.get('/api/v1/feeds/sg-api').get_json()
    assert (body['sourceGuid'], body['sourceGuidStatus']) == (DECLARED, 'declared')
    listed = {f['slug']: f for f in app_client.get('/api/v1/feeds').get_json()['feeds']}
    assert listed['sg-api']['sourceGuid'] == DECLARED


def test_fetch_records_the_permanent_redirect_target(monkeypatch):
    url = 'https://a.example.com/f'
    response = SimpleNamespace(
        status_code=200, url='https://c.example.com/f', headers={'Content-Type': 'application/rss+xml'},
        history=[SimpleNamespace(status_code=301, url=url), SimpleNamespace(status_code=302, url='https://b.example.com/f')],
        raise_for_status=lambda: None, close=lambda: None)
    monkeypatch.setattr(rss_parser_module, 'safe_get', lambda *a, **k: response)
    monkeypatch.setattr(rss_parser_module, '_read_capped_feed_body', lambda *a: b'<rss/>')
    meta = {}
    content, _, _ = rss_parser_module.RSSParser().fetch_feed_conditional(url, meta=meta)
    assert content == '<rss/>'
    assert meta['permanent_url'] == 'https://b.example.com/f'


def test_public_show_id_in_the_path_on_a_platform_host_still_gets_a_guid(refresh):
    run, _ = refresh
    url = 'https://feeds.acast.com/public/shows/5f1a2b3c4d5e6f7a8b9c0d1e'
    row = run('sg-acast', url, _xml())
    assert (row['source_guid'], row['source_guid_status']) == (compute_feed_guid(url), 'derived')
    row = run('sg-acast-token', url + '?token=abc', _xml())
    assert (row['source_guid'], row['source_guid_status']) == (None, 'private')
