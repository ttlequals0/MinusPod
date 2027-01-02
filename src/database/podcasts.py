"""Podcast CRUD mixin for MinusPod database."""
import json
import logging
from datetime import datetime, timedelta, timezone

from config import (
    DEFAULT_AUDIO_REPLACEMENT_SOUND_ENABLED, DEFAULT_AUDIO_MP3_STREAM_COPY_ENABLED,
    coerce_bool_setting, resolve_segment_category_actions_map,
    resolve_segment_override_actions_map, SegmentActions,
)
from database.error_text import redact_error
from database.fingerprint_cleanup import delete_matches_for_podcast, delete_pattern_dependents_in
from utils.constants import EpisodeStatus
from utils.sql import chunked
from utils.time import ISO_FORMAT, now_ms, parse_iso_utc, utc_now_iso
from utils.validation import nullable_bool

# The feed's network: the override, else the detected network. Writers store the override trimmed.
EFFECTIVE_NETWORK_SQL = "COALESCE(network_id_override, network_id)"
# The feed's ad platform: the override, else the one its URLs name. Writers store the override trimmed.
def effective_platform_sql(alias: str = '') -> str:
    """SQL for the feed's effective platform, with the podcasts table alias when the query uses one."""
    prefix = f'{alias}.' if alias else ''
    return f"COALESCE(NULLIF({prefix}dai_platform_override, ''), {prefix}dai_platform)"


EFFECTIVE_PLATFORM_SQL = effective_platform_sql()
MAX_NETWORK_ID_CHARS = 100


def normalize_network_id(value):
    """A string network id trimmed, blank as None; other values unchanged."""
    if isinstance(value, str):
        return value.strip() or None
    return value

logger = logging.getLogger(__name__)


# Per-status episode counts folded into the LEFT JOIN aggregation (#466), derived
# from the enum so a new status is not dropped. COMPLETED is an API alias and
# PROCESSED already aggregates as processed_count, so both are excluded.
EPISODE_STATUSES = tuple(
    s.value for s in EpisodeStatus
    if s not in (EpisodeStatus.COMPLETED, EpisodeStatus.PROCESSED)
)
_STATUS_COUNT_SELECT = ',\n'.join(
    f"SUM(CASE WHEN e.status = '{s}' THEN 1 ELSE 0 END) as status_{s}"
    for s in EPISODE_STATUSES
) + (",\n"
     "SUM(CASE WHEN e.approval_pending_at IS NOT NULL THEN 1 ELSE 0 END) "
     "as awaiting_approval_count")


def podping_declaration_columns(uses_podping: bool | None,
                                hive_accounts: list[str] | None) -> dict:
    """A parsed <podcast:podping> declaration as podcasts-table columns.

    Stamps podping_checked_at to tell a feed with no tag from one never read
    (both leave podping_uses NULL).
    """
    return {
        'podping_uses': None if uses_podping is None else int(uses_podping),
        'podping_hive_accounts': json.dumps(hive_accounts) if hive_accounts else None,
        'podping_checked_at': utc_now_iso(),
    }



def effective_retention_days(override, global_days: int) -> int:
    """Single source of retention precedence: the per-feed override when non-NULL, else the global window.

    Shared by the per-feed resolver and the bulk sweep so the two cannot diverge."""
    return int(override) if override is not None else int(global_days)


def effective_keep_original(override, global_keep: bool) -> bool:
    """Single source of keep-original precedence, mirror of
    effective_retention_days."""
    return bool(override) if override is not None else bool(global_keep)


def is_local_feed(podcast: dict | None) -> bool:
    """True when the row is a local (imported-archive) feed."""
    return bool(podcast) and podcast.get('feed_type') == 'local'


# Combined feed of recent processed episodes (#721): one row, fixed slug.
RECENTS_SLUG = 'recents'

FEED_TYPES = ('subscribed', 'local', 'recents', 'youtube')
# Recents membership is an allow-list so a new feed type stays out of the public feed until classified.
RECENTS_MEMBER_FEED_TYPES = ('subscribed', 'local', 'youtube')


def has_upstream(podcast) -> bool:
    """Subscribed feeds have an upstream RSS to fetch; local and recents feeds do not."""
    return bool(podcast) and podcast.get('feed_type', 'subscribed') not in ('local', 'recents')


def has_upstream_audio(podcast) -> bool:
    """True when the enclosure can be fetched from the source again."""
    return (podcast or {}).get('feed_type', 'subscribed') not in ('local', 'recents', 'youtube')


def direct_mode_allowed(podcast) -> bool:
    """True when the feed may be set to direct mode: one whose audio can be fetched from the source."""
    return has_upstream_audio(podcast)


def is_recents_feed(podcast: dict | None) -> bool:
    return bool(podcast) and podcast.get('feed_type') == 'recents'


def effective_dai_platform(podcast: dict | None) -> str | None:
    """The platform override, else the URL-derived platform; the only value pattern scope and sharing use."""
    return (podcast.get('dai_platform_override') or podcast.get('dai_platform') or None) if podcast else None


def display_dai_platform(podcast: dict | None) -> str | None:
    """The effective platform, else the text-only hint; for display and the differential gate, never scope or sharing.

    An override counts for the gate: setting a platform states that the feed uses its ad insertion.
    """
    return (effective_dai_platform(podcast) or podcast.get('dai_platform_hint')) if podcast else None


def is_youtube_feed(podcast: dict | None) -> bool:
    return bool(podcast) and podcast.get('feed_type') == 'youtube'


# Built-in feed that collects pasted single-video links.
ONEOFFS_SLUG = 'one-offs'
ONEOFF_KIND = 'oneoff'
BUILTIN_FEED_SLUGS = frozenset({RECENTS_SLUG, ONEOFFS_SLUG})


def is_oneoffs_feed(podcast: dict | None) -> bool:
    return is_youtube_feed(podcast) and podcast.get('youtube_source_kind') == ONEOFF_KIND


def owns_episode_rows(podcast: dict | None) -> bool:
    """True when the feed owns its episode rows, so a single delete removes files and row."""
    return is_local_feed(podcast) or is_oneoffs_feed(podcast)


def bulk_delete_removes_episodes(podcast: dict | None) -> bool:
    """True when the bulk delete action removes files and rows, not just processed output."""
    return is_oneoffs_feed(podcast)


def oneoffs_title_prefix_enabled(podcast: dict | None) -> bool:
    """True when episode titles in the one-offs feed carry the channel name."""
    return is_oneoffs_feed(podcast) and podcast.get('title_prefix_author') != 0


def recents_cutoff(podcast: dict) -> str:
    """Membership starts on the day the row was created: a date-only string
    sorts before any timestamp of that day, so `published_at >= cutoff` works."""
    return (podcast.get('created_at') or '')[:10]


_ALL_PODCASTS_SQL = f"""
    SELECT p.*,
           COUNT(e.id) as episode_count,
           SUM(CASE WHEN e.status = 'processed' THEN 1 ELSE 0 END) as processed_count,
           MAX(e.created_at) as last_episode_date,
           {_STATUS_COUNT_SELECT}
    FROM podcasts p
    LEFT JOIN episodes e ON p.id = e.podcast_id
    GROUP BY p.id
    ORDER BY p.created_at DESC
"""  # noqa: S608 (_STATUS_COUNT_SELECT is a fixed enum-derived string, not user input)


# An untrusted cache that a failed attempt left unrepaired may try again this long after it.
MARKER_REPAIR_RETRY_SECONDS = 3600


class PodcastMixin:
    """Podcast management methods."""

    def get_all_podcasts(self) -> list[dict]:
        """Get all podcasts with episode counts, unbounded.

        For callers needing every feed (OPML export, refresh count); use
        get_podcasts_page for a paginated view.
        """
        conn = self.get_connection()
        cursor = conn.execute(_ALL_PODCASTS_SQL)  # noqa: S608
        return [dict(row) for row in cursor.fetchall()]

    def get_all_podcast_rows(self) -> list[dict]:
        """Every podcast row, newest first, without the per-feed episode aggregation."""
        cursor = self.get_connection().execute(
            "SELECT * FROM podcasts ORDER BY created_at DESC")
        return [dict(row) for row in cursor.fetchall()]

    def get_podcast_slugs(self) -> list[str]:
        """Every feed slug and nothing else."""
        return [row['slug'] for row in self.get_connection().execute("SELECT slug FROM podcasts")]

    def count_podcasts(self) -> int:
        return self.get_connection().execute("SELECT COUNT(*) FROM podcasts").fetchone()[0]

    def get_podcasts_page(self, limit: int, offset: int) -> tuple[list[dict], int]:
        """One page of podcasts with episode counts, plus the total feed count."""
        conn = self.get_connection()
        total = conn.execute("SELECT COUNT(*) FROM podcasts").fetchone()[0]
        cursor = conn.execute(
            _ALL_PODCASTS_SQL + " LIMIT ? OFFSET ?", (limit, offset))  # noqa: S608
        return [dict(row) for row in cursor.fetchall()], total

    def get_podcast_feed_urls(self) -> list[dict]:
        """slug + source_url only. The podping listener rebuilds its feed map
        every minute and needs nothing from the episode aggregation."""
        cursor = self.get_connection().execute(
            "SELECT slug, source_url, feed_type FROM podcasts")
        return [dict(row) for row in cursor.fetchall()]

    def get_custom_network_overrides(self) -> list[str]:
        """Distinct non-empty network_id_override values across all podcasts.

        Operator-typed network names act as both id and label; listing them lets a
        network created on one feed appear in every other feed's dropdown.
        """
        conn = self.get_connection()
        cursor = conn.execute("""
            SELECT DISTINCT network_id_override
            FROM podcasts
            WHERE network_id_override IS NOT NULL
        """)
        return [row['network_id_override'] for row in cursor.fetchall()]

    def get_effective_network_id(self, slug: str) -> str | None:
        """The feed's network: the override, else the detected network, else None."""
        row = self.get_connection().execute(
            f"SELECT {EFFECTIVE_NETWORK_SQL} AS network FROM podcasts WHERE slug = ?", (slug,)  # noqa: S608
        ).fetchone()
        return (row['network'] or None) if row else None

    def get_media_address_overrides(self) -> dict[str, int]:
        """Slug to media_address_override (0 or 1) of the feeds that set one, in one query."""
        rows = self.get_connection().execute(
            "SELECT slug, media_address_override FROM podcasts WHERE media_address_override IS NOT NULL").fetchall()
        return {r['slug']: r['media_address_override'] for r in rows}

    def get_podcast_slugs_for_episodes(self, episode_ids: list[str]) -> dict[str, str]:
        """{episode_id: feed slug} for unambiguous episode ids, in one query per 500 ids."""
        found: dict[str, str] = {}
        ids = list(dict.fromkeys(i for i in episode_ids if i))
        for chunk in chunked(ids):
            rows = self.get_connection().execute(
                "SELECT e.episode_id, p.slug FROM episodes e JOIN podcasts p ON p.id = e.podcast_id "  # noqa: S608
                f"WHERE e.episode_id IN ({','.join('?' * len(chunk))}) "
                "GROUP BY e.episode_id HAVING COUNT(DISTINCT p.slug) = 1", chunk).fetchall()
            found.update({r['episode_id']: r['slug'] for r in rows})
        return found

    def get_slugs_by_source_guid(self) -> dict[str, list[str]]:
        """{source guid: feed slugs, oldest first} for every feed that stores one."""
        slugs: dict[str, list[str]] = {}
        for r in self.get_connection().execute(
                "SELECT source_guid, slug FROM podcasts WHERE source_guid IS NOT NULL ORDER BY id"):
            slugs.setdefault(r['source_guid'], []).append(r['slug'])
        return slugs

    def get_source_guid_stamp(self) -> str:
        """A cheap stamp that changes when a feed with a source guid is added or removed."""
        count, newest = self.get_connection().execute(
            "SELECT COUNT(*), COALESCE(MAX(id), 0) FROM podcasts WHERE source_guid IS NOT NULL").fetchone()
        return f'{count}:{newest}'

    def get_effective_dai_platform(self, slug: str) -> str | None:
        """The feed's ad platform: the override, else the one its URLs name, else None; the one pattern scope uses."""
        row = self.get_connection().execute(
            f"SELECT {EFFECTIVE_PLATFORM_SQL} AS platform FROM podcasts WHERE slug = ?", (slug,)  # noqa: S608
        ).fetchone()
        return (row['platform'] or None) if row else None

    def get_podcast_by_slug(self, slug: str) -> dict | None:
        """Get podcast by slug with episode counts."""
        conn = self.get_connection()
        cursor = conn.execute(f"""
            SELECT p.*,
                   COUNT(e.id) as episode_count,
                   SUM(CASE WHEN e.status = 'processed' THEN 1 ELSE 0 END) as processed_count,
                   MAX(e.created_at) as last_episode_date,
                   {_STATUS_COUNT_SELECT}
            FROM podcasts p
            LEFT JOIN episodes e ON p.id = e.podcast_id
            WHERE p.slug = ?
            GROUP BY p.id
        """, (slug,))  # noqa: S608
        row = cursor.fetchone()
        return dict(row) if row else None

    def get_podcast_row(self, slug: str) -> dict | None:
        """Get one podcast without scanning its episodes."""
        row = self.get_connection().execute(
            "SELECT * FROM podcasts WHERE slug = ?", (slug,)
        ).fetchone()
        return dict(row) if row else None

    def is_direct_feed_slug(self, slug: str) -> bool:
        """True when the feed is in direct mode."""
        row = self.get_connection().execute(
            "SELECT direct_enabled FROM podcasts WHERE slug = ?", (slug,)).fetchone()
        return bool(row and row['direct_enabled'])

    def get_podcast_rss_freshness(self, slug: str) -> tuple[str | None, str | None]:
        """Return (last_checked_at, last_refresh_attempt_at) for a feed, both None when it is unknown."""
        row = self.get_connection().execute(
            "SELECT last_checked_at, last_refresh_attempt_at FROM podcasts WHERE slug = ?", (slug,)
        ).fetchone()
        return (row['last_checked_at'], row['last_refresh_attempt_at']) if row else (None, None)

    def touch_feed_request(self, slug: str, min_interval_seconds: float) -> bool:
        """Stamp a served-RSS request unless one was stamped within
        min_interval_seconds. Returns True when a row was written."""
        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(seconds=min_interval_seconds)).strftime(ISO_FORMAT)
        with self.transaction(immediate=True) as conn:
            cursor = conn.execute(
                """UPDATE podcasts SET last_feed_request_at = ?
                   WHERE slug = ?
                     AND (last_feed_request_at IS NULL OR last_feed_request_at < ?)""",
                (now.strftime(ISO_FORMAT), slug, cutoff),
            )
            return cursor.rowcount > 0

    def get_due_feed_slugs(self, limit: int) -> list[str]:
        """Upstream feeds past next_refresh_at (NULL counts as due), most overdue first, capped at limit.

        A feed attempted in the last 30s is excluded so a crash cannot re-select it every tick."""
        now = datetime.now(timezone.utc)
        settled = (now - timedelta(seconds=30)).strftime(ISO_FORMAT)
        rows = self.get_connection().execute(
            """SELECT slug FROM podcasts
               WHERE feed_type NOT IN ('local', 'recents')
                 AND source_url IS NOT NULL AND source_url != ''
                 AND (next_refresh_at IS NULL OR next_refresh_at <= ?)
                 AND (last_refresh_attempt_at IS NULL OR last_refresh_attempt_at < ?)
               ORDER BY COALESCE(next_refresh_at, '') ASC, slug ASC
               LIMIT ?""",
            (now.strftime(ISO_FORMAT), settled, limit),
        ).fetchall()
        return [row['slug'] for row in rows]

    def clamp_next_refresh_at(self, ceiling_seconds: int, floor_seconds: int, ceiling_reason: str) -> int:
        """Pull healthy feeds' waits in to the new ceiling and floor; returns rows changed.

        Feeds under Retry-After or failure backoff are untouched. Runs in the caller's transaction."""
        now = datetime.now(timezone.utc)
        params = {
            'now': now.strftime(ISO_FORMAT), 'ceiling': ceiling_seconds, 'floor': floor_seconds,
            'latest': (now + timedelta(seconds=ceiling_seconds)).strftime(ISO_FORMAT),
            'soonest': (now + timedelta(seconds=floor_seconds)).strftime(ISO_FORMAT),
            'reason': ceiling_reason,
        }
        return self.get_connection().execute(
            """UPDATE podcasts SET
                    next_refresh_at = CASE
                        WHEN refresh_interval_seconds > :ceiling THEN MIN(COALESCE(next_refresh_at, :latest), :latest)
                        WHEN refresh_interval_seconds > :floor AND refresh_interval_reason IN ('floor', 'due', 'fixed')
                            THEN MIN(COALESCE(next_refresh_at, :soonest), :soonest)
                        WHEN next_refresh_at > :latest THEN :latest
                        ELSE next_refresh_at END,
                    refresh_interval_reason = CASE
                        WHEN refresh_interval_seconds > :ceiling
                             AND COALESCE(refresh_interval_reason, '') NOT IN ('hint', 'dormant') THEN :reason
                        ELSE refresh_interval_reason END,
                    refresh_interval_seconds = CASE
                        WHEN refresh_interval_seconds > :ceiling THEN :ceiling
                        WHEN refresh_interval_seconds > :floor AND refresh_interval_reason IN ('floor', 'due', 'fixed')
                            THEN :floor
                        ELSE refresh_interval_seconds END
                WHERE feed_type NOT IN ('local', 'recents')
                  AND source_url IS NOT NULL AND source_url != ''
                  AND COALESCE(refresh_failure_count, 0) = 0
                  AND (retry_after_until IS NULL OR retry_after_until <= :now)
                  AND (refresh_interval_seconds > :ceiling OR next_refresh_at > :latest
                       OR (refresh_interval_seconds > :floor AND refresh_interval_reason IN ('floor', 'due', 'fixed')))""",
            params).rowcount

    def get_recent_episode_dates(self, podcast_id: int, limit: int = 30) -> list[str]:
        """Newest published_at values of a feed's episodes (ISO text), for cadence estimation."""
        rows = self.get_connection().execute(
            """SELECT published_at FROM episodes
               WHERE podcast_id = ? AND published_at IS NOT NULL AND published_at != ''
               ORDER BY published_at DESC LIMIT ?""",
            (podcast_id, limit),
        ).fetchall()
        return [row['published_at'] for row in rows]

    def claim_unmarked_repair(self, slug: str, honor_host_hold: bool = True) -> bool:
        """True for the one repair attempt an untrusted cache gets until it is rendered, or for an hour; shared by every worker.

        A host-imposed Retry-After is never overridden when honor_host_hold is set.
        """
        conn = self.get_connection()
        if honor_host_hold:
            row = conn.execute("SELECT retry_after_until FROM podcasts WHERE slug = ?", (slug,)).fetchone()
            until = parse_iso_utc(row['retry_after_until']) if row else None
            if until and until > datetime.now(timezone.utc):
                return False
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=MARKER_REPAIR_RETRY_SECONDS)).strftime(ISO_FORMAT)
        cursor = conn.execute(
            "UPDATE podcasts SET marker_repair_tried_at = ? WHERE slug = ? "
            "AND (marker_repair_tried_at IS NULL OR marker_repair_tried_at < ?)",
            (utc_now_iso(), slug, cutoff))
        conn.commit()
        return cursor.rowcount == 1

    def clear_unmarked_repair(self, slug: str) -> None:
        """Forget the early repair attempt once the feed has been rendered with its marker."""
        conn = self.get_connection()
        conn.execute("UPDATE podcasts SET marker_repair_tried_at = NULL WHERE slug = ? AND marker_repair_tried_at IS NOT NULL", (slug,))
        conn.commit()

    def get_refresh_hold_until(self, slug: str) -> datetime | None:
        """When a client poll may fetch a failing feed again, or None when nothing holds it.

        Held by a host's Retry-After, or by the failure backoff while the feed is failing."""
        row = self.get_connection().execute(
            "SELECT next_refresh_at, retry_after_until, refresh_failure_count "
            "FROM podcasts WHERE slug = ?", (slug,)).fetchone()
        if not row:
            return None
        now = datetime.now(timezone.utc)
        holds = [parse_iso_utc(row['retry_after_until'])]
        if (row['refresh_failure_count'] or 0) > 0:
            holds.append(parse_iso_utc(row['next_refresh_at']))
        holds = [h for h in holds if h and h > now]
        return max(holds) if holds else None

    def get_feed_problems(self, threshold: int) -> list[dict]:
        """Upstream feeds with at least `threshold` consecutive refresh failures, worst first."""
        rows = self.get_connection().execute(
            """SELECT slug, title, source_url, refresh_failure_count, last_refresh_error,
                      last_refresh_error_kind, last_refresh_error_at, last_refresh_ok_at,
                      last_checked_at, next_refresh_at
               FROM podcasts
               WHERE refresh_failure_count >= ?
                 AND feed_type NOT IN ('local', 'recents')
                 AND source_url IS NOT NULL AND source_url != ''
               ORDER BY refresh_failure_count DESC, slug ASC""",
            (threshold,),
        ).fetchall()
        return [dict(row) for row in rows]

    def count_subscribed_feeds(self) -> int:
        """Number of upstream-fetched feeds, used to size the staggered refresh
        batch so the whole set is covered within one interval."""
        return self.get_connection().execute(
            "SELECT COUNT(*) FROM podcasts "
            "WHERE feed_type NOT IN ('local', 'recents') "
            "AND source_url IS NOT NULL AND source_url != ''"
        ).fetchone()[0]

    def get_feeds_min_last_checked_at(self) -> str | None:
        """Oldest successful refresh across subscribed feeds that have refreshed, or None.

        Backs the dashboard's 'all feeds fresh as of T' indicator. A feed that now
        fails keeps its old timestamp and holds this back (honest staleness); one
        that never succeeded is ignored rather than pinning it to empty."""
        return self.get_connection().execute(
            "SELECT MIN(last_checked_at) FROM podcasts "
            "WHERE feed_type NOT IN ('local', 'recents') AND last_checked_at IS NOT NULL"
        ).fetchone()[0]

    def get_feeds_last_successful_refresh_at(self) -> str | None:
        """Most recent successful refresh across subscribed feeds, for the
        health panel's 'is refresh working at all' signal. A max, so one stale
        feed cannot blank it."""
        return self.get_connection().execute(
            "SELECT MAX(last_checked_at) FROM podcasts "
            "WHERE feed_type NOT IN ('local', 'recents')"
        ).fetchone()[0]

    def get_podcast_slug(self, podcast_id: int) -> str | None:
        """Slug for a podcast id (cheap single-column lookup)."""
        conn = self.get_connection()
        row = conn.execute(
            "SELECT slug FROM podcasts WHERE id = ?", (podcast_id,)).fetchone()
        return row['slug'] if row else None

    def get_podcast_detection_mode(self, slug: str) -> str | None:
        """Per-feed detection_mode only, skipping the episode aggregation get_podcast_by_slug runs."""
        conn = self.get_connection()
        cursor = conn.execute(
            "SELECT detection_mode FROM podcasts WHERE slug = ?", (slug,))
        row = cursor.fetchone()
        return row['detection_mode'] if row else None

    def get_podcast_queue_priority(self, slug: str) -> int | None:
        """Per-feed queue_priority column only, without the full get_podcast_by_slug join."""
        conn = self.get_connection()
        cursor = conn.execute(
            "SELECT queue_priority FROM podcasts WHERE slug = ?", (slug,))
        row = cursor.fetchone()
        return row['queue_priority'] if row else None

    _CUE_OVERRIDE_COLS = (
        'cue_create_from_pairs_override',
        'cue_cut_matches_override',
        'cue_pair_min_break_override',
        'cue_pair_max_break_override',
        'cue_pair_max_break_fraction_override',
        'cue_snap_confidence_override',
        'cue_snap_lead_override',
        'cue_snap_lag_override',
        'cue_block_reach_override',
    )

    # Boundary-snap opt-in flags (NULL/0 = off, 1 = on; no global to inherit).
    _SNAP_FLAG_COLS = (
        'silence_snap_enabled',
        'transition_snap_enabled',
    )

    # Phase C held-for-review per-feed columns.
    _HELD_REVIEW_COLS = (
        'max_ad_duration_override',
        'max_ad_duration_reject_override',
        'ad_detection_exclude_start_override',
        'splice_veto_enabled',
        'cue_gated_approval',
    )

    # Cross-fetch mode plus the legacy nullable boolean API field.
    _DIFFERENTIAL_COLS = (
        'differential_fetch_enabled', 'differential_fetch_mode',
    )

    def get_podcast_cue_settings_overrides(self, podcast_id: int) -> dict:
        """Per-feed cue knob overrides plus boundary-snap flags in one query.

        Keys match the DB column names; values are raw (None means no override).
        """
        cols = (self._CUE_OVERRIDE_COLS + self._SNAP_FLAG_COLS
                + self._HELD_REVIEW_COLS + self._DIFFERENTIAL_COLS)
        cols_sql = ', '.join(cols)
        conn = self.get_connection()
        cursor = conn.execute(
            f"SELECT {cols_sql} FROM podcasts WHERE id = ?",  # noqa: S608
            (podcast_id,),
        )
        row = cursor.fetchone()
        if not row:
            return dict.fromkeys(cols)
        return dict(row)

    def get_podcast_cue_score_override(self, podcast_id: int) -> float | None:
        """Per-feed cue_template_score_override only (cheap id-based lookup)."""
        conn = self.get_connection()
        cursor = conn.execute(
            "SELECT cue_template_score_override FROM podcasts WHERE id = ?", (podcast_id,))
        row = cursor.fetchone()
        if not row:
            return None
        val = row['cue_template_score_override']
        return float(val) if val is not None else None

    def create_podcast(self, slug: str, source_url: str, title: str = None,
                        feed_type: str = 'subscribed', conn=None,
                        backfill_pending: bool = False, follow: bool = True,
                        device_added: bool = False) -> int:
        """Create a new podcast. Returns podcast ID.

        New feeds get own_episode_guids=1 (#598). feed_type is immutable after
        creation (not in update_podcast's whitelist). backfill_pending marks a feed added through the add flow.
        follow=False skips the first profile's follow, for a feed a client adds and follows itself.
        device_added marks a feed added through the client API, which keeps the strict fetch tier until an administrator edits its address.
        """
        own_conn = conn is None
        if own_conn:
            conn = self.get_connection()
        cursor = conn.execute(
            """INSERT INTO podcasts
               (slug, source_url, title, own_episode_guids, feed_type,
                skip_second_pass, differential_fetch_mode, backfill_pending, device_added)
               VALUES (?, ?, ?, 1, ?, NULL, NULL, ?, ?)""",
            (slug, source_url, title, feed_type, int(backfill_pending), int(device_added))
        )
        if follow:
            self.follow_new_feed(cursor.lastrowid, conn=conn)
        self.bump_gpodder_change(conn)
        if own_conn:
            conn.commit()
        return cursor.lastrowid

    def update_podcast(self, slug: str, conn=None, **kwargs) -> bool:
        """Update podcast fields. Pass conn to join an existing transaction
        (caller owns commit/rollback); omit it to commit here as before."""
        if not kwargs:
            return False

        own_conn = conn is None
        if own_conn:
            conn = self.get_connection()

        # A new address has a new identity: clear the stored guid and status so the next refresh recomputes them.
        if 'source_url' in kwargs and 'source_guid' not in kwargs and 'source_guid_status' not in kwargs:
            current = conn.execute("SELECT source_url FROM podcasts WHERE slug = ?", (slug,)).fetchone()
            if current is not None and current['source_url'] != kwargs['source_url']:
                kwargs = {**kwargs, 'source_guid': None, 'source_guid_status': None}

        # Build update query
        fields = []
        values = []
        for key, value in kwargs.items():
            if key in (
                'title', 'description', 'artwork_url', 'artwork_cached',
                'last_checked_at', 'last_refresh_attempt_at',
                'source_url', 'network_id', 'dai_platform', 'dai_platform_hint', 'source_guid', 'source_guid_status',
                'network_id_override', 'dai_platform_override', 'audio_analysis_override', 'auto_process_override', 'abs_sync_excluded', 'backfill_pending',
                'auto_process_max_age_hours_override',
                'language_override', 'download_user_agent_override', 'feed_user_agent_override',
                'title_override', 'description_override', 'detection_notes', 'detection_mode', 'chapter_notes',
                'chapters_mode', 'chapters_in_notes', 'review_links_in_notes', 'processing_summary_in_notes',
                'use_publisher_assets', 'show_notes_chapters', 'own_episode_guids',
                'cue_template_score_override',
                *self._CUE_OVERRIDE_COLS,
                *self._SNAP_FLAG_COLS,
                *self._HELD_REVIEW_COLS,
                *self._DIFFERENTIAL_COLS,
                'max_episodes', 'etag',
                'last_modified_header', 'only_expose_processed_episodes',
                'require_manual_approval',
                'refresh_failure_count', 'last_refresh_error',
                'next_refresh_at', 'refresh_interval_seconds', 'refresh_interval_reason',
                'last_refresh_ok_at', 'retry_after_until', 'http_hint_seconds',
                'update_hint_seconds', 'feed_complete', 'last_refresh_error_kind',
                'last_refresh_error_at', 'last_refresh_failure_at',
                'parse_failure_count', 'last_parse_failure_at',
                'website_url', 'passthrough_enabled', 'direct_enabled', 'device_added', 'skip_ad_detection',
                'channel_extras',
                'last_podping_at', 'podping_uses', 'podping_hive_accounts',
                'podping_checked_at', 'channel_metadata_at',
                'segment_category_actions', 'segment_override_actions',
                'detect_show_segments', 'snip_short_asks',
                'hold_for_review',
                'skip_second_pass', 'transcript_differential',
                'skip_transcription', 'cue_only_safety',
                'queue_priority', 'queue_order', 'title_skip_patterns', 'title_include_patterns',
                'description_skip_patterns',
                'description_trim_pattern', 'description_trim_mode',
                'title_skip_action', 'min_duration_seconds', 'max_duration_seconds',
                'low_ad_yield_action', 'episode_logs',
                'retention_days_override', 'keep_original_audio_override',
                'audio_replacement_sound_override', 'audio_mp3_stream_copy_override',
                'audio_normalize_override', 'vad_gap_cut_speechless_override',
                'stream_jit_override', 'stream_followup_override', 'media_address_override',
                'p20_channel_json', 'author', 'explicit', 'categories',
                'artwork_failure_state',
                'youtube_source_kind', 'youtube_source_id', 'youtube_include_shorts',
                'yt_process_delay_minutes_override', 'yt_probe_attempts_override',
                'yt_probe_interval_minutes_override', 'yt_llm_fallback_override',
                'yt_ceiling_llm_fallback_override',
                'yt_llm_on_top_override', 'yt_captions_override', 'yt_hide_private_override',
                'yt_transcribe_override', 'title_prefix_author',
            ):
                fields.append(f"{key} = ?")
                values.append(normalize_network_id(value) if key in ('network_id_override', 'dai_platform_override')
                              else redact_error(value, 500) if key == 'last_refresh_error' else value)

        if not fields:
            return False

        fields.append("updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')")
        values.append(slug)

        conn.execute(
            f"UPDATE podcasts SET {', '.join(fields)} WHERE slug = ?",  # noqa: S608
            values
        )
        if own_conn:
            conn.commit()
        return True

    def clear_refresh_failure_state(self, slug: str) -> int:
        """Reset the refresh-failure columns after a successful refresh; returns the count it cleared.

        Most feeds are already clean, and even a guarded UPDATE takes the write
        lock, queuing behind other writers during a sweep. A WAL read never waits
        on a writer, so it decides first and clean feeds take no lock. The UPDATE
        keeps its guard since a refresh may have written a failure since the read.
        """
        return self._clear_failure_columns(
            slug, 'refresh_failure_count',
            """UPDATE podcasts
               SET refresh_failure_count = 0, last_refresh_error = NULL,
                   last_refresh_error_at = NULL, last_refresh_failure_at = NULL,
                   last_refresh_error_kind = NULL
               WHERE slug = ? AND refresh_failure_count > 0""")

    def clear_parse_failure_state(self, slug: str):
        """Reset the unparseable-body backoff. Only a body that actually parsed
        clears it: a 304 refresh succeeds without parsing anything."""
        self._clear_failure_columns(
            slug, 'parse_failure_count',
            """UPDATE podcasts
               SET parse_failure_count = 0, last_parse_failure_at = NULL
               WHERE slug = ? AND parse_failure_count > 0""")

    def _clear_failure_columns(self, slug: str, count_column: str, sql: str):
        """Run `sql` only when `count_column` is set; see clear_refresh_failure_state."""
        conn = self.get_connection()
        row = conn.execute(
            f"SELECT {count_column} FROM podcasts WHERE slug = ?",  # noqa: S608
            (slug,)
        ).fetchone()
        if not row or not row[count_column]:
            return 0
        conn.execute(sql, (slug,))
        conn.commit()
        return row[count_column]

    def delete_podcast(self, slug: str, *, commit: bool = True) -> bool:
        """Delete podcast and all associated data.

        Child tables keyed on ``podcasts(id)`` cascade. Four do not: ``ad_patterns``,
        ``ad_reviewer_log`` and ``addressing_log`` hold the slug as plain TEXT, and
        ``pattern_corrections`` hangs off ``ad_patterns`` without a FK.
        ``audio_fingerprints`` cascades only with foreign_keys on, so it is deleted
        explicitly. Slugs are reused when a feed is re-added, so a surviving
        podcast-scoped pattern would apply one show's learning to the next feed.

        Wider-scope patterns keep their rows (``podcast_id`` only records where they
        were first seen) and are detached instead of deleted.
        """
        conn = self.get_connection()

        # Subselect rather than an id list: a long-running feed can hold more
        # patterns than SQLite allows bound variables. Dependants go first,
        # while the patterns they point at still exist to select from.
        doomed = "SELECT id FROM ad_patterns WHERE scope = 'podcast' AND podcast_id = ?"
        delete_pattern_dependents_in(conn, f"({doomed})", (slug,))
        conn.execute(
            f"DELETE FROM pattern_corrections WHERE pattern_id IN ({doomed})", (slug,))  # noqa: S608
        conn.execute(
            "DELETE FROM ad_patterns WHERE scope = 'podcast' AND podcast_id = ?",
            (slug,))
        self.bump_pattern_generation()

        conn.execute(
            "UPDATE ad_patterns SET podcast_id = NULL WHERE podcast_id = ?",
            (slug,))
        conn.execute(
            "DELETE FROM ad_reviewer_log WHERE podcast_id = ?", (slug,))
        conn.execute(
            "DELETE FROM addressing_log WHERE podcast_slug = ?", (slug,))
        conn.execute("DELETE FROM stream_listeners WHERE slug = ?", (slug,))
        conn.execute("DELETE FROM stream_runs WHERE podcast_id = (SELECT id FROM podcasts WHERE slug = ?)", (slug,))
        self.detach_pattern_cuts(conn, slug)
        delete_matches_for_podcast(conn, slug)
        conn.execute(
            "UPDATE audio_fingerprints SET source_podcast_slug = NULL, source_episode_id = NULL, "
            "source_start = NULL, source_end = NULL WHERE source_podcast_slug = ?", (slug,))
        conn.execute(
            "UPDATE pattern_cleanup_checks SET podcast_slug = NULL WHERE podcast_slug = ?",
            (slug,))
        conn.execute(
            "UPDATE pattern_cleanup_deleted_actions SET podcast_slug = NULL WHERE podcast_slug = ?",
            (slug,))

        # Explicit: the cascade only fires when foreign_keys is on for the connection.
        conn.execute(
            "DELETE FROM auto_process_queue WHERE podcast_id IN "
            "(SELECT id FROM podcasts WHERE slug = ?)", (slug,))

        # An excluded feed's Audiobookshelf entry is not ours to remove: forget it with the feed.
        for table in ('abs_podcasts', 'abs_pushed', 'abs_pending_trims'):
            conn.execute(
                f"DELETE FROM {table} WHERE slug = ? AND EXISTS "  # noqa: S608
                "(SELECT 1 FROM podcasts WHERE slug = ? AND abs_sync_excluded = 1)", (slug, slug))

        self.listening_forget_podcast(conn, slug, now_ms())

        cursor = conn.execute(
            "DELETE FROM podcasts WHERE slug = ?", (slug,)
        )
        if cursor.rowcount > 0:
            self.bump_gpodder_change(conn)
        if commit:
            conn.commit()
        return cursor.rowcount > 0

    def update_podcast_etag(self, slug: str, etag: str, last_modified: str) -> bool:
        """Store the RSS server's ETag and Last-Modified values for conditional GET; True on success."""
        return self.update_podcast(slug, etag=etag, last_modified_header=last_modified)

    def set_last_podping_at(self, slug: str) -> None:
        """Stamp the last received podping for a feed (UTC ISO)."""
        self.update_podcast(slug, last_podping_at=utc_now_iso())

    @staticmethod
    def _podping_declaration_from_row(row) -> dict:
        """Row columns to {'uses_podping', 'hive_accounts'}."""
        uses = row['podping_uses'] if 'podping_uses' in row.keys() else None
        raw = row['podping_hive_accounts'] if 'podping_hive_accounts' in row.keys() else None
        accounts = []
        if raw:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    accounts = [a for a in parsed if isinstance(a, str)]
            except (ValueError, TypeError):
                logger.warning("Bad podping_hive_accounts JSON; treating as none")
        return {
            'uses_podping': nullable_bool(uses),
            'hive_accounts': accounts,
        }

    def get_all_podping_declarations(self) -> dict[str, dict]:
        """slug -> podping declaration, for the listener's per-feed rules."""
        cursor = self.get_connection().execute(
            "SELECT slug, podping_uses, podping_hive_accounts FROM podcasts")
        return {row['slug']: self._podping_declaration_from_row(row)
                for row in cursor.fetchall()}

    def clear_all_podcast_etags(self) -> int:
        """Null every podcast's conditional-GET validators in one statement.

        Used when a global setting changes the served RSS body (feed auth key state)
        so the next refresh re-renders every feed instead of 304-skipping. Returns rows touched.
        """
        conn = self.get_connection()
        cursor = conn.execute(
            "UPDATE podcasts SET etag = NULL, last_modified_header = NULL")
        conn.commit()
        return cursor.rowcount

    # ---- Per-feed -> global default resolvers ----

    DEFAULT_MAX_FEED_EPISODES = 300

    def get_max_episodes_for_podcast(self, slug: str,
                                     podcast: dict | None = None) -> int:
        """Resolve max_episodes for a podcast: per-feed value if set, else
        the max_feed_episodes global setting, else DEFAULT_MAX_FEED_EPISODES.
        """
        if podcast is None:
            podcast = self.get_podcast_row(slug)
        per_feed = podcast.get('max_episodes') if podcast else None
        if per_feed:
            return int(per_feed)
        global_value = self.get_setting('max_feed_episodes')
        if global_value:
            try:
                return int(global_value)
            except (TypeError, ValueError):
                pass
        return self.DEFAULT_MAX_FEED_EPISODES

    def is_only_expose_processed_for_podcast(self, slug: str,
                                             podcast: dict | None = None) -> bool:
        """Resolve only_expose_processed_episodes: per-feed value if non-NULL, else the
        only_expose_processed_default setting, else False."""
        if podcast is None:
            podcast = self.get_podcast_row(slug)
        per_feed = podcast.get('only_expose_processed_episodes') if podcast else None
        if per_feed is not None:
            return bool(per_feed)
        return self.get_setting('only_expose_processed_default') == 'true'

    def requires_manual_approval(self, slug: str,
                                 podcast: dict | None = None) -> bool:
        """Per-feed require_manual_approval if non-NULL, else the global default."""
        if podcast is None:
            podcast = self.get_podcast_row(slug)
        per_feed = podcast.get('require_manual_approval') if podcast else None
        if per_feed is not None:
            return bool(per_feed)
        return self.get_setting('require_manual_approval_default') == 'true'

    def resolve_detect_show_segments(self, slug: str,
                                     podcast: dict | None = None) -> bool:
        """Resolve detect_show_segments: per-feed value if non-NULL, else the global setting, else False."""
        return self.resolve_feed_bool(slug, 'detect_show_segments', 'detect_show_segments', podcast)

    def any_stream_jit_override_on(self) -> bool:
        """Whether any feed forces streaming on; one EXISTS over a small table."""
        return self.get_connection().execute(
            "SELECT EXISTS(SELECT 1 FROM podcasts WHERE stream_jit_override = 1)"
        ).fetchone()[0] == 1

    def resolve_feed_bool(self, slug: str, column: str, setting_key: str,
                          podcast: dict | None = None, default: bool = False) -> bool:
        """Per-feed `column` if non-NULL (0=off, 1=on), else the `setting_key` global (`default` when unset)."""
        if podcast is None:
            podcast = self.get_podcast_row(slug)
        per_feed = podcast.get(column) if podcast else None
        if per_feed is not None:
            return bool(per_feed)
        value = self.get_setting(setting_key)
        return default if value is None else coerce_bool_setting(value)

    def resolve_retention_days(self, slug: str,
                               podcast: dict | None = None) -> int:
        """Retention window for one feed, in days.

        Per-feed retention_days_override wins when non-NULL, else the global
        retention_days. 0 or less means never delete, so an archived feed is one
        whose resolved window is 0. Precedence lives in effective_retention_days,
        shared with the bulk sweep in maintenance.py.
        """
        if podcast is None:
            podcast = self.get_podcast_row(slug)
        per_feed = podcast.get('retention_days_override') if podcast else None
        try:
            global_days = int(self.get_setting('retention_days') or '30')
        except (TypeError, ValueError):
            global_days = 30
        return effective_retention_days(per_feed, global_days)

    def resolve_keep_original_audio(self, slug: str,
                                    podcast: dict | None = None) -> bool:
        """Whether to retain the pre-cut original for one feed.

        Per-feed keep_original_audio_override wins when non-NULL, else the global
        keep_original_audio setting (on when unset).
        """
        if podcast is None:
            podcast = self.get_podcast_row(slug)
        per_feed = podcast.get('keep_original_audio_override') if podcast else None
        global_keep = (self.get_setting('keep_original_audio') or 'true').lower() != 'false'
        return effective_keep_original(per_feed, global_keep)

    def resolve_audio_normalize(self, slug: str, podcast: dict | None = None) -> bool:
        """Audio leveling for one feed: per-feed override if non-NULL, else the global setting."""
        return self.resolve_feed_bool(
            slug, 'audio_normalize_override', 'audio_normalize_enabled', podcast)

    def resolve_vad_gap_cut_speechless_adjacent(self, slug: str,
                                                podcast: dict | None = None) -> bool:
        """Cut speech-free gaps next to ads: per-feed override if non-NULL, else the global setting."""
        return self.resolve_feed_bool(
            slug, 'vad_gap_cut_speechless_override', 'vad_gap_cut_speechless_adjacent', podcast)

    def resolve_audio_output(self, slug: str, podcast: dict | None = None) -> dict:
        """Resolve sound and stream-copy choices for one feed."""
        if podcast is None:
            podcast = self.get_podcast_row(slug)
        resolved = {}
        for name, default in (
                ('replacement_sound', DEFAULT_AUDIO_REPLACEMENT_SOUND_ENABLED),
                ('mp3_stream_copy', DEFAULT_AUDIO_MP3_STREAM_COPY_ENABLED)):
            override = (podcast or {}).get(f'audio_{name}_override')
            resolved[f'{name}_enabled'] = (
                bool(override) if override is not None
                else self.get_setting_bool(f'audio_{name}_enabled', default))
        return resolved

    def resolve_segment_actions(self, slug: str, podcast: dict | None = None,
                                global_actions: dict[str, str] | None = None) -> SegmentActions:
        """Map for every SEGMENT_CATEGORIES key: per-feed override, then global setting, then DEFAULT_SEGMENT_ACTION.

        The map's `overrides` holds the override rows resolved the same way (per-feed
        segment_override_actions over the global setting over DEFAULT_SEGMENT_OVERRIDE_ACTIONS).
        Malformed JSON counts as unset. Pass resolved global_actions (a SegmentActions to also reuse
        its override rows) to skip the queries across many feeds.
        """
        if podcast is None:
            podcast = self.get_podcast_row(slug)
        global_overrides = getattr(global_actions, 'overrides', None)
        if global_actions is None:
            global_actions = resolve_segment_category_actions_map(
                self.get_setting('segment_category_actions'))
        if global_overrides is None:
            global_overrides = resolve_segment_override_actions_map(
                self.get_setting('segment_override_actions'))
        per_feed_raw = podcast.get('segment_category_actions') if podcast else None
        per_feed_overrides = podcast.get('segment_override_actions') if podcast else None
        return SegmentActions(
            resolve_segment_category_actions_map(per_feed_raw, baseline=global_actions),
            resolve_segment_override_actions_map(per_feed_overrides, baseline=global_overrides))

    def resolve_global_segment_actions(self) -> SegmentActions:
        """The global category map and override rows, for resolve_segment_actions across many feeds."""
        return SegmentActions(
            resolve_segment_category_actions_map(self.get_setting('segment_category_actions')),
            resolve_segment_override_actions_map(self.get_setting('segment_override_actions')))
