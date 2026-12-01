"""Sponsor-name proposals of Pattern Cleanup: selection rows, suggestions and review stamps."""
import json

from database.pattern_cleanup import LEARNED_PATTERN_WHERE, _decode_suggestion
from utils.time import utc_now_iso


class SponsorCleanupMixin:
    def get_sponsor_cleanup_rows(self, sponsor_id: int | None = None, conn=None) -> list[dict]:
        """Active local sponsors that have learned patterns, with those patterns' ids, oldest review first.

        With `sponsor_id`, that sponsor alone, whatever its state, with its learned active pattern ids.
        """
        target = conn or self.get_connection()
        where, params = ("ks.id = ?", (sponsor_id,)) if sponsor_id is not None else (
            "ks.is_active = 1 AND ks.origin IS NULL", ())
        having = '' if sponsor_id is not None else 'HAVING COUNT(ap.id) > 0'
        rows = target.execute(
            f"""SELECT ks.*, COALESCE(json_group_array(ap.id) FILTER (WHERE ap.id IS NOT NULL), '[]') AS pattern_ids
                FROM known_sponsors ks
                LEFT JOIN ad_patterns ap ON ap.sponsor_id = ks.id AND {LEARNED_PATTERN_WHERE}
                WHERE {where}
                GROUP BY ks.id {having}
                ORDER BY ks.cleanup_name_reviewed_at IS NOT NULL, ks.cleanup_name_reviewed_at, ks.id""",  # noqa: S608
            params).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item['pattern_ids'] = sorted(json.loads(item['pattern_ids']))
            out.append(item)
        return out

    def get_sponsor_pattern_samples(self, sponsor_id: int, limit: int) -> list[str]:
        """Text of the sponsor's learned active patterns, oldest first."""
        rows = self.get_connection().execute(
            f"SELECT ap.text_template FROM ad_patterns ap WHERE ap.sponsor_id = ? AND {LEARNED_PATTERN_WHERE} "  # noqa: S608
            "ORDER BY ap.id LIMIT ?", (sponsor_id, int(limit))).fetchall()
        return [r['text_template'] for r in rows if r['text_template']]

    def stamp_sponsor_cleanup_reviewed(self, sponsor_id: int, review_hash: str, conn=None) -> None:
        target = conn or self.get_connection()
        target.execute(
            "UPDATE known_sponsors SET cleanup_name_reviewed_at = ?, cleanup_name_reviewed_hash = ? WHERE id = ?",
            (utc_now_iso(), review_hash, sponsor_id))
        if conn is None:
            target.commit()

    def upsert_sponsor_cleanup_suggestion(self, run_id: int | None, sponsor_id: int, kind: str,
                                          confidence: float | None, reasons: list, payload: dict,
                                          before: dict, conn=None) -> int:
        """Store a pending suggestion, replacing the sponsor's pending ones; `conn` joins a caller transaction."""
        if conn is None:
            with self.transaction(immediate=True) as own:
                return self.upsert_sponsor_cleanup_suggestion(
                    run_id, sponsor_id, kind, confidence, reasons, payload, before, conn=own)
        conn.execute(
            "UPDATE sponsor_cleanup_suggestions SET superseded_at = ? "
            "WHERE sponsor_id = ? AND status = 'pending' AND superseded_at IS NULL",
            (utc_now_iso(), sponsor_id))
        cursor = conn.execute(
            """INSERT INTO sponsor_cleanup_suggestions
               (run_id, sponsor_id, kind, confidence, reasons, payload, before, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (run_id, sponsor_id, kind, confidence, json.dumps(reasons or []),
             json.dumps(payload or {}), json.dumps(before or {}), utc_now_iso()))
        return cursor.lastrowid

    def supersede_pending_sponsor_suggestions(self, sponsor_ids, conn=None, keep_id: int | None = None) -> int:
        """Drop every pending sponsor suggestion whose subject is one of `sponsor_ids`, or whose merge target is."""
        ids = sorted({int(i) for i in sponsor_ids})
        if not ids:
            return 0
        target = conn or self.get_connection()
        marks = ','.join('?' * len(ids))
        cursor = target.execute(
            "UPDATE sponsor_cleanup_suggestions SET superseded_at = ? "  # noqa: S608
            "WHERE status = 'pending' AND superseded_at IS NULL AND id != ? AND "
            f"(sponsor_id IN ({marks}) OR (kind = 'sponsor_merge' AND json_extract(payload, '$.into_id') IN ({marks})))",
            (utc_now_iso(), keep_id or 0, *ids, *ids))
        if conn is None:
            target.commit()
        return cursor.rowcount

    def supersede_sponsor_cleanup_suggestion(self, suggestion_id: int, conn=None) -> None:
        """Hide one pending suggestion that can no longer be applied."""
        target = conn or self.get_connection()
        target.execute(
            "UPDATE sponsor_cleanup_suggestions SET superseded_at = ? "
            "WHERE id = ? AND status = 'pending' AND superseded_at IS NULL",
            (utc_now_iso(), suggestion_id))
        if conn is None:
            target.commit()

    def get_sponsor_cleanup_suggestion(self, suggestion_id: int, conn=None) -> dict | None:
        row = (conn or self.get_connection()).execute(
            "SELECT * FROM sponsor_cleanup_suggestions WHERE id = ? AND superseded_at IS NULL",
            (suggestion_id,)).fetchone()
        return _decode_suggestion(row) if row else None

    def get_sponsor_cleanup_suggestions(self, status: str | None = None, kind: str | None = None,
                                        limit: int = 50, offset: int = 0,
                                        before_id: int | None = None) -> list[dict]:
        """Newest first; `before_id` pages by id and takes precedence over `offset`."""
        query = """SELECT s.*, ks.name AS k_name, ks.is_active AS k_is_active, ks.origin AS k_origin,
                          COALESCE(pc.n, 0) AS k_patterns
                   FROM sponsor_cleanup_suggestions s
                   JOIN known_sponsors ks ON ks.id = s.sponsor_id
                   LEFT JOIN (SELECT sponsor_id, COUNT(*) AS n FROM ad_patterns GROUP BY sponsor_id) pc
                          ON pc.sponsor_id = s.sponsor_id
                   WHERE s.superseded_at IS NULL"""
        params: list = []
        if status:
            query += " AND s.status = ?"
            params.append(status)
        if kind:
            query += " AND s.kind = ?"
            params.append(kind)
        if before_id is not None:
            query += " AND s.id < ?"
            params.append(int(before_id))
        query += " ORDER BY s.id DESC LIMIT ?"
        params.append(int(limit))
        if before_id is None:
            query += " OFFSET ?"
            params.append(int(offset))
        out = []
        for row in self.get_connection().execute(query, params).fetchall():
            raw = dict(row)
            summary = {'id': raw['sponsor_id'], 'name': raw.pop('k_name'),
                       'is_active': raw.pop('k_is_active'), 'origin': raw.pop('k_origin'),
                       'pattern_count': raw.pop('k_patterns')}
            item = _decode_suggestion(raw)
            item['sponsor'] = summary
            out.append(item)
        return out

    def get_sponsor_cleanup_pending_counts(self) -> dict:
        rows = self.get_connection().execute(
            "SELECT kind, COUNT(*) AS n FROM sponsor_cleanup_suggestions "
            "WHERE status = 'pending' AND superseded_at IS NULL GROUP BY kind").fetchall()
        by_kind = {row['kind']: row['n'] for row in rows}
        return {'total': sum(by_kind.values()), 'byKind': by_kind}

    def set_sponsor_cleanup_suggestion_status(self, suggestion_id: int, status: str,
                                              applied: dict | None = None, conn=None) -> None:
        """Set status and reviewed_at; `applied` is written only when given."""
        target = conn or self.get_connection()
        if applied is None:
            target.execute(
                "UPDATE sponsor_cleanup_suggestions SET status = ?, reviewed_at = ? WHERE id = ?",
                (status, utc_now_iso(), suggestion_id))
        else:
            target.execute(
                "UPDATE sponsor_cleanup_suggestions SET status = ?, reviewed_at = ?, applied = ? WHERE id = ?",
                (status, utc_now_iso(), json.dumps(applied), suggestion_id))
        if conn is None:
            target.commit()

    def get_approved_sponsor_cleanup_suggestions(self, sponsor_id: int, conn=None) -> list[dict]:
        rows = (conn or self.get_connection()).execute(
            "SELECT * FROM sponsor_cleanup_suggestions WHERE status = 'approved' AND "
            "(sponsor_id = ? OR (kind = 'sponsor_merge' AND json_extract(payload, '$.into_id') = ?))",
            (sponsor_id, sponsor_id)).fetchall()
        return [_decode_suggestion(row) for row in rows]
