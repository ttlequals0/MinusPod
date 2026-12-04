"""The network guards stop a real AdSieve or socket request and let loopback through."""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import community_client
import community_consent
from tests.network_guard import NetworkAccessError, UNREACHABLE_SERVER_URL


class _Health(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({'status': 'ok'}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def loopback_server():
    server = HTTPServer(('127.0.0.1', 0), _Health)
    thread = threading.Thread(target=server.serve_forever, name='guard-test-server')
    thread.start()
    yield server
    server.shutdown()
    server.server_close()
    thread.join()


def test_real_adsieve_client_cannot_connect_to_a_real_host(request):
    result = community_client.get_health('https://192.0.2.1')
    assert result.status != 'ok'
    assert any(h.startswith('connect') for h in request.node.network_hits)
    request.node.network_hits.clear()


def test_default_server_url_is_unreachable_under_pytest(temp_db):
    assert community_consent.server_url(temp_db) == UNREACHABLE_SERVER_URL


def test_socket_guard_blocks_a_non_loopback_connect(request):
    with pytest.raises(NetworkAccessError, match='connect'):
        socket.create_connection(('192.0.2.1', 80), timeout=1)
    request.node.network_hits.clear()


def test_loopback_fake_server_still_works(loopback_server):
    url = f'http://127.0.0.1:{loopback_server.server_port}'
    result = community_client.get_health(url)
    assert result.status == 'ok'
