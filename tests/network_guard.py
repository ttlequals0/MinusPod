"""Autouse guards: a test that opens a socket to a real host fails, naming the test.

Allowed: loopback, AF_UNIX, and any test marked `allow_network`. DNS lookups are not blocked.
The registry default for the AdSieve server URL is unreachable under pytest.
"""
import ipaddress
import socket

import pytest

import community_consent

# Reserved TLD: never resolves, so an unset server URL cannot reach production.
UNREACHABLE_SERVER_URL = 'https://adsieve.invalid'

_real_connect = socket.socket.connect
_real_connect_ex = socket.socket.connect_ex


class NetworkAccessError(AssertionError):
    """A test tried to open a socket to a non-loopback host."""


def is_loopback_host(host) -> bool:
    if host is None or host in ('', 'localhost'):
        return True
    if isinstance(host, bytes):
        host = host.decode('ascii', 'ignore')
    try:
        return ipaddress.ip_address(host.strip('[]')).is_loopback
    except ValueError:
        return False


def _hits(request) -> list:
    """Blocked attempts of this test; a guard test clears it after asserting the block."""
    if not hasattr(request.node, 'network_hits'):
        request.node.network_hits = []
    return request.node.network_hits


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch, request):
    """Fail a test whose socket connects to a non-loopback host."""
    hits = _hits(request)
    nodeid = request.node.nodeid
    allowed = request.node.get_closest_marker('allow_network') is not None

    def checked(real, name):
        def call(self, address, *args):
            if isinstance(address, tuple) and not is_loopback_host(address[0]):
                hits.append(f'{name}({address[0]})')
                raise NetworkAccessError(f"{nodeid} reached {name}({address[0]}); use a fake or mark allow_network")
            return real(self, address, *args)
        return call

    if not allowed:
        monkeypatch.setattr(socket.socket, 'connect', checked(_real_connect, 'connect'))
        monkeypatch.setattr(socket.socket, 'connect_ex', checked(_real_connect_ex, 'connect_ex'))
    yield
    if hits and not allowed:
        # Product except blocks can swallow the raised error, so the record decides.
        pytest.fail(f"{nodeid} reached {', '.join(sorted(set(hits)))}; use a fake or mark allow_network",
                    pytrace=False)


@pytest.fixture(autouse=True)
def _unreachable_default_adsieve_url(monkeypatch):
    """With no stored URL the AdSieve client would use production; point the default at a name that cannot resolve."""
    real_default = community_consent.registry_default
    monkeypatch.setattr(
        community_consent, 'registry_default',
        lambda key: UNREACHABLE_SERVER_URL if key == community_consent.SERVER_URL_KEY else real_default(key))
