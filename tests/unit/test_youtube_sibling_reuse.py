"""One YouTube video in two feeds: the second feed reuses the first feed's original audio and, when compatible, its transcript."""
import hashlib
import os
from unittest.mock import MagicMock, patch

import pytest

from tests.app_bootstrap import bootstrap

bootstrap('youtube_sibling_reuse_')

from main_app import processing
from main_app.pipeline import common, sponsorblock as sb_stage

VIDEO = 'AAAAAAAAAAA'
EP = 'a1b2c3d4e5f6'
SRC, DST = 'example-podcast', 'example-playlist'
AUDIO = b'ID3 sibling original'
SEGMENTS = [{'start': 0.0, 'end': 5.0, 'text': 'hello there', 'words': []}]
TEXT = '[00:00] hello there'


def _digest(path):
    return hashlib.sha1(path.read_bytes()).hexdigest()


@pytest.fixture
def env():
    db, storage = processing.db, processing.storage
    for slug in (SRC, DST):
        if not db.get_podcast_by_slug(slug):
            db.create_podcast(slug, f'https://example.com/{slug}', title=slug, feed_type='youtube')
    for slug in (SRC, DST):
        db.update_podcast(slug, language_override=None)
        db.upsert_episode(slug, EP, title=EP, status='pending', original_file=None, reprocess_mode=None,
                          description=None)
        db.update_episode_sponsorblock(slug, EP, youtube_video_id=VIDEO)
        db.clear_episode_details(slug, EP)
        storage.get_original_path(slug, EP).unlink(missing_ok=True)
    yield db, storage
    for slug in (SRC, DST):
        db.delete_podcast(slug)


def _processed_sibling(db, storage, *, source='youtube_captions', audio=True, status='processed', transcript=True):
    path = storage.get_original_path(SRC, EP)
    path.parent.mkdir(parents=True, exist_ok=True)
    if audio:
        path.write_bytes(AUDIO)
    db.upsert_episode(SRC, EP, status=status, original_file=str(path), title='Real title',
                      description='Sibling description', published_at='2026-09-21T14:13:20Z',
                      processed_at='2026-09-22T00:00:00Z')
    if transcript:
        storage.save_transcript(SRC, EP, TEXT)
        storage.save_original_transcript(SRC, EP, TEXT)
        storage.save_original_segments(SRC, EP, SEGMENTS)
        db.save_processing_assets(SRC, EP, {'transcript_source': source})
    return path


def _acquire(want_captions=True, **kwargs):
    result = MagicMock(audio_path='/tmp/never.mp3', info={}, captions_path=None, captions_error=None)
    with patch.object(sb_stage.download, 'download', return_value=result) as download, \
            patch.object(sb_stage, '_fill_metadata'), patch.object(sb_stage.shutil, 'move'), \
            patch.object(sb_stage.shutil, 'rmtree'), patch.object(sb_stage.captions, 'load_segments',
                                                                  return_value=[]), \
            patch.object(sb_stage, '_fetch_retained_captions', return_value=[]) as fetch, \
            patch.object(common, '_publish_status'):
        audio_path, segments = sb_stage.acquire_audio(DST, EP, VIDEO, {}, want_captions, None, **kwargs)
    return audio_path, segments, download, fetch


def test_sibling_original_is_copied_and_download_skipped(env, caplog):
    db, storage = env
    original = _processed_sibling(db, storage)
    before = _digest(original)
    with caplog.at_level('INFO'):
        audio_path, _, download, _ = _acquire()
    try:
        assert not download.called
        assert audio_path != str(original)
        assert open(audio_path, 'rb').read() == AUDIO
    finally:
        os.unlink(audio_path)
    assert _digest(original) == before
    assert any(r.getMessage() == f'[{DST}:{EP}] Reusing original audio from feed {SRC} (skipped download)'
               for r in caplog.records)


def test_no_sibling_downloads(env):
    audio_path, _, download, _ = _acquire()
    assert download.called


def test_sibling_file_missing_downloads(env):
    db, storage = env
    _processed_sibling(db, storage, audio=False)
    audio_path, _, download, _ = _acquire()
    assert download.called


def test_unreadable_sibling_copy_falls_back_to_download(env):
    db, storage = env
    _processed_sibling(db, storage)
    with patch.object(common.shutil, 'copyfile', side_effect=OSError('gone')):
        audio_path, _, download, _ = _acquire()
    assert download.called


def test_sibling_still_processing_is_ignored(env):
    db, storage = env
    _processed_sibling(db, storage, status='processing')
    _, _, download, _ = _acquire()
    assert download.called


def test_full_reprocess_downloads_fresh(env):
    db, storage = env
    _processed_sibling(db, storage)
    _, _, download, _ = _acquire(fresh=True, reuse_transcript=True)
    assert download.called


def test_own_retained_original_wins(env):
    db, storage = env
    _processed_sibling(db, storage)
    own = storage.get_original_path(DST, EP)
    own.parent.mkdir(parents=True, exist_ok=True)
    own.write_bytes(b'ID3 own')
    try:
        audio_path, _, download, _ = _acquire()
        assert not download.called
        assert open(audio_path, 'rb').read() == b'ID3 own'
        os.unlink(audio_path)
    finally:
        own.unlink()


def test_reused_audio_fills_metadata_the_row_lacks(env):
    db, storage = env
    _processed_sibling(db, storage)
    db.upsert_episode(DST, EP, title='Private episode')
    row = db.get_episode(DST, EP)
    with patch.object(common, '_publish_status'), patch.object(sb_stage, '_fetch_retained_captions', return_value=[]):
        audio_path, _ = sb_stage.acquire_audio(DST, EP, VIDEO, row, False, None)
    os.unlink(audio_path)
    after = db.get_episode(DST, EP)
    assert after['title'] == 'Real title' and after['description'] == 'Sibling description'
    assert after['published_at'] == '2026-09-21T14:13:20Z' and after['yt_metadata_at']


def test_captions_transcript_is_copied_when_source_and_language_match(env, caplog):
    db, storage = env
    original = _processed_sibling(db, storage)
    before = _digest(original)
    with caplog.at_level('INFO'):
        audio_path, segments, _, fetch = _acquire(reuse_transcript=True)
    os.unlink(audio_path)
    assert segments == SEGMENTS and not fetch.called
    mine = db.get_episode(DST, EP)
    assert mine['transcript_text'] == TEXT and mine['transcript_source'] == 'youtube_captions'
    assert db.get_original_transcript(DST, EP) == TEXT and db.get_original_segments(DST, EP) == SEGMENTS
    assert any(r.getMessage() == f'[{DST}:{EP}] Reusing 1 caption segments from feed {SRC}' for r in caplog.records)
    assert _digest(original) == before
    assert db.get_episode(SRC, EP)['transcript_text'] == TEXT
    assert db.get_episode(SRC, EP)['status'] == 'processed'


def test_whisper_transcript_is_copied_for_a_transcribing_feed(env):
    db, storage = env
    _processed_sibling(db, storage, source=None)
    audio_path, segments, _, fetch = _acquire(want_captions=False, reuse_transcript=True)
    os.unlink(audio_path)
    assert segments == []
    mine = db.get_episode(DST, EP)
    assert mine['transcript_text'] == TEXT and mine['transcript_source'] is None
    assert db.get_original_segments(DST, EP) == SEGMENTS


def test_transcript_not_copied_when_language_differs(env):
    db, storage = env
    _processed_sibling(db, storage)
    db.update_podcast(DST, language_override='de')
    audio_path, segments, download, fetch = _acquire(reuse_transcript=True)
    os.unlink(audio_path)
    assert not download.called and fetch.called
    assert not db.get_episode(DST, EP)['transcript_text']


def test_transcript_not_copied_when_source_kind_differs(env):
    db, storage = env
    _processed_sibling(db, storage, source=None)
    audio_path, _, _, fetch = _acquire(want_captions=True, reuse_transcript=True)
    os.unlink(audio_path)
    assert not db.get_episode(DST, EP)['transcript_text']
    db.clear_episode_details(DST, EP)
    db.save_processing_assets(SRC, EP, {'transcript_source': 'youtube_captions'})
    audio_path, *_ = _acquire(want_captions=False, reuse_transcript=True)
    os.unlink(audio_path)
    assert not db.get_episode(DST, EP)['transcript_text']


def test_transcript_not_copied_unless_asked(env):
    db, storage = env
    _processed_sibling(db, storage)
    audio_path, *_ = _acquire(reuse_transcript=False)
    os.unlink(audio_path)
    assert not db.get_episode(DST, EP)['transcript_text']
