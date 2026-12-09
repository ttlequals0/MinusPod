"""Tests for utils.community_tags seed loader, contract pin and PII helpers."""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from utils.community_tags import (  # noqa: E402
    CONSUMER_EMAIL_DOMAINS,
    PINNED_CONTRACT_VERSION,
    is_tollfree,
    sponsor_seed,
)


def test_sponsor_seed_rows_have_name_and_aliases_only():
    seed = sponsor_seed()
    assert len(seed) == 254
    for row in seed:
        assert row.keys() == {'name', 'aliases'}
        assert isinstance(row['aliases'], list)


def test_pinned_contract_version():
    assert PINNED_CONTRACT_VERSION == '0.19.0'


def test_consumer_email_domains_complete():
    expected = {
        'gmail.com', 'yahoo.com', 'aol.com', 'hotmail.com', 'outlook.com',
        'icloud.com', 'me.com', 'mac.com', 'protonmail.com', 'proton.me',
    }
    assert expected.issubset(CONSUMER_EMAIL_DOMAINS)


def test_is_tollfree_classification():
    # NANP toll-free numbers
    assert is_tollfree('1-800-555-1234') is True
    assert is_tollfree('(866) 555-1234') is True
    assert is_tollfree('877-555-1234') is True
    # Not toll-free
    assert is_tollfree('212-555-1234') is False
    assert is_tollfree('+1-415-555-1234') is False
    # UK toll-free
    assert is_tollfree('0800-555-1234') is True
    # AU toll-free
    assert is_tollfree('1800-555-1234') is True
