"""Whisper 429 failures share the rate-limit window instead of burning the retry ladder."""

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('whisper_rate_limit_test_')
from config import MAX_EPISODE_RETRIES
from main_app import db
from main_app.pipeline.failure import _handle_processing_failure
from utils.errors import TranscriptionRejectedError

SLUG = 'whisper-rate-limit-feed'


@pytest.fixture
def seeded():
    db.create_podcast(SLUG, 'https://example.com/feed.xml', title='Whisper Rate Limit Test')
    db.upsert_episode(SLUG, 'ep-1', title='Episode 1', status='processing',
                      original_url='https://example.com/ep1.mp3', retry_count=0)
    yield 'ep-1'
    db.delete_podcast(SLUG)


def _fail(episode_id, error):
    episode_data = db.get_episode(SLUG, episode_id)
    with patch('main_app.processing.status_service'):
        _handle_processing_failure(SLUG, episode_id, 'Episode 1', 'Whisper Rate Limit Test',
                                   episode_data, error, start_time=0.0)


def test_whisper_429_does_not_spend_retry_budget(seeded):
    _fail(seeded, TranscriptionRejectedError(429))
    episode = db.get_episode(SLUG, seeded)
    assert episode['status'] == 'failed'
    assert episode['retry_count'] == 0
    assert episode['rate_limited_since']
    assert 'Whisper API returned 429' in episode['error_message']


def test_whisper_429_does_not_permanently_fail_at_retry_ceiling(seeded):
    db.upsert_episode(SLUG, seeded, retry_count=MAX_EPISODE_RETRIES)
    _fail(seeded, TranscriptionRejectedError(429))
    episode = db.get_episode(SLUG, seeded)
    assert episode['status'] == 'failed'
    assert episode['retry_count'] == MAX_EPISODE_RETRIES


def test_whisper_429_gives_up_after_rate_limit_window(seeded):
    stamp = (datetime.now(timezone.utc) - timedelta(hours=49)).strftime('%Y-%m-%dT%H:%M:%SZ')
    db.upsert_episode(SLUG, seeded, rate_limited_since=stamp)
    with patch('main_app.pipeline.failure.fire_event') as fired:
        _fail(seeded, TranscriptionRejectedError(429))
    episode = db.get_episode(SLUG, seeded)
    assert episode['status'] == 'permanently_failed'
    assert episode['error_message'].startswith('Giving up after 48 hours of provider rate limiting')
    assert fired.call_count == 1
