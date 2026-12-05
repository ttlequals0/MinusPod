"""Autouse guards: a test that opens a socket to a real host fails, naming the test.

Allowed: loopback, AF_UNIX, and any test marked `allow_network`. DNS lookups are not blocked.
Wrappers are installed once per process; a blocked connect with no running test fails the session.
The registry default for the AdSieve server URL is unreachable under pytest.
"""
import ipaddress
import socket
import threading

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


class _Current:
    """The running test: its node id, whether sockets are allowed and the blocked attempts."""

    def __init__(self, nodeid, allowed, hits):
        self.nodeid = nodeid
        self.allowed = allowed
        self.hits = hits


_lock = threading.Lock()
_current = None
_orphans = []
_controller_orphans = []
_installed = False


def _guarded(real, name):
    # connect_ex raises too: a swallowed errno could let product code retry or hide the block.
    def call(self, address, *args):
        if isinstance(address, tuple) and not is_loopback_host(address[0]):
            entry = f'{name}({address[0]})'
            with _lock:
                current = _current
                if current is None:
                    _orphans.append(f'{entry} from thread {threading.current_thread().name}')
                    owner = 'no running test'
                elif not current.allowed:
                    current.hits.append(entry)
                    owner = current.nodeid
                else:
                    owner = None
            if owner is not None:
                raise NetworkAccessError(f"{owner} reached {entry}; use a fake or mark allow_network")
        return real(self, address, *args)
    return call


def install():
    """Wrap connect once per process; the wrappers are never removed."""
    global _installed
    if not _installed:
        _installed = True
        socket.socket.connect = _guarded(_real_connect, 'connect')
        socket.socket.connect_ex = _guarded(_real_connect_ex, 'connect_ex')


def _hits(request) -> list:
    """Blocked attempts of this test; a guard test clears it after asserting the block."""
    if not hasattr(request.node, 'network_hits'):
        request.node.network_hits = []
    return request.node.network_hits


@pytest.fixture(autouse=True)
def _no_real_network(request):
    """Fail a test whose socket connects to a non-loopback host."""
    global _current
    hits = _hits(request)
    nodeid = request.node.nodeid
    allowed = request.node.get_closest_marker('allow_network') is not None
    with _lock:
        _current = _Current(nodeid, allowed, hits)
    yield
    with _lock:
        _current = None
        seen = list(hits)
    if seen and not allowed:
        # Product except blocks can swallow the raised error, so the record decides.
        pytest.fail(f"{nodeid} reached {', '.join(sorted(set(seen)))}; use a fake or mark allow_network",
                    pytrace=False)


def pytest_sessionfinish(session, exitstatus):
    """Fail the session when a connect was blocked outside any test."""
    workeroutput = getattr(session.config, 'workeroutput', None)
    if workeroutput is not None:
        workeroutput['network_orphans'] = list(_orphans)
    elif _orphans or _controller_orphans:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.hookimpl(optionalhook=True)
def pytest_testnodedown(node, error):
    _controller_orphans.extend(getattr(node, 'workeroutput', {}).get('network_orphans', []))


def pytest_terminal_summary(terminalreporter):
    found = _orphans + _controller_orphans
    if found:
        terminalreporter.section('network guard: connects outside any test', red=True)
        for entry in found:
            terminalreporter.line(f'ORPHAN NETWORK CONNECT: {entry}')


@pytest.fixture(autouse=True)
def _unreachable_default_adsieve_url(monkeypatch):
    """With no stored URL the AdSieve client would use production; point the default at a name that cannot resolve."""
    real_default = community_consent.registry_default
    monkeypatch.setattr(
        community_consent, 'registry_default',
        lambda key: UNREACHABLE_SERVER_URL if key == community_consent.SERVER_URL_KEY else real_default(key))
