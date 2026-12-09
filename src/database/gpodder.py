"""gPodder sync: the change counter and the record of what was pushed per device."""
from utils.time import utc_now_iso


class GpodderMixin:
    """gpodder_pushed rows and the change counter."""

    def bump_gpodder_change(self, conn=None) -> None:
        """Count a feed change; pass the caller's conn so the bump commits or rolls back with it."""
        own_conn = conn is None
        if own_conn:
            conn = self.get_connection()
        now = utc_now_iso()
        conn.execute(
            "INSERT INTO settings (key, value, is_default, updated_at) "
            "VALUES ('gpodder_change_seq', '1', 0, ?), ('gpodder_changed_at', ?, 0, ?) "
            "ON CONFLICT(key) DO UPDATE SET is_default = 0, updated_at = excluded.updated_at, "
            "value = CASE WHEN key = 'gpodder_change_seq' THEN CAST(CAST(value AS INTEGER) + 1 AS TEXT) "
            "ELSE excluded.value END", (now, now, now))
        if own_conn and not self.in_settings_transaction():
            conn.commit()

    def gpodder_settings(self) -> dict[str, str]:
        """Every gpodder_ settings row in one query."""
        rows = self.get_connection().execute(
            "SELECT key, value FROM settings WHERE key LIKE 'gpodder\\_%' ESCAPE '\\'").fetchall()
        return {row['key']: row['value'] for row in rows}

    def gpodder_pushed_rows(self, device_id: str) -> list[dict]:
        rows = self.get_connection().execute(
            "SELECT url, server_url, kind, slug FROM gpodder_pushed WHERE device_id = ? ORDER BY url, kind",
            (device_id,)).fetchall()
        return [dict(row) for row in rows]

    def gpodder_record_push(self, device_id: str, added: list[dict], removed_urls: list[str],
                            upstream_removed: list[dict], gone_slugs: list[str] = ()) -> None:
        """Apply one successful push in one transaction; gone_slugs drop that device's upstream_removed rows."""
        now = utc_now_iso()
        inserts = [(device_id, i['url'], i.get('server_url'), 'served', i.get('slug'), now) for i in added]
        inserts += [(device_id, i['url'], None, 'upstream_removed', i.get('slug'), now) for i in upstream_removed]
        with self.transaction(immediate=True) as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO gpodder_pushed (device_id, url, server_url, kind, slug, pushed_at) "
                "VALUES (?, ?, ?, ?, ?, ?)", inserts)
            conn.executemany("DELETE FROM gpodder_pushed WHERE device_id = ? AND url = ? AND kind = 'served'",
                             [(device_id, url) for url in removed_urls])
            conn.executemany("DELETE FROM gpodder_pushed WHERE device_id = ? AND slug = ? AND kind = 'upstream_removed'",
                             [(device_id, slug) for slug in gone_slugs])

    def gpodder_clear_pushed(self) -> None:
        with self.transaction(immediate=True) as conn:
            conn.execute("DELETE FROM gpodder_pushed")

    def gpodder_pushed_counts(self) -> dict[str, int]:
        rows = self.get_connection().execute(
            "SELECT device_id, COUNT(*) AS n FROM gpodder_pushed WHERE kind = 'served' GROUP BY device_id").fetchall()
        return {row['device_id']: row['n'] for row in rows}
