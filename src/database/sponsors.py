"""Sponsor management mixin for MinusPod database."""
import json
import logging

from utils.markers import normalize_sponsor_key

logger = logging.getLogger(__name__)

# True when the row's aliases JSON holds the bound name; NULL (falsy) when the aliases are not valid JSON.
_ALIAS_MATCH_SQL = (
    "CASE WHEN json_valid(aliases) THEN EXISTS (SELECT 1 FROM json_each(aliases) "
    "WHERE LOWER(TRIM(value)) = LOWER(?)) END"
)


class SponsorMixin:
    """Known sponsors and normalization management methods."""

    def get_known_sponsors(self, active_only: bool = True) -> list[dict]:
        """Get all known sponsors."""
        conn = self.get_connection()
        query = "SELECT * FROM known_sponsors"
        if active_only:
            query += " WHERE is_active = 1"
        query += " ORDER BY name"
        cursor = conn.execute(query)
        return [dict(row) for row in cursor.fetchall()]

    def get_accepted_submission_sponsor_names(self, results: tuple[str, ...]) -> list[str]:
        """Names and aliases of sponsors that own a pattern whose AdSieve submission ended in one of `results`."""
        marks = ','.join('?' * len(results))
        rows = self.get_connection().execute(
            "SELECT DISTINCT ks.name, ks.aliases FROM ad_patterns ap "  # noqa: S608
            f"JOIN known_sponsors ks ON ks.id = ap.sponsor_id WHERE ap.community_submit_result IN ({marks})",
            results).fetchall()
        names = []
        for row in rows:
            names.append(row['name'])
            try:
                aliases = json.loads(row['aliases'] or '[]')
            except json.JSONDecodeError:
                aliases = []
            if isinstance(aliases, list):
                names.extend(a for a in aliases if isinstance(a, str))
        return names

    def get_known_sponsor_by_id(self, sponsor_id: int) -> dict | None:
        """Get a single sponsor by ID."""
        conn = self.get_connection()
        cursor = conn.execute(
            "SELECT * FROM known_sponsors WHERE id = ?", (sponsor_id,)
        )
        row = cursor.fetchone()
        return dict(row) if row else None

    def get_known_sponsor_by_name(self, name: str, conn=None) -> dict | None:
        """Get a sponsor by name."""
        conn = conn if conn is not None else self.get_connection()
        cursor = conn.execute(
            "SELECT * FROM known_sponsors WHERE LOWER(name) = LOWER(?)", (name,)
        )
        row = cursor.fetchone()
        return dict(row) if row else None

    def get_active_sponsor_by_name_or_alias(self, name: str, conn=None) -> dict | None:
        """The active sponsor named `name`, else the active one carrying it as an alias."""
        conn = conn if conn is not None else self.get_connection()
        row = conn.execute(
            "SELECT * FROM known_sponsors WHERE is_active = 1 AND LOWER(name) = LOWER(?)", (name,)
        ).fetchone()
        if row is None:
            row = conn.execute(
                f"SELECT * FROM known_sponsors WHERE is_active = 1 AND {_ALIAS_MATCH_SQL} "  # noqa: S608
                "ORDER BY id LIMIT 1", (name.strip(),)
            ).fetchone()
        return dict(row) if row else None

    def find_sponsor_name_conflict(self, name: str, exclude_id: int | None = None, conn=None) -> dict | None:
        """Another row, active or not, with this name, or an active one that carries it as an alias (case-insensitive)."""
        conn = conn if conn is not None else self.get_connection()
        row = conn.execute(
            "SELECT * FROM known_sponsors WHERE id IS NOT ? AND (LOWER(name) = LOWER(?) OR (is_active = 1 AND "  # noqa: S608
            f"{_ALIAS_MATCH_SQL})) ORDER BY id LIMIT 1",
            (exclude_id, name.strip(), name.strip())).fetchone()
        return dict(row) if row else None

    def get_sponsor_segment_categories(self) -> dict[str, str]:
        """Lowercased sponsor names and aliases mapped to their segment category."""
        conn = self.get_connection()
        cursor = conn.execute(
            "SELECT name, aliases, segment_category FROM known_sponsors "
            "WHERE is_active = 1 AND segment_category IS NOT NULL"
        )
        result = {}
        for row in cursor.fetchall():
            try:
                aliases = json.loads(row['aliases'] or '[]')
            except json.JSONDecodeError:
                aliases = []
            for name in [row['name'], *aliases]:
                if isinstance(name, str) and name.strip():
                    result[normalize_sponsor_key(name)] = row['segment_category']
        return result

    def create_known_sponsor(self, name: str, aliases: list[str] = None,
                              category: str = None, common_ctas: list[str] = None,
                              segment_category: str = None, origin: str = None,
                              conn=None) -> int:
        """Create a known sponsor. Returns sponsor ID."""
        owns_connection = conn is None
        conn = conn if conn is not None else self.get_connection()
        cursor = conn.execute(
            """INSERT INTO known_sponsors
               (name, aliases, category, common_ctas, segment_category, origin)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (name, json.dumps(aliases or []), category,
             json.dumps(common_ctas or []),
             segment_category, origin)
        )
        if owns_connection:
            conn.commit()
        return cursor.lastrowid

    # Bumped on each flip so SponsorService drops its cached prompt list.
    sponsor_origin_epoch = 0

    def note_sponsors_changed(self) -> None:
        """Make every SponsorService drop its cached sponsors after a write that did not go through it."""
        self.sponsor_origin_epoch += 1

    def _mark_sponsor_local(self, conn, sponsor_id) -> None:
        """An operator action turns a sync-created sponsor into a local one; the create and update methods never do."""
        if sponsor_id is not None and conn.execute(
                "UPDATE known_sponsors SET origin = NULL WHERE id = ? AND origin IS NOT NULL",
                (sponsor_id,)).rowcount:
            self.sponsor_origin_epoch += 1

    def mark_sponsor_local(self, sponsor_id) -> None:
        """Make a sync-created sponsor local after an operator action; a no-op for local ones."""
        conn = self.get_connection()
        self._mark_sponsor_local(conn, sponsor_id)
        conn.commit()

    def update_known_sponsor(self, sponsor_id: int, **kwargs) -> bool:
        """Update a known sponsor."""
        conn = self.get_connection()

        fields = []
        values = []
        for key, value in kwargs.items():
            if key in ('name', 'category', 'segment_category', 'is_active'):
                fields.append(f"{key} = ?")
                values.append(value)
            elif key in ('aliases', 'common_ctas'):
                fields.append(f"{key} = ?")
                values.append(json.dumps(value) if isinstance(value, list) else value)

        if not fields:
            return False

        values.append(sponsor_id)
        conn.execute(
            f"UPDATE known_sponsors SET {', '.join(fields)} WHERE id = ?",  # noqa: S608
            values
        )
        self._mark_sponsor_local(conn, sponsor_id)
        conn.commit()
        if 'name' in kwargs:
            self.bump_pattern_generation()
        return True

    def hard_delete_known_sponsor(self, sponsor_id: int) -> tuple:
        """Permanently remove a known sponsor; linked ad_patterns are unlinked (sponsor_id NULL), not deleted.

        Returns (deleted, unlinked_patterns).
        """
        # immediate=True: the unlink + delete must be atomic and races with
        # concurrent writers (issue #566); see transaction() for the why.
        with self.transaction(immediate=True) as conn:
            unlinked = conn.execute(
                "UPDATE ad_patterns SET sponsor_id = NULL WHERE sponsor_id = ?",
                (sponsor_id,)
            ).rowcount
            cursor = conn.execute(
                "DELETE FROM known_sponsors WHERE id = ?", (sponsor_id,)
            )
        self.bump_pattern_generation()
        return cursor.rowcount > 0, unlinked

    # The two stats helpers below query ad_patterns but live here because they
    # exist to enrich sponsor payloads (list/detail), not for pattern analysis.

    def get_sponsor_pattern_stats(self) -> dict[int, dict]:
        """Map sponsor_id -> {pattern_count, last_matched_at} aggregated over
        active ad_patterns. One query, used to enrich the sponsor list."""
        conn = self.get_connection()
        cursor = conn.execute(
            """SELECT sponsor_id,
                      COUNT(*) AS pattern_count,
                      MAX(last_matched_at) AS last_matched_at
               FROM ad_patterns
               WHERE is_active = 1 AND sponsor_id IS NOT NULL
               GROUP BY sponsor_id"""
        )
        return {
            row['sponsor_id']: {
                'pattern_count': row['pattern_count'],
                'last_matched_at': row['last_matched_at'],
            }
            for row in cursor
        }

    def get_sponsor_pattern_stats_by_id(self, sponsor_id: int) -> dict:
        """Pattern stats for a single sponsor via the indexed sponsor_id lookup,
        avoiding a full aggregate scan for the detail endpoint."""
        conn = self.get_connection()
        row = conn.execute(
            """SELECT COUNT(*) AS pattern_count,
                      MAX(last_matched_at) AS last_matched_at
               FROM ad_patterns
               WHERE is_active = 1 AND sponsor_id = ?""",
            (sponsor_id,)
        ).fetchone()
        return {
            'pattern_count': row['pattern_count'] if row else 0,
            'last_matched_at': row['last_matched_at'] if row else None,
        }

    # ========== Sponsor Normalizations Methods ==========

    def get_sponsor_normalizations(self, category: str = None,
                                    active_only: bool = True) -> list[dict]:
        """Get sponsor normalizations."""
        conn = self.get_connection()

        query = "SELECT * FROM sponsor_normalizations WHERE 1=1"
        params = []

        if active_only:
            query += " AND is_active = 1"
        if category:
            query += " AND category = ?"
            params.append(category)

        query += " ORDER BY category, pattern"

        cursor = conn.execute(query, params)
        return [dict(row) for row in cursor.fetchall()]

    def create_sponsor_normalization(self, pattern: str, replacement: str,
                                      category: str) -> int:
        """Create a sponsor normalization. Returns normalization ID."""
        conn = self.get_connection()
        cursor = conn.execute(
            """INSERT INTO sponsor_normalizations (pattern, replacement, category)
               VALUES (?, ?, ?)""",
            (pattern, replacement, category)
        )
        conn.commit()
        return cursor.lastrowid

    def update_sponsor_normalization(self, norm_id: int, **kwargs) -> bool:
        """Update a sponsor normalization."""
        conn = self.get_connection()

        fields = []
        values = []
        for key, value in kwargs.items():
            if key in ('pattern', 'replacement', 'category', 'is_active'):
                fields.append(f"{key} = ?")
                values.append(value)

        if not fields:
            return False

        values.append(norm_id)
        conn.execute(
            f"UPDATE sponsor_normalizations SET {', '.join(fields)} WHERE id = ?",  # noqa: S608
            values
        )
        conn.commit()
        return True

    def delete_sponsor_normalization(self, norm_id: int) -> bool:
        """Delete a sponsor normalization (or set inactive)."""
        conn = self.get_connection()
        cursor = conn.execute(
            "UPDATE sponsor_normalizations SET is_active = 0 WHERE id = ?", (norm_id,)
        )
        conn.commit()
        return cursor.rowcount > 0
