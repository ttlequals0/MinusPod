"""Import variants decode through at most three layers of JSON encoding."""
import json

import pytest

from api.patterns import _decode_variants


def _encode(value, times):
    for _ in range(times):
        value = json.dumps(value)
    return value


@pytest.mark.parametrize('times', [1, 2, 3])
def test_variants_encoded_up_to_three_times_decode(times):
    assert _decode_variants(_encode(['a', 'b'], times)) == ['a', 'b']


def test_variants_encoded_four_times_are_unreadable():
    assert _decode_variants(_encode(['a'], 4)) is None
