"""A body shorter than its Content-Length must fail the download, not be stored as complete."""
import http.server
import os
import threading
from unittest.mock import patch

import pytest
import requests

from transcriber import Transcriber
from utils.safe_http import stream_to_file_capped

DECLARED = 5000
SENT = 700


class _ShortHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'audio/mpeg')
        self.send_header('Content-Length', str(DECLARED))
        self.end_headers()
        self.wfile.write(b'ID3' + bytes(SENT - 3))
        self.wfile.flush()
        self.close_connection = True

    def log_message(self, *args):
        pass


@pytest.fixture
def short_server():
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _ShortHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_address[1]}/ep.mp3'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def test_requests_raises_on_a_short_body(short_server, tmp_path):
    response = requests.get(short_server, stream=True, timeout=5)
    with open(tmp_path / 'out', 'wb') as fh, pytest.raises(requests.exceptions.RequestException):
        stream_to_file_capped(response, fh, 10 * DECLARED)


def test_download_audio_returns_none_and_removes_the_temp_file(short_server):
    created = []
    real = os.unlink

    def spy(path, *args, **kwargs):
        created.append(path)
        return real(path, *args, **kwargs)

    # The SSRF guard refuses loopback, so the real requests read is reached through a plain get.
    with patch('transcriber.safe_get',
               side_effect=lambda url, **kw: requests.get(url, stream=True, timeout=5, headers=kw['headers'])), \
         patch('transcriber.common.unlink_quiet', side_effect=lambda p: p and spy(p)):
        assert Transcriber().download_audio(short_server) is None
    assert created and not os.path.exists(created[0])
