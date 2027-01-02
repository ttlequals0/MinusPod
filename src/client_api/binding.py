"""Which existing feed a device's follow binds to: the address first, then a shared show key only when something corroborates it."""
from dataclasses import replace

from client_api.feed_add import FetchedFeed
from utils.source_guid import STATUS_DERIVED, derived_guid


def corroborated_cheaply(row: dict) -> bool:
    """A key match that needs no fetch to trust: the feed was added by the administrator."""
    return not row.get('device_added')


def corroborated(row: dict, fetched: FetchedFeed) -> bool:
    """A feed that shares the fetched feed's key is the same show: the administrator added it, or a permanent redirect or moved-feed notice links the two addresses.

    Host equality is not evidence: shows share hosts.
    """
    if corroborated_cheaply(row):
        return True
    keyed_by = (row.get('source_guid') or '').lower()
    return (derived_guid(row.get('source_url')) == derived_guid(fetched.canonical)
            or (row.get('source_guid_status') == STATUS_DERIVED and keyed_by in (
                derived_guid(fetched.canonical), derived_guid(fetched.url))))


def lookup_before_fetch(url: str, client_key: str | None, by_address: dict, by_key: dict) -> tuple[dict | None, dict | None]:
    """(bound, candidate): the feed at the address, or a key match that is cheaply corroborated; else the key match that a fetch may still corroborate."""
    found = by_address.get(derived_guid(url))
    if found is not None:
        return found, None
    candidate = by_key.get(client_key.strip().lower()) if client_key and client_key.strip() else None
    if candidate is not None and corroborated_cheaply(candidate):
        return candidate, None
    return None, candidate


def bind_after_fetch(db, fetched: FetchedFeed) -> dict | None:
    """The existing feed a fetched feed binds to: one at its address or canonical address, else the first feed of its key that corroborates it; None means add a separate feed."""
    by_address = db.get_podcast_rows_by_addresses([fetched.url, fetched.canonical])
    found = by_address.get(derived_guid(fetched.url)) or by_address.get(derived_guid(fetched.canonical))
    if found is not None:
        return found
    sharing = db.get_podcast_rows_sharing_show_keys([fetched.show_key]).get(fetched.show_key.lower(), [])
    return next((row for row in sharing if corroborated(row, fetched)), None)


def bind_or_rekey(db, fetched: FetchedFeed) -> tuple[dict | None, FetchedFeed]:
    """(existing feed, feed to create): an uncorroborated key collision is created under the key of its own address, so keys stay unique."""
    found = bind_after_fetch(db, fetched)
    if found is not None or not db.get_podcast_rows_sharing_show_keys([fetched.show_key]).get(fetched.show_key.lower()):
        return found, fetched
    own = derived_guid(fetched.url)
    return None, replace(fetched, source_guid=own, source_guid_status=STATUS_DERIVED, show_key=own)
