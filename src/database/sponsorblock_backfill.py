"""Best-effort retag of learned patterns whose stored provenance proves a SponsorBlock origin."""
import json
import logging

logger = logging.getLogger('podcast.database')

SPAN_TOLERANCE_S = 1.5
OTHER_STAGE_OVERLAP_S = 0.5

_CANDIDATES_SQL = """
    SELECT ap.id, ap.created_from_episode_id, f.source_podcast_slug, f.source_episode_id,
           f.source_start, f.source_end, d.ad_markers_json
    FROM ad_patterns ap
    JOIN podcasts pc ON pc.slug = ap.podcast_id
    LEFT JOIN audio_fingerprints f ON f.pattern_id = ap.id
    LEFT JOIN episodes e ON e.podcast_id = pc.id AND e.episode_id = ap.created_from_episode_id
    LEFT JOIN episode_details d ON d.episode_id = e.id
    WHERE ap.source = 'local' AND ap.created_by = 'auto' AND ap.community_id IS NULL
      AND ap.community_submit_result IS NULL AND ap.community_submitted_at IS NULL
      AND pc.youtube_source_kind IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM community_outbox o WHERE o.pattern_id = ap.id)
    ORDER BY ap.id"""


def _is_sponsorblock(marker: dict) -> bool:
    return marker.get('source') == 'sponsorblock' or marker.get('detection_stage') == 'sponsorblock'


def _span_is_sponsorblock(markers: list, start: float, end: float) -> bool:
    """True when a SponsorBlock marker holds the span and no other detector's marker overlaps it."""
    held = False
    for marker in markers:
        if not isinstance(marker, dict):
            continue
        try:
            lo, hi = float(marker['start']), float(marker['end'])
        except (KeyError, TypeError, ValueError):
            continue
        if _is_sponsorblock(marker):
            held = held or (lo - SPAN_TOLERANCE_S <= start and end <= hi + SPAN_TOLERANCE_S)
        elif min(hi, end) - max(lo, start) > OTHER_STAGE_OVERLAP_S:
            return False
    return held


def sponsorblock_backfill_candidates(conn) -> tuple[list[int], int]:
    """(ids whose provenance is certain, count of other learned YouTube-feed patterns left as they are)."""
    certain, ambiguous = [], 0
    for row in conn.execute(_CANDIDATES_SQL).fetchall():
        try:
            markers = json.loads(row['ad_markers_json']) if row['ad_markers_json'] else []
        except (TypeError, ValueError):
            markers = []
        sure = (isinstance(markers, list) and row['source_start'] is not None and row['source_end'] is not None
                and row['source_episode_id'] == row['created_from_episode_id']
                and _span_is_sponsorblock(markers, row['source_start'], row['source_end']))
        if sure:
            certain.append(row['id'])
        else:
            ambiguous += 1
    return certain, ambiguous
