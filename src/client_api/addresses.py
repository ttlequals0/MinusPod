"""Validation of the address list that clients use to reach this server."""
from utils.address import normalize_address


def normalize_addresses(value) -> tuple[list[str] | None, str | None]:
    """(clean list without duplicates, None) or (None, error message)."""
    if not isinstance(value, list):
        return None, 'addresses must be an array of URLs'
    clean: list[str] = []
    for entry in value:
        address, problem = normalize_address(entry)
        if problem:
            return None, f'addresses: {problem}'
        if address not in clean:
            clean.append(address)
    return clean, None
