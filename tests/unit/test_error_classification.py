"""Tests for transient and rate-limit error classification."""

import pytest
import requests

from tests.app_bootstrap import bootstrap

_test_data_dir = bootstrap('error_class_test_')
from llm_client import is_rate_limit_error
from main_app.pipeline.common import is_transient_error
from transcriber import TranscriptionRejectedError


@pytest.mark.parametrize("error, transient", [
    # Whisper auth rejection never resolves on retry; billing/missing-model
    # statuses keep the default "assume transient" fallback (#806).
    (TranscriptionRejectedError(401), False),
    (TranscriptionRejectedError(403), False),
    (TranscriptionRejectedError(402), True),
    (TranscriptionRejectedError(404), True),
    # Download 404: freshly published episodes 404 while the host provisions
    # the media URL, so retry. The retry cap still fails a genuinely dead link.
    (requests.exceptions.HTTPError(
        '404 Client Error: Not Found for url: https://cdn.example/media.mp3'), True),
    # Auth/request errors stay permanent: a retry sends the same bad request.
    (requests.exceptions.HTTPError('403 Client Error: Forbidden for url: x'), False),
    (requests.exceptions.HTTPError('401 Client Error: Unauthorized'), False),
    (Exception('Invalid audio: unsupported format'), False),
    # A CDN answering 403 to the availability probe is refusing the request,
    # not waiting on propagation, so it must not burn the retry ladder.
    (Exception('CDN refused the request (403)'), False),
    # Both User-Agents drew the 403, so it is a block that lifts, not a floor.
    (Exception('CDN blocked the request (403) with both User-Agents'), True),
    # The 404 probe result keeps retrying for the provisioning reason above.
    (Exception('CDN not ready (404)'), True),
    (Exception('CDN timeout'), True),
    # Local feeds have no upstream: a missing retained original never
    # recovers on retry, so it must not loop through the full retry ladder.
    (Exception('original audio missing'), False),
    # Network faults and unknown errors retry.
    (requests.exceptions.ConnectionError('reset'), True),
    (Exception('something weird happened'), True),
])
def test_is_transient_error_classification(error, transient):
    assert is_transient_error(error) is transient


@pytest.mark.parametrize("error, rate_limit", [
    (TranscriptionRejectedError(429), True),
    (TranscriptionRejectedError(429, 'retry deadline exceeded'), True),
    (TranscriptionRejectedError(401), False),
    (TranscriptionRejectedError(403), False),
])
def test_whisper_429_is_rate_limit_error(error, rate_limit):
    assert is_rate_limit_error(error) is rate_limit
