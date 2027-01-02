"""The default client address uses the client port only when the served URL is on the main port."""
import json
from unittest.mock import patch

import pytest

from client_api import shapes


class _Db:
    def __init__(self, stored=''):
        self.stored = stored

    def get_setting(self, key):
        return self.stored if key == 'client_addresses' else None


def _addresses(base, stored='', monkeypatch=None):
    with patch.object(shapes, 'served_base_url', return_value=base):
        return shapes.addresses(_Db(stored))


@pytest.fixture(autouse=True)
def _ports(monkeypatch):
    monkeypatch.delenv('MINUSPOD_PORT', raising=False)
    monkeypatch.delenv('MINUSPOD_FEED_PORT', raising=False)
    monkeypatch.setenv('MINUSPOD_CLIENT_PORT', '8443')


@pytest.mark.parametrize('base,expected', [
    ('http://192.168.1.5:8000', 'http://192.168.1.5:8443'),
    ('http://192.168.1.5:8000/pod', 'http://192.168.1.5:8443/pod'),
    ('http://[fd00::5]:8000', 'http://[fd00::5]:8443'),
    ('192.168.1.5:8000', '192.168.1.5:8443'),
])
def test_the_client_port_replaces_the_main_port(base, expected):
    assert _addresses(base) == [expected]


@pytest.mark.parametrize('base', ['https://pods.example.com', 'http://pods.example.com', 'https://pods.example.com:9000'])
def test_no_explicit_port_or_another_port_is_unchanged(base):
    assert _addresses(base) == [base]


def test_an_unset_client_port_leaves_the_address_unchanged(monkeypatch):
    monkeypatch.delenv('MINUSPOD_CLIENT_PORT')
    assert _addresses('http://192.168.1.5:8000') == ['http://192.168.1.5:8000']


def test_a_custom_main_port_is_the_one_replaced(monkeypatch):
    monkeypatch.setenv('MINUSPOD_PORT', '9000')
    assert _addresses('http://192.168.1.5:9000') == ['http://192.168.1.5:8443']
    assert _addresses('http://192.168.1.5:8000') == ['http://192.168.1.5:8000']


def test_a_stored_list_is_never_rewritten():
    stored = json.dumps(['http://192.168.1.5:8000'])
    assert _addresses('http://10.0.0.1:8000', stored) == ['http://192.168.1.5:8000']
