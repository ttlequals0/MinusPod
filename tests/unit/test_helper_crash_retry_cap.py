"""Transcription failures count toward the retry limit. A successful empty decode does not."""
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('helper_crash_retry_cap_test_')
from config import MAX_EPISODE_RETRIES
from main_app import db
from main_app.pipeline.transcribe import _download_and_transcribe
from main_app.pipeline.failure import _handle_processing_failure
from utils.errors import HelperCrashedError

SLUG = 'helper-crash-retry-cap-feed'


@pytest.fixture
def episode():
    db.create_podcast(SLUG, 'https://example.com/feed.xml', title='Helper Crash Cap')
    db.upsert_episode(SLUG, 'ep-1', title='Episode 1', status='processing',
                      original_url='https://example.com/ep1.mp3', retry_count=0)
    yield 'ep-1'
    db.delete_podcast(SLUG)


@pytest.mark.parametrize('result, message, status, retries', [
    ([], 'No speech detected in audio', 'permanently_failed', 1),
    (None, 'Failed to transcribe audio', 'failed', 2),
])
def test_empty_transcription_vs_failure(episode, result, message, status, retries):
    db.upsert_episode(SLUG, episode, retry_count=1)
    with patch('main_app.processing.status_service'), patch('main_app.processing.transcriber') as backend:
        backend.transcribe_chunked.return_value = result
        with pytest.raises(Exception, match=message) as exc:
            _download_and_transcribe(SLUG, episode, 'https://example.com/ep1.mp3',
                                     preacquired_audio='/tmp/ep1.mp3')
        _handle_processing_failure(SLUG, episode, 'Episode 1', 'Helper Crash Cap',
                                   db.get_episode(SLUG, episode), exc.value, start_time=0.0)
    row = db.get_episode(SLUG, episode)
    assert row['error_message'] == message
    assert (row['status'], row['retry_count']) == (status, retries)


@pytest.mark.parametrize('error', [
    HelperCrashedError('transcription helper exited', -9),
    Exception('Failed to transcribe audio'),  # what the pipeline raises when every chunk crashed
])
def test_repeated_helper_crash_ends_permanently_failed(episode, error):
    statuses = []
    for _ in range(MAX_EPISODE_RETRIES):
        with patch('main_app.processing.status_service'):
            _handle_processing_failure(SLUG, episode, 'Episode 1', 'Helper Crash Cap',
                                       db.get_episode(SLUG, episode), error, start_time=0.0)
        statuses.append(db.get_episode(SLUG, episode)['status'])
    assert statuses[:-1] == ['failed'] * (MAX_EPISODE_RETRIES - 1)
    assert statuses[-1] == 'permanently_failed'
    assert db.get_episode(SLUG, episode)['retry_count'] == MAX_EPISODE_RETRIES
