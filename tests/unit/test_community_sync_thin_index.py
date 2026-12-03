"""Tests for the thin-index incremental sync (#400): hash-diff apply gate, generator/client hash
equivalence (the highest-risk item), migration backfill, and per-file fetch cap."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from community_sync import apply_manifest  # noqa: E402
from database import Database  # noqa: E402
from utils.community_tags import content_hash_for_bytes  # noqa: E402

HASH_1 = '1' * 64
HASH_2 = '2' * 64


@pytest.fixture
def db(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    instance = Database(data_dir=str(tmp_path))
    yield instance
    Database._instance = None  # type: ignore[attr-defined]


def _seed_community(db, cid, content_hash=None, version=1, protected=False):
    """Insert a community row directly, optionally with a stored content_hash."""
    pid = db.create_ad_pattern(
        scope='global', text_template=f'{cid} body text for the sponsor dot com promo',
        sponsor_id=db.create_known_sponsor(name=f'Sp-{cid}', aliases=[], category=None),
        source='community', community_id=cid, version=version,
        content_hash=content_hash,
    )
    if protected:
        db.update_ad_pattern(pid, protected_from_sync=1)
    return pid


def _thin_entry(cid, content_hash, version=1):
    return {'community_id': cid, 'content_hash': content_hash, 'path': f'{cid}.json',
            'version': version}


def _fake_file(cid):
    return {'scope': 'global', 'sponsor': f'Sp-{cid}',
            'text_template': f'{cid} fetched body text for the sponsor dot com promo',
            'intro_variants': [], 'outro_variants': []}


def _fetcher():
    calls = []

    def fake_fetch(path):
        calls.append(path)
        cid = path[:-5]  # strip '.json'
        return _fake_file(cid)

    return calls, fake_fetch


def test_thin_index_fetches_only_changed_or_new(db):
    calls, fetch = _fetcher()
    _seed_community(db, 'c1', content_hash=HASH_1)
    manifest = {'manifest_version': 2, 'patterns': [
        _thin_entry('c1', HASH_1),   # unchanged -> skip, no fetch
        _thin_entry('c2', HASH_2),   # new -> fetch + insert
    ]}
    summary = apply_manifest(db, manifest, fetch)
    assert summary['inserted'] == 1
    assert summary['skipped'] == 1
    assert summary['updated'] == 0
    assert calls == ['c2.json']  # only the new one was fetched


def test_thin_index_updates_on_hash_change(db):
    calls, fetch = _fetcher()
    _seed_community(db, 'c1', content_hash=HASH_1)
    summary = apply_manifest(db, {'manifest_version': 2,
                                  'patterns': [_thin_entry('c1', HASH_2)]}, fetch)
    assert summary['updated'] == 1
    assert calls == ['c1.json']
    assert db.find_pattern_by_community_id('c1')['content_hash'] == HASH_2


def test_rolled_back_content_resyncs_version_not_a_gate(db):
    _, fetch = _fetcher()
    _seed_community(db, 'c1', content_hash=HASH_2, version=5)
    # Lower version but a different hash: version-greater-than would skip; the
    # hash gate must re-sync.
    summary = apply_manifest(db, {'manifest_version': 2,
                                  'patterns': [_thin_entry('c1', HASH_1, version=2)]}, fetch)
    assert summary['updated'] == 1
    assert db.find_pattern_by_community_id('c1')['content_hash'] == HASH_1


def test_thin_index_skips_protected_without_fetching(db):
    calls, fetch = _fetcher()
    _seed_community(db, 'c1', content_hash=HASH_1, protected=True)
    summary = apply_manifest(db, {'manifest_version': 2,
                                  'patterns': [_thin_entry('c1', HASH_2)]}, fetch)
    assert summary['skipped'] == 1
    assert calls == []  # protected: never fetched
    assert db.find_pattern_by_community_id('c1')['content_hash'] == HASH_1


def test_migration_backfills_then_stays_stable(db):
    calls, fetch = _fetcher()
    # Pre-migration-style row: community pattern with no content_hash.
    _seed_community(db, 'c1', content_hash=None)
    manifest = {'manifest_version': 2, 'patterns': [_thin_entry('c1', HASH_1)]}
    # First sync: None != HASH_1 -> one re-fetch to backfill the hash.
    s1 = apply_manifest(db, manifest, fetch)
    assert s1['updated'] == 1 and calls == ['c1.json']
    # Second sync, same manifest: hash now stored -> skip, no further fetch.
    s2 = apply_manifest(db, manifest, fetch)
    assert s2['skipped'] == 1 and calls == ['c1.json']


def test_generator_client_hash_equivalence(tmp_path):
    """The generator's index content_hash must equal content_hash_for_bytes of the published file
    bytes (the single shared definition).

    If they diverge, every row re-syncs forever."""
    from tools.generate_manifest import _load_pattern_files
    community = tmp_path / 'community'
    community.mkdir()
    for i in range(3):
        doc = {'community_id': f'cid-{i}', 'version': 1, 'sponsor': f'S{i}',
               'submitted_at': '2026-01-01T00:00:00Z', 'text_template': f'body {i}'}
        (community / f'sp{i}-{i}.json').write_text(json.dumps(doc))

    entries = _load_pattern_files(community)
    assert len(entries) == 3
    for e in entries:
        assert 'data' not in e  # thin: no inline body
        raw = (community / e['path']).read_bytes()
        assert e['content_hash'] == content_hash_for_bytes(raw)


def test_a_thin_entry_without_a_fetcher_counts_as_an_error(db):
    summary = apply_manifest(db, {'manifest_version': 2, 'patterns': [_thin_entry('c9', HASH_1)]})
    assert summary['errors'] == 1 and summary['inserted'] == 0
