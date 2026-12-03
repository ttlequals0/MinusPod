"""SQLite helpers shared by the database modules."""

# SQLite caps bound variables per statement, so IN clauses are chunked.
SQL_VAR_CHUNK = 500


def chunked(items, size: int = SQL_VAR_CHUNK):
    """Yield successive slices small enough for one SQLite IN clause."""
    for i in range(0, len(items), size):
        yield items[i:i + size]
