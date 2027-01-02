"""Which existing feed a device's follow binds to: the address first, then a shared show key only when something corroborates it."""
from urllib.parse import urlsplit

from client_api.feed_add import FetchedFeed
from utils.source_guid import STATUS_DERIVED, derived_guid
from utils.url import normalize_host


def _host(url: str | None) -> str:
    try:
        return normalize_host(urlsplit((url or '').strip()).hostname or '')
    except ValueError:
        return ''


def corroborated_cheaply(row: dict, url: str) -> bool:
    """A key match that needs no fetch to trust: the feed was added by the administrator, or the addresses share a host."""
    return row.get('added_by_profile_id') is None or (_host(url) != '' and _host(url) == _host(row.get('source_url')))


def corroborated(row: dict, fetched: FetchedFeed) -> bool:
    """A feed that shares the fetched feed's key is the same show: cheap corroboration, the fetched feed's permanent redirect or moved-feed notice points at it, or both derive one canonical address."""
    if corroborated_cheaply(row, fetched.url):
        return True
    if derived_guid(row.get('source_url')) == derived_guid(fetched.canonical):
        return True
    return (row.get('source_guid_status') == STATUS_DERIVED and fetched.source_guid_status == STATUS_DERIVED
            and bool(row.get('source_guid')) and row['source_guid'] == fetched.source_guid)


def lookup_before_fetch(url: str, client_key: str | None, by_address: dict, by_key: dict) -> tuple[dict | None, dict | None]:
    """(bound, candidate): the feed at the address, or a key match that is cheaply corroborated; else the key match that a fetch may still corroborate."""
    found = by_address.get(derived_guid(url))
    if found is not None:
        return found, None
    candidate = by_key.get(client_key.strip().lower()) if client_key and client_key.strip() else None
    if candidate is not None and corroborated_cheaply(candidate, url):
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
