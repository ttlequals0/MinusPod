"""The tokenless first-run allow-list: loopback, RFC 1918 and link-local only."""
import pytest

from utils.trusted_proxy import is_tokenless_setup_peer


@pytest.mark.parametrize('address', [
    '127.0.0.1', '127.255.255.255', '10.0.0.0', '10.255.255.255', '172.16.0.0', '172.17.0.1', '172.31.255.255',
    '192.168.0.1', '192.168.255.255', '169.254.0.1', '169.254.255.255',
    '::1', 'fc00::1', 'fdff::1', 'fe80::1', 'febf::1', '::ffff:10.0.0.1', '::ffff:192.168.1.20', '::ffff:127.0.0.1',
])
def test_allowed(address):
    assert is_tokenless_setup_peer(address) is True


@pytest.mark.parametrize('address', [
    '172.15.255.255', '172.32.0.0', '11.0.0.0', '9.255.255.255', '192.167.255.255', '192.169.0.0', '169.253.255.255',
    '169.255.0.0', '128.0.0.1', '100.64.0.1', '100.127.255.255', '203.0.113.5', '198.51.100.7', '0.0.0.0',
    '224.0.0.1', '255.255.255.255', '8.8.8.8', '93.184.216.34', '::ffff:8.8.8.8', '::ffff:100.64.0.1', '::',
    '2001:4860:4860::8888', 'ff02::1', 'fec0::1', 'fe00::1', '2001:db8::1', 'garbage', '', None,
])
def test_not_allowed(address):
    assert is_tokenless_setup_peer(address) is False
