"""The embedded probe clips decode and are MP3 data for exactly the probe words."""
import base64

import pytest

from reviewer_audio import PROBE_WORDS
from reviewer_audio_probe_clips import PROBE_CLIPS_B64


def test_the_clips_cover_exactly_the_probe_words():
    assert set(PROBE_CLIPS_B64) == set(PROBE_WORDS)


@pytest.mark.parametrize('word', PROBE_WORDS)
def test_a_clip_decodes_to_mp3_data(word):
    data = base64.b64decode(PROBE_CLIPS_B64[word], validate=True)
    assert data[:3] == b'ID3' or (data[0] == 0xFF and data[1] & 0xE0 == 0xE0)
    assert 3000 < len(data) < 12000
