"""Local AdSieve statistics: cut ads by pattern source at cut time and the vote and contribution ledger."""
import logging

from config import is_keep_like, is_pending_review
from utils.community_tags import PATTERN_SOURCE_COMMUNITY
from utils.markers import PATTERN_MEMBER_STAGES, finite_number, recorded_member_spans
from utils.pattern_edit import edit_state
from utils.sql import chunked
from utils.time import utc_now_iso

logger = logging.getLogger(__name__)

COMMUNITY_ACTIVITY_GATE = 'community_activity_ledger_v1'
TOP_SPONSORS = 5
OUTCOME_KINDS = ('created', 'variant', 'duplicate', 'rejected')
CUT_MATCH_TOLERANCE_S = 1.0


def marker_pattern_ids(marker: dict) -> list[int]:
    """Distinct pattern ids behind a marker: its own and those of its recorded pattern-stage members."""
    ids = []
    if marker.get('detection_stage') in PATTERN_MEMBER_STAGES:
        ids.append(marker.get('pattern_id'))
    ids.extend(m.get('pattern_id') for m in recorded_member_spans(marker) if m.get('stage') in PATTERN_MEMBER_STAGES)
    return list(dict.fromkeys(i for i in ids if isinstance(i, int) and not isinstance(i, bool)))


def _is_cut(marker: dict) -> bool:
    return marker.get('was_cut') is True and not is_keep_like(marker.get('action_applied')) and not is_pending_review(marker)


def _cut_spans(markers: list[dict]) -> list[tuple[float, float, dict, list[int]]]:
    """(start, end, marker, pattern ids) per cut marker with a usable span and at least one pattern behind it."""
    spans = []
    for marker in markers:
        if not isinstance(marker, dict) or not _is_cut(marker):
            continue
        start, end = finite_number(marker.get('start')), finite_number(marker.get('end'))
        ids = marker_pattern_ids(marker)
        if ids and start is not None and end is not None and end > start:
            spans.append((start, end, marker, ids))
    return spans


def _new_row(start: float, end: float, marker: dict, ids: list[int], patterns: dict[int, dict]) -> tuple | None:
    """(start, end, duration, source, pattern_id, community_id, sponsor, category) for a cut a known pattern matched."""
    found = [patterns[i] for i in ids if i in patterns]
    if not found:
        return None
    pick = next((p for p in found if p['source'] == PATTERN_SOURCE_COMMUNITY), found[0])
    sponsor = (marker.get('sponsor') or pick['sponsor'] or '').strip() or None
    return (start, end, end - start, pick['source'], pick['id'], pick['community_id'], sponsor,
            marker.get('category') or None)


def _claim_existing(existing: list[dict], start: float, end: float, ids: list[int]) -> dict | None:
    """The unclaimed stored row for the same pattern whose span lies within the tolerance of this cut."""
    for row in existing:
        if (row['pattern_id'] in ids and abs(row['start_s'] - start) <= CUT_MATCH_TOLERANCE_S
                and abs(row['end_s'] - end) <= CUT_MATCH_TOLERANCE_S):
            existing.remove(row)
            return row
    return None


def insert_activity(conn, kind: str, detail: str | None = None) -> None:
    conn.execute("INSERT INTO community_activity (kind, detail, recorded_at) VALUES (?, ?, ?)", (kind, detail, utc_now_iso()))


class CommunityStatsMixin:
    """Writes and reads behind GET /stats/adsieve."""

    def replace_pattern_cuts(self, conn, slug: str, episode_id: str, markers: list[dict]) -> None:
        """Reconcile the episode's cut-log rows with its markers; a failure is rolled back to a savepoint and logged.

        A stored row matches a cut on pattern id plus start and end within CUT_MATCH_TOLERANCE_S and is kept as written.
        """
        conn.execute('SAVEPOINT pattern_cuts')
        try:
            self._reconcile_pattern_cuts(conn, slug, episode_id, markers)
        except Exception as exc:  # noqa: BLE001 - statistics must never fail a marker save
            conn.execute('ROLLBACK TO pattern_cuts')
            logger.warning('[%s] could not update the pattern cut log: %s', episode_id, type(exc).__name__)
        finally:
            conn.execute('RELEASE pattern_cuts')

    def _reconcile_pattern_cuts(self, conn, slug: str, episode_id: str, markers: list[dict]) -> None:
        existing = [dict(r) for r in conn.execute(
            "SELECT id, start_s, end_s, pattern_id FROM pattern_cut_log WHERE podcast_slug = ? AND episode_id = ?",
            (slug, episode_id))]
        unmatched = []
        for start, end, marker, ids in _cut_spans(markers):
            if _claim_existing(existing, start, end, ids) is None:
                unmatched.append((start, end, marker, ids))
        if not unmatched and not existing:
            return
        patterns = {}
        for chunk in chunked(sorted({i for *_, ids in unmatched for i in ids}), 900):
            for r in conn.execute(
                    "SELECT p.id, p.source, p.community_id, s.name AS sponsor FROM ad_patterns p "  # noqa: S608
                    f"LEFT JOIN known_sponsors s ON s.id = p.sponsor_id WHERE p.id IN ({','.join('?' * len(chunk))})",
                    chunk):
                patterns[r['id']] = dict(r)
        rows = [row for row in (_new_row(*span, patterns) for span in unmatched) if row]
        if not rows and not existing:
            return
        conn.executemany("DELETE FROM pattern_cut_log WHERE id = ?", [(r['id'],) for r in existing])
        conn.executemany(
            "INSERT INTO pattern_cut_log (podcast_slug, episode_id, start_s, end_s, duration_s, source, pattern_id, "
            "community_id, sponsor, category) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(slug, episode_id, *row) for row in rows])

    def detach_pattern_cuts(self, conn, slug: str, episode_ids: list[str] | None = None) -> None:
        """Drop the feed and episode link from cut-log rows of deleted data; the rows stay so lifetime totals hold."""
        sql = "UPDATE pattern_cut_log SET podcast_slug = NULL, episode_id = NULL WHERE podcast_slug = ?"
        if episode_ids is None:
            conn.execute(sql, (slug,))
            return
        for chunk in chunked(episode_ids, 900):
            conn.execute(f"{sql} AND episode_id IN ({','.join('?' * len(chunk))})", (slug, *chunk))  # noqa: S608

    def record_community_activity(self, kind: str, detail: str | None = None) -> None:
        """Append one vote or contribution outcome; kind is vote_up, vote_down or submit_<outcome>."""
        try:
            with self.transaction() as conn:
                insert_activity(conn, kind, detail)
        except Exception as exc:  # noqa: BLE001 - bookkeeping must never fail a send
            logger.warning('could not record AdSieve activity: %s', type(exc).__name__)

    def get_community_stats(self, receiving: bool = True, contributing: bool = True) -> dict:
        """AdSieve statistics from local rows; the pattern and ledger queries run only when their section is shown."""
        conn = self.get_connection()
        cuts = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(duration_s), 0) AS secs, "
            "COALESCE(SUM(source = ?), 0) AS community_n, "
            "COALESCE(SUM(CASE WHEN source = ? THEN duration_s END), 0) AS community_secs FROM pattern_cut_log",
            (PATTERN_SOURCE_COMMUNITY, PATTERN_SOURCE_COMMUNITY)).fetchone()
        stats = {
            'adsCut': cuts['community_n'], 'secondsSaved': round(cuts['community_secs'], 1),
            'patternMatchedAds': cuts['n'],
            'topSponsors': [{'sponsor': r['name'], 'ads': r['n']} for r in conn.execute(
                "SELECT MIN(sponsor) AS name, COUNT(*) AS n FROM pattern_cut_log WHERE source = ? "
                "AND sponsor IS NOT NULL GROUP BY LOWER(sponsor) ORDER BY n DESC, LOWER(sponsor) LIMIT ?",
                (PATTERN_SOURCE_COMMUNITY, TOP_SPONSORS))],
            'patternsHeld': 0, 'patternsByCategory': [], 'patternsMatched': 0, 'patternsNeverMatched': 0,
            'protectedPatterns': 0, 'editedPatterns': 0, 'removedAfterKeeping': 0,
            'upvotesSent': 0, 'downvotesSent': 0, 'downvoteReasons': [],
            'contributed': dict.fromkeys(OUTCOME_KINDS, 0),
        }
        row = conn.execute("SELECT applied_at FROM schema_migrations WHERE name = ?", (COMMUNITY_ACTIVITY_GATE,)).fetchone()
        since = row['applied_at'] if row else None
        if receiving:
            stats.update(self._pattern_stats(conn, since))
        if contributing:
            stats.update(self._activity_stats(conn))
        stats['since'] = since
        return stats

    @staticmethod
    def _pattern_stats(conn, since: str | None) -> dict:
        # Matched counts from `since`, the window the cut log covers (UTC ISO strings); never matched has no match at any time.
        groups = conn.execute(
            "SELECT category, COUNT(*) AS n, COALESCE(SUM(last_matched_at >= ?), 0) AS matched, COALESCE(SUM(last_matched_at IS NULL), 0) AS never, "
            "COALESCE(SUM(protected_from_sync = 1), 0) AS protected, "
            "COALESCE(SUM(protected_from_sync = 1 AND community_removal_reason IS NOT NULL), 0) AS protected_removed "
            "FROM ad_patterns WHERE source = ? GROUP BY category", (since or '', PATTERN_SOURCE_COMMUNITY)).fetchall()
        total = sum(g['n'] for g in groups)
        matched = sum(g['matched'] for g in groups)
        # Only rows that can differ from their synced snapshot are loaded; edit_state decides the rest.
        candidates = [dict(r) for r in conn.execute(
            "SELECT text_template, intro_variants, outro_variants, community_synced_hash, community_removal_reason, "
            "protected_from_sync, source, community_id FROM ad_patterns WHERE source = ? "
            "AND community_synced_hash IS NOT NULL AND (community_synced_text IS NULL "
            "OR text_template != community_synced_text OR COALESCE(intro_variants, '[]') NOT IN ('', '[]') "
            "OR COALESCE(outro_variants, '[]') NOT IN ('', '[]'))", (PATTERN_SOURCE_COMMUNITY,))]
        edited = [r for r in candidates if edit_state(r) == 'edited']
        return {
            'patternsHeld': total,
            'patternsByCategory': sorted(
                ({'category': g['category'], 'patterns': g['n']} for g in groups),
                key=lambda c: (-c['patterns'], c['category'] or '')),
            'patternsMatched': matched, 'patternsNeverMatched': sum(g['never'] for g in groups),
            'protectedPatterns': sum(g['protected'] for g in groups), 'editedPatterns': len(edited),
            'removedAfterKeeping': sum(g['protected_removed'] for g in groups) + sum(
                1 for r in edited if r['community_removal_reason'] and not r['protected_from_sync']),
        }

    @staticmethod
    def _activity_stats(conn) -> dict:
        activity = {r['kind']: r['n'] for r in conn.execute("SELECT kind, COUNT(*) AS n FROM community_activity GROUP BY kind")}
        return {
            'upvotesSent': activity.get('vote_up', 0), 'downvotesSent': activity.get('vote_down', 0),
            'downvoteReasons': [{'reason': r['detail'] or 'other', 'votes': r['n']} for r in conn.execute(
                "SELECT detail, COUNT(*) AS n FROM community_activity WHERE kind = 'vote_down' GROUP BY detail "
                "ORDER BY n DESC, detail")],
            'contributed': {k: activity.get(f'submit_{k}', 0) for k in OUTCOME_KINDS},
        }
