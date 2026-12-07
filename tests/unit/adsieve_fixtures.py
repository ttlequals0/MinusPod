"""Vendored AdSieve fixtures shared by the pattern server tests."""
import json
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures'
ADSIEVE = FIXTURES / 'adsieve'


def load_body(*parts: str) -> dict:
    return json.loads(FIXTURES.joinpath(*parts).read_text())['body']


# Fixtures of the next contract minor, kept apart until the pin reaches it.
NEXT_FIXTURES = 'adsieve_0_17'
NEXT_DIR = FIXTURES / NEXT_FIXTURES


def load_next_body(*parts: str) -> dict:
    return load_body(NEXT_FIXTURES, *parts)


READY = load_body('adsieve', 'get_health_ready', '200_ready.response.json')
NOT_READY = load_body('adsieve', 'get_health_ready', '503_not_ready.response.json')
