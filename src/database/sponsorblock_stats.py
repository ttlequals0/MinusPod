"""Local SponsorBlock statistics from stored episode rows; nothing here calls SponsorBlock."""
from collections import Counter

from config import is_cut_marker, normalize_segment_category
from utils.json_fields import load_json_dict, load_json_list
from utils.markers import finite_number, parse_ad_markers

FAILED_SUBMISSIONS = ('rejected', 'rate_limited', 'error')


def _cut_seconds(markers: list[dict]) -> list[tuple[str, float]]:
    """(category, seconds) per SponsorBlock marker that was cut from the audio."""
    out = []
    for m in markers:
        if m.get('source') != 'sponsorblock' or not is_cut_marker(m):
            continue
        start, end = finite_number(m.get('start')), finite_number(m.get('end'))
        if start is not None and end is not None and end > start:
            out.append((normalize_segment_category(m.get('category')) or 'other', end - start))
    return out


class SponsorBlockStatsMixin:
    """Reads behind GET /stats/sponsorblock."""

    def get_sponsorblock_stats(self) -> dict:
        """Counters over episodes that carry SponsorBlock data; each query walks a partial index, not the episode table."""
        conn = self.get_connection()
        by_state = {r['sb_state']: r['n'] for r in conn.execute(
            "SELECT sb_state, COUNT(*) AS n FROM episodes WHERE sb_state IS NOT NULL GROUP BY sb_state")}
        segments, seconds = Counter(), Counter()
        marked = 0
        for row in conn.execute(
                "SELECT ed.ad_markers_json FROM episodes e LEFT JOIN episode_details ed ON ed.episode_id = e.id "
                "WHERE e.sb_segment_uuids IS NOT NULL AND e.sb_segment_uuids != '[]'"):
            marked += 1
            for category, secs in _cut_seconds(parse_ad_markers(row['ad_markers_json']) or []):
                segments[category] += 1
                seconds[category] += secs
        submitted = {'submitted': 0, 'duplicate': 0, 'failed': 0}
        for row in conn.execute("SELECT sb_submissions FROM episodes WHERE sb_submissions IS NOT NULL"):
            for record in load_json_list(row['sb_submissions']):
                status = record.get('status') if isinstance(record, dict) else None
                key = 'failed' if status in FAILED_SUBMISSIONS else status
                if key in submitted:
                    submitted[key] += 1
        votes = {'up': 0, 'down': 0, 'failed': 0}
        for row in conn.execute("SELECT sb_votes_cast FROM episodes WHERE sb_votes_cast IS NOT NULL"):
            for record in load_json_dict(row['sb_votes_cast']).values():
                if not isinstance(record, dict):
                    continue
                key = record.get('vote') if record.get('status') == 'sent' else 'failed'
                if key in votes:
                    votes[key] += 1
        waiting, watching, exhausted = (by_state.get('waiting', 0) + by_state.get('probing', 0),
                                        by_state.get('watching', 0), by_state.get('exhausted', 0))
        return {
            'hasData': bool(marked + waiting + watching + exhausted + sum(submitted.values()) + sum(votes.values())),
            'episodesWithMarks': marked,
            'segmentsUsed': segments.total(),
            'secondsRemoved': round(seconds.total(), 1),
            'segmentsByCategory': sorted(
                ({'category': c, 'segments': n, 'seconds': round(seconds[c], 1)} for c, n in segments.items()),
                key=lambda x: (-x['segments'], x['category'])),
            'episodesWaiting': waiting,
            'episodesWatching': watching,
            'episodesExhausted': exhausted,
            'submissions': submitted,
            'votes': votes,
        }
