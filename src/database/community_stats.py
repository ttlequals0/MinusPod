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


def marker_pattern_ids(marker: dict) -> list[int]:
    """Distinct pattern ids behind a marker: its own and those of its recorded pattern-stage members."""
    ids = []
    if marker.get('detection_stage') in PATTERN_MEMBER_STAGES:
        ids.append(marker.get('pattern_id'))
    ids.extend(m.get('pattern_id') for m in recorded_member_spans(marker) if m.get('stage') in PATTERN_MEMBER_STAGES)
    return list(dict.fromkeys(i for i in ids if isinstance(i, int) and not isinstance(i, bool)))


def _is_cut(marker: dict) -> bool:
    return marker.get('was_cut') is True and not is_keep_like(marker.get('action_applied')) and not is_pending_review(marker)


def pattern_cut_rows(markers: list[dict], patterns: dict[int, dict]) -> list[tuple]:
    """(start, end, duration, source, pattern_id, community_id, sponsor, category) per cut marker a known pattern matched."""
    rows = []
    for marker in markers:
        if not isinstance(marker, dict) or not _is_cut(marker):
            continue
        found = [patterns[i] for i in marker_pattern_ids(marker) if i in patterns]
        start, end = finite_number(marker.get('start')), finite_number(marker.get('end'))
        if not found or start is None or end is None or end <= start:
            continue
        pick = next((p for p in found if p['source'] == PATTERN_SOURCE_COMMUNITY), found[0])
        sponsor = (marker.get('sponsor') or pick['sponsor'] or '').strip() or None
        rows.append((start, end, end - start, pick['source'], pick['id'], pick['community_id'], sponsor,
                     marker.get('category') or None))
    return rows


class CommunityStatsMixin:
    """Writes and reads behind GET /stats/adsieve."""

    def replace_pattern_cuts(self, conn, slug: str, episode_id: str, markers: list[dict]) -> None:
        """Make the episode's cut-log rows match its markers; the caller owns the transaction."""
        ids = sorted({i for m in markers if isinstance(m, dict) and _is_cut(m) for i in marker_pattern_ids(m)})
        patterns = {}
        for chunk in chunked(ids, 900):
            for r in conn.execute(
                    "SELECT p.id, p.source, p.community_id, s.name AS sponsor FROM ad_patterns p "  # noqa: S608
                    f"LEFT JOIN known_sponsors s ON s.id = p.sponsor_id WHERE p.id IN ({','.join('?' * len(chunk))})",
                    chunk):
                patterns[r['id']] = dict(r)
        rows = pattern_cut_rows(markers, patterns)
        conn.execute("DELETE FROM pattern_cut_log WHERE podcast_slug = ? AND episode_id = ?", (slug, episode_id))
        conn.executemany(
            "INSERT INTO pattern_cut_log (podcast_slug, episode_id, start_s, end_s, duration_s, source, pattern_id, "
            "community_id, sponsor, category) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(slug, episode_id, *row) for row in rows])

    def record_community_activity(self, kind: str, detail: str | None = None) -> None:
        """Append one vote or contribution outcome; kind is vote_up, vote_down or submit_<outcome>."""
        try:
            with self.transaction() as conn:
                conn.execute("INSERT INTO community_activity (kind, detail, recorded_at) VALUES (?, ?, ?)",
                             (kind, detail, utc_now_iso()))
        except Exception as exc:  # noqa: BLE001 - bookkeeping must never fail a send
            logger.warning('could not record AdSieve activity: %s', type(exc).__name__)

    def get_community_stats(self) -> dict:
        """Every AdSieve statistic from local rows, with the dates the going-forward counters start."""
        conn = self.get_connection()
        cuts = conn.execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(duration_s), 0) AS secs, "
            "COALESCE(SUM(source = ?), 0) AS community_n, "
            "COALESCE(SUM(CASE WHEN source = ? THEN duration_s END), 0) AS community_secs FROM pattern_cut_log",
            (PATTERN_SOURCE_COMMUNITY, PATTERN_SOURCE_COMMUNITY)).fetchone()
        sponsors = [{'sponsor': r['name'], 'ads': r['n']} for r in conn.execute(
            "SELECT MIN(sponsor) AS name, COUNT(*) AS n FROM pattern_cut_log WHERE source = ? AND sponsor IS NOT NULL "
            "GROUP BY LOWER(sponsor) ORDER BY n DESC, LOWER(sponsor) LIMIT ?", (PATTERN_SOURCE_COMMUNITY, TOP_SPONSORS))]
        categories = [{'category': r['category'], 'patterns': r['n']} for r in conn.execute(
            "SELECT category, COUNT(*) AS n FROM ad_patterns WHERE source = ? GROUP BY category "
            "ORDER BY n DESC, category", (PATTERN_SOURCE_COMMUNITY,))]
        held = conn.execute(
            "SELECT COUNT(*) AS total, COALESCE(SUM(confirmation_count > 0), 0) AS matched, "
            "COALESCE(SUM(protected_from_sync = 1), 0) AS protected, "
            "COALESCE(SUM(community_removal_reason IS NOT NULL AND (protected_from_sync = 1)), 0) AS protected_removed "
            "FROM ad_patterns WHERE source = ?", (PATTERN_SOURCE_COMMUNITY,)).fetchone()
        edited = [dict(r) for r in conn.execute(
            "SELECT text_template, intro_variants, outro_variants, community_synced_hash, community_removal_reason, "
            "protected_from_sync, source, community_id FROM ad_patterns "
            "WHERE source = ? AND community_synced_hash IS NOT NULL", (PATTERN_SOURCE_COMMUNITY,))]
        edited = [r for r in edited if edit_state(r) == 'edited']
        activity = {r['kind']: r['n'] for r in conn.execute("SELECT kind, COUNT(*) AS n FROM community_activity GROUP BY kind")}
        reasons = [{'reason': r['detail'] or 'other', 'votes': r['n']} for r in conn.execute(
            "SELECT detail, COUNT(*) AS n FROM community_activity WHERE kind = 'vote_down' GROUP BY detail "
            "ORDER BY n DESC, detail")]
        since = conn.execute("SELECT applied_at FROM schema_migrations WHERE name = ?", (COMMUNITY_ACTIVITY_GATE,)).fetchone()
        return {
            'adsCut': cuts['community_n'], 'secondsSaved': round(cuts['community_secs'], 1),
            'patternMatchedAds': cuts['n'],
            'topSponsors': sponsors,
            'patternsHeld': held['total'], 'patternsByCategory': categories,
            'patternsMatched': held['matched'], 'patternsNeverMatched': held['total'] - held['matched'],
            'upvotesSent': activity.get('vote_up', 0), 'downvotesSent': activity.get('vote_down', 0),
            'downvoteReasons': reasons,
            'contributed': {k: activity.get(f'submit_{k}', 0) for k in OUTCOME_KINDS},
            'protectedPatterns': held['protected'], 'editedPatterns': len(edited),
            'removedAfterKeeping': held['protected_removed'] + sum(
                1 for r in edited if r['community_removal_reason'] and not r['protected_from_sync']),
            'since': since['applied_at'] if since else None,
        }
