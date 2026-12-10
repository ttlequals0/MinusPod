"""Cue detection telemetry mixin (#350).

One row per template cue the matcher surfaced for an episode: match score, how
detection used it (snap / pair / none / below_threshold) and the user's review
verdict. Advisory only, nothing here changes the cut list. A per-feed advisory
and a global aggregate read the same table.

Totals and confirm rate count only above-threshold rows; ``below_threshold``
rows (with ``edge_distance_s`` and ``unused_reason``) feed a separate near-miss
histogram and unused-reason breakdown.
"""
import logging

logger = logging.getLogger(__name__)

_VALID_VERDICTS = ('pending', 'confirmed', 'rejected')
# App-layer guard; the DB CHECK was dropped for 'below_threshold'.
_VALID_OUTCOMES = ('snap', 'pair', 'cut', 'none', 'below_threshold')

# Shared aggregate projection for the per-feed and global telemetry views.
# Static SQL (no user input), safe to interpolate into both queries. Callers' WHERE
# clauses restrict totals to above-threshold rows; below_threshold is reported apart.
_ADVISORY_AGGREGATE_SQL = """
    COUNT(*) AS total,
    SUM(outcome = 'snap') AS snapped,
    SUM(outcome = 'pair') AS paired,
    SUM(outcome = 'cut') AS cut,
    SUM(outcome = 'none') AS unused,
    SUM(verdict = 'confirmed') AS confirmed,
    SUM(verdict = 'rejected') AS rejected,
    SUM(verdict = 'pending') AS pending,
    AVG(match_score) AS avg_score,
    MIN(match_score) AS min_score,
    MAX(match_score) AS max_score
"""
# Above-threshold rows only: below_threshold near-misses are advisory telemetry,
# never a detection the totals/confirm-rate should count.
_ABOVE_THRESHOLD = "outcome != 'below_threshold'"
# Labeled subset both verdict-feedback queries read: reviewed, scored,
# above-threshold rows.
_LABELED = f"verdict != 'pending' AND match_score IS NOT NULL AND {_ABOVE_THRESHOLD}"


class CueDetectionMixin:
    """CRUD + aggregates for the cue_detections telemetry table."""

    def record_cue_detections(self, podcast_id: int, episode_id: str,
                              records: list[dict]) -> int:
        """Replace this feed+episode's cue detections with ``records``.

        Delete-then-insert tracks the latest run (reprocess changes scores); the
        transaction keeps the prior rows if the loop fails. Scoped by
        (podcast_id, episode_id) because an RSS GUID is only unique within a feed.
        Returns rows inserted.
        """
        with self.transaction() as conn:
            conn.execute(
                "DELETE FROM cue_detections WHERE podcast_id = ? AND episode_id = ?",
                (podcast_id, episode_id))
            for r in records:
                outcome = r.get('outcome', 'none')
                if outcome not in _VALID_OUTCOMES:
                    raise ValueError(f"invalid outcome: {outcome}")
                conn.execute(
                    """INSERT INTO cue_detections (
                           podcast_id, episode_id, template_id, label, cue_type,
                           role, source, start_s, end_s, match_score, confidence,
                           outcome, edge_distance_s, unused_reason
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        podcast_id, episode_id, r.get('template_id'), r.get('label'),
                        r.get('cue_type'), r.get('role'),
                        r.get('source', 'template'), r['start_s'], r['end_s'],
                        r.get('match_score'), r.get('confidence'),
                        outcome, r.get('edge_distance_s'), r.get('unused_reason'),
                    ),
                )
        return len(records)

    def mark_cue_detections_snapped(self, podcast_id: int, episode_id: str,
                                    cues) -> int:
        """Flip unused cue rows to 'snap' for (template_id, start_s) pairs a later stage acted on."""
        updated = 0
        with self.transaction() as conn:
            for template_id, start_s in cues:
                updated += conn.execute(
                    """UPDATE cue_detections SET outcome = 'snap', unused_reason = NULL
                       WHERE podcast_id = ? AND episode_id = ? AND template_id IS ?
                         AND start_s = ? AND outcome = 'none'""",
                    (podcast_id, episode_id, template_id, round(float(start_s), 3)),
                ).rowcount
        return updated

    def list_cue_detections_for_episode(self, podcast_id: int,
                                        episode_id: str) -> list[dict]:
        """All recorded cue detections for a feed+episode, earliest first."""
        conn = self.get_connection()
        rows = conn.execute(
            """SELECT id, template_id, label, cue_type, role, source,
                      start_s, end_s, match_score, confidence, outcome, verdict,
                      edge_distance_s, unused_reason
               FROM cue_detections WHERE podcast_id = ? AND episode_id = ?
               ORDER BY start_s ASC""",
            (podcast_id, episode_id),
        ).fetchall()
        return [dict(r) for r in rows]

    def set_cue_detection_verdict(self, detection_id: int, verdict: str) -> bool:
        """Set a detection's review verdict. Returns True if a row changed."""
        if verdict not in _VALID_VERDICTS:
            raise ValueError(f"invalid verdict: {verdict}")
        conn = self.get_connection()
        cursor = conn.execute(
            "UPDATE cue_detections SET verdict = ? WHERE id = ?",
            (verdict, detection_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def cue_feed_advisory(self, podcast_id: int) -> dict:
        """Per-feed cue health: outcome/verdict counts, score range, confirm rate.

        Counts above-threshold rows only; below_threshold near-misses are excluded.
        """
        conn = self.get_connection()
        row = conn.execute(
            f"SELECT {_ADVISORY_AGGREGATE_SQL} FROM cue_detections "  # noqa: S608
            f"WHERE podcast_id = ? AND {_ABOVE_THRESHOLD}",
            (podcast_id,),
        ).fetchone()
        return _advisory_dict(row)

    def cue_aggregate_stats(self) -> dict:
        """Global cue telemetry: the feed-advisory shape plus histograms.

        Adds a match-score histogram (above-threshold), a near-miss histogram and
        total (below_threshold) and an unused-reason breakdown (outcome='none').
        """
        conn = self.get_connection()
        totals = conn.execute(
            f"SELECT {_ADVISORY_AGGREGATE_SQL} FROM cue_detections "  # noqa: S608
            f"WHERE {_ABOVE_THRESHOLD}"
        ).fetchone()
        buckets = conn.execute(
            f"""SELECT CAST(match_score * 10 AS INT) AS bucket, COUNT(*) AS n
               FROM cue_detections WHERE match_score IS NOT NULL AND {_ABOVE_THRESHOLD}
               GROUP BY bucket ORDER BY bucket"""  # noqa: S608
        ).fetchall()
        near_miss_buckets = conn.execute(
            """SELECT CAST(match_score * 10 AS INT) AS bucket, COUNT(*) AS n
               FROM cue_detections
               WHERE match_score IS NOT NULL AND outcome = 'below_threshold'
               GROUP BY bucket ORDER BY bucket"""
        ).fetchall()
        near_miss_total = conn.execute(
            "SELECT COUNT(*) FROM cue_detections WHERE outcome = 'below_threshold'"
        ).fetchone()[0]
        reason_rows = conn.execute(
            """SELECT unused_reason, COUNT(*) AS n FROM cue_detections
               WHERE outcome = 'none' AND unused_reason IS NOT NULL
               GROUP BY unused_reason"""
        ).fetchall()
        out = _advisory_dict(totals)
        out['scoreHistogram'] = _histogram(buckets)
        out['nearMissHistogram'] = _histogram(near_miss_buckets)
        out['nearMissTotal'] = near_miss_total
        out['unusedReasons'] = {r['unused_reason']: r['n'] for r in reason_rows}
        return out

    def cue_template_episode_peaks(self, podcast_id: int, template_ids,
                                   limit: int) -> dict[int, list]:
        """Newest-first (best near-miss score, match count) per episode, for each
        named template. An episode where a template produced no row comes back as
        (None, 0), so a silent episode still breaks a near-miss streak."""
        ids = sorted({int(t) for t in template_ids or []})
        if not ids or limit <= 0:
            return {}
        conn = self.get_connection()
        values = ','.join(['(?)'] * len(ids))
        rows = conn.execute(
            f"""WITH recent AS (
                    SELECT episode_id, MAX(created_at) AS seen_at, MAX(id) AS seq
                    FROM cue_detections
                    WHERE podcast_id = ?
                    GROUP BY episode_id
                    ORDER BY seen_at DESC, seq DESC
                    LIMIT ?
                ), wanted(template_id) AS (VALUES {values})
                SELECT w.template_id AS template_id,
                       MAX(CASE WHEN d.outcome = 'below_threshold'
                                THEN d.match_score END) AS best_near_miss,
                       SUM(COALESCE({_ABOVE_THRESHOLD}, 0)) AS matches
                FROM recent r
                CROSS JOIN wanted w
                LEFT JOIN cue_detections d
                       ON d.episode_id = r.episode_id
                      AND d.podcast_id = ?
                      AND d.template_id = w.template_id
                GROUP BY w.template_id, r.episode_id
                ORDER BY r.seen_at DESC, r.seq DESC""",  # noqa: S608
            (podcast_id, limit, *ids, podcast_id),
        ).fetchall()
        peaks: dict[int, list] = {tid: [] for tid in ids}
        for row in rows:
            peaks[row['template_id']].append(
                (row['best_near_miss'], row['matches'] or 0))
        return peaks

    def cue_labeled_scores(self, podcast_id: int) -> list[tuple[float, str]]:
        """Reviewed (score, verdict) pairs for the labeled threshold suggestion."""
        conn = self.get_connection()
        rows = conn.execute(
            f"""SELECT match_score, verdict FROM cue_detections
               WHERE podcast_id = ? AND {_LABELED}""",  # noqa: S608
            (podcast_id,)).fetchall()
        return [(r['match_score'], r['verdict']) for r in rows]

    def cue_template_paired_episode_counts(self, podcast_id: int) -> dict[int, int]:
        """Distinct episodes per template with a paired outcome; cue-only safety input."""
        conn = self.get_connection()
        rows = conn.execute(
            """SELECT template_id, COUNT(DISTINCT episode_id) AS n
               FROM cue_detections
               WHERE podcast_id = ? AND template_id IS NOT NULL AND outcome = 'pair'
               GROUP BY template_id""",
            (podcast_id,),
        ).fetchall()
        return {r['template_id']: r['n'] for r in rows}

    def cue_template_recent_activity(self, podcast_id: int,
                                     recent_episodes: int = 5) -> list[dict]:
        """Per-template last match / quiet flag for drift surfacing (issue #599).

        Quiet: matched before, but no above-threshold rows in the feed's
        ``recent_episodes`` most recent episodes.
        """
        conn = self.get_connection()
        recent = [r['episode_id'] for r in conn.execute(
            """SELECT episode_id, MAX(created_at) AS seen FROM cue_detections
               WHERE podcast_id = ? GROUP BY episode_id
               ORDER BY seen DESC LIMIT ?""", (podcast_id, recent_episodes))]
        # Recency folded into the grouped query (was one SELECT-1 per matched
        # template); recent_hit_expr is only meaningful when recent is non-empty.
        placeholders = ','.join('?' * len(recent))
        recent_hit_expr = (
            f"MAX(CASE WHEN {_ABOVE_THRESHOLD} AND episode_id IN ({placeholders}) "
            f"THEN 1 ELSE 0 END)" if recent else "0"
        )
        params = (*recent, podcast_id) if recent else (podcast_id,)
        rows = conn.execute(
            f"""SELECT template_id,
                      MAX(CASE WHEN {_ABOVE_THRESHOLD} THEN created_at END) AS last_match,
                      COUNT(DISTINCT CASE WHEN {_ABOVE_THRESHOLD} THEN episode_id END) AS matched,
                      {recent_hit_expr} AS recent_hit
               FROM cue_detections
               WHERE podcast_id = ? AND template_id IS NOT NULL
               GROUP BY template_id""", params).fetchall()  # noqa: S608
        out = []
        for r in rows:
            # No episodes recorded yet -> quiet stays False regardless of matched.
            quiet = bool(r['matched']) and bool(recent) and not bool(r['recent_hit'])
            out.append({'templateId': r['template_id'], 'lastMatchAt': r['last_match'],
                        'matchedEpisodes': r['matched'], 'quiet': quiet})
        return out

    def cue_template_verdict_scores(self, podcast_id: int) -> list[dict]:
        """Reviewed scores grouped per template, for verdict hints."""
        conn = self.get_connection()
        rows = conn.execute(
            f"""SELECT template_id, label, match_score, verdict
               FROM cue_detections
               WHERE podcast_id = ? AND template_id IS NOT NULL AND {_LABELED}
               ORDER BY template_id""",  # noqa: S608
            (podcast_id,)).fetchall()
        grouped: dict[int, dict] = {}
        for r in rows:
            # Guard against future verdict states (the outcome CHECK was
            # already widened once); unknown verdicts must not KeyError.
            if r['verdict'] not in ('confirmed', 'rejected'):
                continue
            g = grouped.setdefault(r['template_id'], {
                'templateId': r['template_id'], 'label': r['label'],
                'rejected': [], 'confirmed': []})
            g[r['verdict']].append(r['match_score'])
        return list(grouped.values())


def _histogram(buckets) -> list[dict]:
    """Shape CAST(score*10) buckets into [{scoreFrom, count}] rows."""
    return [
        {'scoreFrom': round(b['bucket'] / 10, 1), 'count': b['n']}
        for b in buckets
    ]


def _advisory_dict(row) -> dict:
    """Shape a COUNT/SUM aggregate row into the advisory JSON payload.

    A non-GROUP-BY aggregate always returns one row, but SUM/AVG/MIN/MAX are NULL
    on an empty table, hence the ``or 0`` and ``is not None`` guards.
    """
    confirmed = row['confirmed'] or 0
    rejected = row['rejected'] or 0
    reviewed = confirmed + rejected
    return {
        'total': row['total'] or 0,
        'snapped': row['snapped'] or 0,
        'paired': row['paired'] or 0,
        'unused': row['unused'] or 0,
        'confirmed': confirmed,
        'rejected': rejected,
        'pending': row['pending'] or 0,
        'avgScore': round(row['avg_score'], 3) if row['avg_score'] is not None else None,
        'minScore': round(row['min_score'], 3) if row['min_score'] is not None else None,
        'maxScore': round(row['max_score'], 3) if row['max_score'] is not None else None,
        'confirmRate': round(confirmed / reviewed, 3) if reviewed else None,
    }
