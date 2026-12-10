"""The cross-episode false-positive check gets the feed language, so stop words are not English-only."""
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from ad_detector import AdDetector

LONG_TEXT = 'este episodio esta patrocinado por una marca de colchones visita el sitio web hoy mismo'
SEGMENTS = [{'start': 0.0, 'end': 60.0, 'text': LONG_TEXT},
            {'start': 60.0, 'end': 120.0, 'text': 'volvemos con las noticias de la semana'}]


class _FakeDb:
    def get_effective_network_id(self, slug):
        return None

    def get_effective_dai_platform(self, slug):
        return None

    def get_false_positive_corrections(self, podcast_id, episode_id):
        return []

    def get_podcast_row(self, slug):
        return {'id': 1}

    def get_podcast_false_positive_texts(self, slug):
        return [{'text': 'una marca de colchones visita el sitio web hoy mismo'}]

    def get_setting(self, key):
        return None

    def get_setting_float(self, key, default):
        return default

    def resolve_segment_actions(self, slug):
        return None


class _RecordingMatcher:
    def __init__(self):
        self.languages = []

    def is_available(self):
        return True

    def find_matches(self, *args, **kwargs):
        return []

    def matches_false_positive(self, text, false_positive_texts, threshold=0.75, language=None):
        self.languages.append(language)
        return False, 0.0


def test_feed_language_reaches_the_false_positive_check():
    detector = AdDetector(api_key='test-key')
    detector.db = _FakeDb()
    detector.audio_fingerprinter = None
    detector.pattern_service = None
    detector.text_pattern_matcher = matcher = _RecordingMatcher()
    ad = {'start': 0.0, 'end': 60.0, 'confidence': 0.9, 'category': 'sponsor', 'reason': 'sponsor read'}

    with patch.object(detector, 'initialize_client'), \
         patch('ad_detector.get_pattern_language', return_value='es'), \
         patch.object(detector, 'detect_ads', return_value={'ads': [ad], 'status': 'success'}):
        detector.process_transcript(
            SEGMENTS, 'Example Podcast', 'Episode One', slug='example-podcast',
            episode_id='a1b2c3d4e5f6', podcast_id='example-podcast', skip_patterns=False,
            audio_path=None, dai_differential=None, keep_content=False)

    assert matcher.languages == ['es']
