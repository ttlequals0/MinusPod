"""The ShowPreview of a feed address: what a device sees before it follows."""
from client_api.binding import lookup_before_fetch
from client_api.playback import show_key
from utils.source_guid import STATUS_PRIVATE, derived_guid, resolve_source_guid


def previews(db, rows: list[dict]) -> list[dict]:
    """ShowPreview objects for cleaned rows (title, feedUrl, author, description, artworkUrl), in one lookup of the server's feeds."""
    by_address = db.get_podcast_rows_by_addresses([row['feedUrl'] for row in rows])
    out = []
    for row in rows:
        existing = lookup_before_fetch(row['feedUrl'], by_address)
        out.append({**row, 'showKey': preview_key(row['feedUrl'], existing), 'onServer': existing is not None})
    return out


def preview_key(url: str, existing: dict | None) -> str | None:
    """The key the server holds the feed under, else the key a follow of the address gets; None for an address judged private."""
    if existing is not None:
        return show_key(existing)
    return None if resolve_source_guid(url)[1] == STATUS_PRIVATE else derived_guid(url)
