"""Which existing feed a device's follow binds to: the feed at the address it asked for, and nothing else."""
from client_api.feed_add import FetchedFeed
from utils.source_guid import derived_guid


def lookup_before_fetch(url: str, by_address: dict) -> dict | None:
    """The feed at the address, when the server already has it; no fetch is needed."""
    return by_address.get(derived_guid(url))


def bind_after_fetch(db, fetched: FetchedFeed) -> dict | None:
    """The feed at the fetched address, or at the address its own fetch permanently redirected to; None means add a feed.

    A guid, a moved-feed notice or a redirect is evidence only about the feed that declares it, so none of them binds
    a follow to another feed's key.
    """
    by_address = db.get_podcast_rows_by_addresses([fetched.url, fetched.canonical])
    return by_address.get(derived_guid(fetched.url)) or by_address.get(derived_guid(fetched.canonical))
