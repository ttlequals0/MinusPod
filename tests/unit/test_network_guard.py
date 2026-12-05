"""The network guards stop a real AdSieve or socket request and let loopback through."""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import community_client
import community_consent
from tests import network_guard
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


def test_connect_with_no_running_test_is_blocked_and_recorded():
    before = len(network_guard._orphans)
    saved, network_guard._current = network_guard._current, None
    try:
        with pytest.raises(NetworkAccessError, match='no running test'):
            socket.socket().connect(('192.0.2.1', 80))
    finally:
        network_guard._current = saved
    entry = network_guard._orphans.pop()
    assert len(network_guard._orphans) == before and '192.0.2.1' in entry


def test_orphan_from_a_background_thread_names_the_thread():
    saved, network_guard._current = network_guard._current, None
    errors = []

    def connect():
        try:
            socket.socket().connect(('192.0.2.1', 80))
        except NetworkAccessError as exc:
            errors.append(exc)

    thread = threading.Thread(target=connect, name='late-sender')
    thread.start()
    thread.join()
    network_guard._current = saved
    assert len(errors) == 1 and 'late-sender' in network_guard._orphans.pop()


@pytest.mark.parametrize('lookup', [socket.getaddrinfo, socket.gethostbyname, socket.gethostbyname_ex])
def test_dns_lookup_of_a_public_name_is_blocked(request, lookup):
    with pytest.raises(NetworkAccessError, match='public-host'):
        lookup('public-host.test')
    assert any('public-host' in h for h in request.node.network_hits)
    request.node.network_hits.clear()


def test_loopback_and_literal_lookups_still_resolve():
    assert socket.getaddrinfo('localhost', 80)
    assert socket.getaddrinfo('127.0.0.1', 80)
    assert socket.getaddrinfo('192.0.2.1', 80)
    assert socket.gethostbyname('127.0.0.1') == '127.0.0.1'


def test_dns_lookup_with_no_running_test_is_blocked_and_recorded():
    saved, network_guard._current = network_guard._current, None
    try:
        with pytest.raises(NetworkAccessError, match='no running test'):
            socket.getaddrinfo('example.com', 80)
    finally:
        network_guard._current = saved
    assert 'getaddrinfo(example.com)' in network_guard._orphans.pop()


@pytest.mark.allow_network
def test_allow_network_marker_lets_a_lookup_reach_the_resolver():
    guarded = network_guard._guarded_lookup(lambda *a, **k: [('real',)], 'getaddrinfo')
    assert guarded('example.com', 80) == [('real',)]
