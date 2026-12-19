"""Culvert contract version: the compatibility rule and the pause."""
import pytest

import culvert_contract as contract
from community_contract import contract_compatible as adsieve_compatible
from utils.contract_version import version_compatible


def test_pinned_version():
    assert contract.PINNED_CONTRACT_VERSION == '0.1.0'


@pytest.mark.parametrize('relay, expected', [
    ('0.1.0', True), ('0.1.9', True), ('0.2.0', True), ('0.20.1', True), ('0.001.0', True),
    ('0.0.9', False), ('1.1.0', False), ('1.0.0', False),
    (None, None), ('', None), ('0.1', None), ('v0.1.0', None), ('0.1.0-rc1', None), ('abc', None), (1, None),
])
def test_contract_truth_table(relay, expected):
    assert contract.contract_compatible(relay) is expected


@pytest.mark.parametrize('relay', ['0.0.9', '1.1.0'])
def test_incompatible_relay_pauses_with_both_versions(relay):
    assert contract.paused_reason(relay) == (contract.REASON_MISMATCH, relay, '0.1.0')
    assert contract.REASON_MISMATCH == 'contract_mismatch'


@pytest.mark.parametrize('relay', ['0.1.0', '0.2.0', None, '', 'garbage', '0.1'])
def test_compatible_or_unknown_relay_never_pauses(relay):
    assert contract.paused_reason(relay) is None


@pytest.mark.parametrize('server, pin', [('0.19.0', '0.19.0'), ('0.20.0', '0.19.0'), ('0.18.0', '0.19.0'),
                                         ('1.0.0', '0.19.0'), (None, '0.19.0'), ('x', '0.19.0')])
def test_adsieve_rule_is_the_shared_rule(server, pin):
    assert adsieve_compatible(server, pin) is version_compatible(server, pin)
