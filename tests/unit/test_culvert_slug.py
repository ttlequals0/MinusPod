"""Culvert slug hashes: known answer, round trip and collision refusal."""
import logging
from unittest.mock import MagicMock

import culvert_slug as cs

KEY = '00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff'
SLUGS = ['example-podcast', 'another-show', 'third-feed']


def test_known_answer_vector():
    assert cs.slug_hash(KEY, 'example-podcast') == '2cea965037f17f75'


def test_hash_is_16_lowercase_hex_and_stable():
    first = cs.slug_hash(KEY, 'example-podcast')
    assert first == cs.slug_hash(KEY, 'example-podcast')
    assert len(first) == 16 and first == first.lower() and int(first, 16) >= 0


def test_hash_depends_on_key_and_slug():
    assert cs.slug_hash(KEY, 'a') != cs.slug_hash(KEY, 'b')
    assert cs.slug_hash(KEY, 'a') != cs.slug_hash('f' * 64, 'a')


def test_round_trip():
    for slug in SLUGS:
        assert cs.resolve_slug(KEY, cs.slug_hash(KEY, slug), SLUGS) == slug


def test_unknown_or_malformed_hash_returns_none():
    assert cs.resolve_slug(KEY, '0' * 16, SLUGS) is None
    assert cs.resolve_slug(KEY, '', SLUGS) is None
    assert cs.resolve_slug(KEY, 'café' * 4, SLUGS) is None
    assert cs.resolve_slug(KEY, None, SLUGS) is None
    assert cs.resolve_slug(KEY, cs.slug_hash('f' * 64, 'example-podcast'), SLUGS) is None


def test_collision_refuses_both_and_logs_no_hash_or_slug(monkeypatch, caplog):
    monkeypatch.setattr(cs, 'slug_hash', lambda key, slug: 'abcdef0123456789' if slug in SLUGS[:2] else '1' * 16)
    with caplog.at_level(logging.WARNING, logger='culvert_slug'):
        assert cs.resolve_slug(KEY, 'abcdef0123456789', SLUGS) is None
    assert 'collision' in caplog.text
    assert 'abcdef0123456789' not in caplog.text and not any(s in caplog.text for s in SLUGS)
    assert cs.resolve_slug(KEY, '1' * 16, SLUGS) == SLUGS[2]


def test_recents_path_is_fixed_and_unhashed():
    assert cs.RECENTS_PATH == 'recents'


def test_feed_lookup_reads_current_slugs_and_skips_recents():
    db = MagicMock()
    db.get_all_podcast_rows.return_value = [{'slug': 'example-podcast'}, {'slug': 'recents'}]
    assert cs.resolve_feed_slug(db, KEY, cs.slug_hash(KEY, 'example-podcast')) == 'example-podcast'
    assert cs.resolve_feed_slug(db, KEY, cs.slug_hash(KEY, 'recents')) is None
