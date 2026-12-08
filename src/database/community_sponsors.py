"""The AdSieve server's sponsor list in community_sponsors: display only, never read by detection or matching."""
import json


class CommunitySponsorMixin:
    """Atomic replace and read of the cached network sponsor list."""

    def replace_community_sponsors(self, rows: list[dict], fetched_at: str) -> None:
        """Swap every row in one transaction; the caller has already validated `rows`."""
        with self.settings_transaction() as conn:
            conn.execute("DELETE FROM community_sponsors")
            conn.executemany(
                "INSERT INTO community_sponsors (name, aliases, patterns, seed, keys, fetched_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(r['name'], json.dumps(r['aliases']), r['patterns'], 1 if r['seed'] else 0,
                  json.dumps(r['keys']), fetched_at) for r in rows])

    def get_community_sponsors(self) -> list[dict]:
        """Stored rows by name, with aliases and keys decoded."""
        rows = self.get_connection().execute(
            "SELECT name, aliases, patterns, seed, keys FROM community_sponsors "
            "ORDER BY name COLLATE NOCASE, id").fetchall()
        return [{'name': r['name'], 'aliases': json.loads(r['aliases']), 'patterns': r['patterns'],
                 'seed': bool(r['seed']), 'keys': json.loads(r['keys'])} for r in rows]
