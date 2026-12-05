"""Vendored AdSieve fixtures shared by the pattern server tests."""
import json
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / 'fixtures'
ADSIEVE = FIXTURES / 'adsieve'


def load_body(*parts: str) -> dict:
    return json.loads(FIXTURES.joinpath(*parts).read_text())['body']


READY = load_body('adsieve', 'get_health_ready', '200_ready.response.json')
NOT_READY = load_body('adsieve', 'get_health_ready', '503_not_ready.response.json')
