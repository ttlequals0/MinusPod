"""A pinned-language hole that decodes empty or sparse is retried with language detection (#1186)."""
import copy
import os
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault('MINUSPOD_DATA_DIR', tempfile.mkdtemp(prefix='hole_lang_test_'))
os.environ.setdefault('SECRET_KEY', 'test-secret')

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

import transcriber as transcriber_mod
from transcriber import Transcriber
from utils import audio as audio_utils

START, END = 100.0, 124.0
FOREIGN = [
    {'start': 0.0, 'end': 12.0, 'text': 'un deux trois quatre cinq six sept huit neuf dix', 'words': []},
    {'start': 12.0, 'end': 23.0, 'text': 'onze douze treize quatorze quinze seize dix sept', 'words': []},
]


FILLER = [{'start': 0.0, 'end': 1.0, 'text': 'Okay', 'words': []}]


def _span(tmp_path, pinned, retry, language='en', backend='local', language_override=None):
    """Run transcribe_span_no_vad with the pinned decode and the detection retry faked; retry may be an exception."""
    chunk = tmp_path / 'chunk.wav'
    chunk.write_bytes(b'wav')
    pinned_decode = MagicMock(return_value=copy.deepcopy(pinned))
    retry_decode = MagicMock(side_effect=retry) if isinstance(retry, Exception) \
        else MagicMock(return_value=copy.deepcopy(retry))
    with patch.object(transcriber_mod.settings, 'active_whisper_settings',
                      return_value={'backend': backend, 'language': language}), \
         patch.object(transcriber_mod.chunking, 'extract_audio_chunk', return_value=str(chunk)), \
         patch.object(audio_utils, 'mean_volume_db', return_value=-20.0), \
         patch.object(Transcriber, '_transcribe_sequential', pinned_decode), \
         patch.object(Transcriber, '_decode_sequential', retry_decode):
        result = Transcriber().transcribe_span_no_vad(
            '/audio.mp3', START, END, language_override, 'novad_hole', quiet_db=-45.0)
    return result, pinned_decode, retry_decode


def test_empty_pinned_decode_accepts_a_detected_language_retry(tmp_path):
    (segs, reason), _, retry = _span(tmp_path, [], (FOREIGN, ('fr', 0.93)))
    assert reason is None
    assert [s['retry_language'] for s in segs] == ['fr', 'fr']
    assert all(s['novad_hole'] is True for s in segs)
    assert all('is_foreign_language' not in s for s in segs)
    assert segs[0]['start'] == START
    assert segs[1]['end'] == START + 23.0
    assert retry.call_args.args[1] == 'auto'


def test_sparse_FILLER_is_replaced_by_the_detected_language_retry(tmp_path):
    (segs, reason), _, _ = _span(tmp_path, FILLER, (FOREIGN, ('fr', 0.8)))
    assert reason is None
    assert [s['retry_language'] for s in segs] == ['fr', 'fr']


def test_spaceless_pinned_text_with_word_timestamps_is_not_retried(tmp_path):
    words = [{'word': 'w', 'start': i * 0.5, 'end': i * 0.5 + 0.4} for i in range(30)]
    dense = [{'start': 0.0, 'end': 20.0, 'text': 'x' * 30, 'words': words}]
    (segs, reason), _, retry = _span(tmp_path, dense, (FOREIGN, ('fr', 0.9)))
    retry.assert_not_called()
    assert reason is None and 'retry_language' not in segs[0]


def test_dense_pinned_decode_is_not_retried(tmp_path):
    dense = [{'start': 0.0, 'end': 20.0, 'text': ' '.join(['word'] * 30), 'words': []}]
    (segs, reason), _, retry = _span(tmp_path, dense, (FOREIGN, ('fr', 0.9)))
    retry.assert_not_called()
    assert reason is None and 'retry_language' not in segs[0]


def test_retry_that_detects_the_pinned_language_is_rejected(tmp_path):
    (segs, reason), _, _ = _span(tmp_path, [], (FOREIGN, ('en', 0.99)))
    assert (segs, reason) == (None, 'no_speech')


def test_rejected_retry_keeps_the_sparse_pinned_result(tmp_path):
    (segs, reason), _, _ = _span(tmp_path, FILLER, (FOREIGN, ('fr', 0.2)))
    assert reason is None
    assert [s['text'] for s in segs] == ['Okay']
    assert 'retry_language' not in segs[0]


def test_probability_below_the_floor_is_rejected(tmp_path):
    (segs, reason), _, _ = _span(tmp_path, [], (FOREIGN, ('fr', 0.49)))
    assert (segs, reason) == (None, 'no_speech')


def test_retry_with_fewer_words_is_rejected(tmp_path):
    pinned = [{'start': 0.0, 'end': 20.0, 'text': ' '.join(['word'] * 5), 'words': []}]
    short = [{'start': 0.0, 'end': 2.0, 'text': 'bonjour', 'words': []}]
    (segs, _), _, _ = _span(tmp_path, pinned, (short, ('fr', 0.9)))
    assert 'retry_language' not in segs[0]


def _words(n, end=20.0):
    return [{'start': 0.0, 'end': end, 'text': ' '.join(['mot'] * n), 'words': []}]


def test_retry_with_slightly_fewer_words_in_another_language_is_accepted(tmp_path):
    (segs, _), _, _ = _span(tmp_path, _words(4, 24.0), (_words(3, 24.0), ('fr', 0.9)))
    assert segs[0]['retry_language'] == 'fr'


def test_retry_with_far_fewer_words_is_rejected(tmp_path):
    (segs, _), _, _ = _span(tmp_path, _words(4, 24.0), (_words(1, 24.0), ('fr', 0.9)))
    assert 'retry_language' not in segs[0]


def test_retry_with_no_words_is_rejected(tmp_path):
    (segs, _), _, _ = _span(tmp_path, _words(4, 24.0), ([], ('fr', 0.9)))
    assert 'retry_language' not in segs[0]


def test_one_retried_word_against_no_pinned_words_is_accepted(tmp_path):
    (segs, _), _, _ = _span(tmp_path, [], (_words(1, 24.0), ('fr', 0.9)))
    assert segs[0]['retry_language'] == 'fr'


def test_auto_language_never_retries(tmp_path):
    for kwargs in ({'language': 'auto'}, {'language': 'en', 'language_override': 'auto'}):
        (segs, reason), _, retry = _span(tmp_path, [], (FOREIGN, ('fr', 0.9)), **kwargs)
        retry.assert_not_called()
        assert (segs, reason) == (None, 'no_speech')


def test_feed_override_counts_as_pinned(tmp_path):
    (segs, _), _, retry = _span(
        tmp_path, [], (FOREIGN, ('fr', 0.9)), language='auto', language_override='en')
    retry.assert_called_once()
    assert segs[0]['retry_language'] == 'fr'


def test_parakeet_never_retries(tmp_path):
    (segs, reason), _, retry = _span(
        tmp_path, [], (FOREIGN, ('fr', 0.9)), backend=transcriber_mod.WHISPER_BACKEND_PARAKEET)
    retry.assert_not_called()
    assert (segs, reason) == (None, 'no_speech')


def test_api_retry_without_a_response_language_is_rejected(tmp_path):
    (segs, reason), _, _ = _span(
        tmp_path, [], (FOREIGN, None), backend=transcriber_mod.WHISPER_BACKEND_API)
    assert (segs, reason) == (None, 'no_speech')


def test_api_retry_with_a_response_language_is_accepted(tmp_path):
    (segs, reason), _, _ = _span(
        tmp_path, [], (FOREIGN, ('fr', None)), backend=transcriber_mod.WHISPER_BACKEND_API)
    assert reason is None
    assert segs[0]['retry_language'] == 'fr'


def test_retry_failure_keeps_the_pinned_result(tmp_path):
    (segs, reason), _, _ = _span(tmp_path, FILLER, RuntimeError('boom'))
    assert reason is None and [s['text'] for s in segs] == ['Okay']


def test_local_decode_with_auto_passes_no_language_and_reports_it():
    base = MagicMock()
    seg = MagicMock(start=0.0, end=2.0, text=' bonjour ', words=[])
    base.transcribe.return_value = (iter([seg]), SimpleNamespace(language='fr', language_probability=0.91))
    with patch.object(transcriber_mod.settings, 'active_whisper_settings',
                      return_value={'backend': 'local', 'language': 'en'}), \
         patch.object(transcriber_mod.local.WhisperModelSingleton, 'get_instance',
                      return_value=(base, MagicMock())), \
         patch.object(Transcriber, 'preprocess_audio', return_value=None):
        segs, detected = Transcriber()._decode_sequential('/hole.wav', 'auto')
    assert base.transcribe.call_args.kwargs['language'] is None
    assert (segs[0]['text'], detected) == ('bonjour', ('fr', 0.91))


def test_api_decode_with_detection_reads_the_response_language():
    def fake_api(self, path, ws, **kwargs):
        kwargs['detection']['language'] = 'de'
        return []

    with patch.object(transcriber_mod.settings, 'active_whisper_settings',
                      return_value={'backend': transcriber_mod.WHISPER_BACKEND_API}), \
         patch.object(Transcriber, '_transcribe_via_api', fake_api):
        assert Transcriber()._decode_sequential('/hole.wav', 'auto') == ([], ('de', None))


def _api_call(response_json, detection, language_override=None):
    audio = tempfile.NamedTemporaryFile(suffix='.mp3', delete=False)
    audio.write(b'x' * 2048)
    audio.close()
    sent = {}

    def fake_request(url, headers, path, build_form_data, ws):
        sent.update(build_form_data(False, True))
        return MagicMock(status_code=200, json=lambda: response_json, text='')

    ws = {'api_base_url': 'http://whisper.example.com/v1', 'api_key': '', 'api_model': 'm',
          'language': 'en', 'skip_flac_compression': True}
    try:
        with patch.object(transcriber_mod.remote, 'request_transcription', fake_request), \
             patch.object(Transcriber, 'preprocess_audio', return_value=None):
            Transcriber()._transcribe_via_api(
                audio.name, ws, language_override=language_override, vad_filter=False, detection=detection)
    finally:
        os.unlink(audio.name)
    return sent


def test_api_request_with_auto_omits_the_language_and_stores_a_code():
    detection = {}
    sent = _api_call({'language': 'fr', 'segments': []}, detection, 'auto')
    assert 'language' not in sent
    assert detection == {'language': 'fr'}


def test_api_response_with_a_language_name_is_not_usable():
    detection = {}
    _api_call({'language': 'french', 'segments': []}, detection)
    assert detection == {}


def test_api_request_keeps_the_pinned_language_without_detection():
    assert _api_call({'segments': []}, None)['language'] == 'en'
