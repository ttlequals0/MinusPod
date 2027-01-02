"""Auto-process queue mixin for MinusPod database."""
import json
import logging
from datetime import datetime, timedelta, timezone

from config import (
    AUTO_PROCESS_MAX_AGE_HOURS_BOUNDS, AUTO_PROCESS_MAX_AGE_HOURS_DEFAULT,
    FEED_ADD_BACKFILL_COUNT_BOUNDS, FEED_ADD_BACKFILL_COUNT_DEFAULT,
    DEFER_SERVICE_LLM, LANE_LIGHT, LANE_STREAM, QUEUE_ORDERS, REPROCESS_MODE_RECUT,
    is_direct_feed, resolve_dormant_feed_days,
)
from database.episodes import EPISODE_FRESH_START_SET_SQL, HAS_TRANSCRIPT_SQL, normalize_published_at
from database.error_text import redact_error
from database.podcasts import has_upstream
from utils.sql import chunked
from utils.time import ISO_FORMAT, utc_now, utc_now_iso

logger = logging.getLogger(__name__)

AUTO_PROCESS_DISABLED = 'disabled'
AUTO_PROCESS_DORMANT = 'dormant'
AUTO_PROCESS_DIRECT = 'direct'

# Priority boosts (#625) on top of the feed's queue_priority (10 high / 0 normal /
# -10 low) at enqueue. Fallback defaults: stored queue_*_boost settings override them.
FRESH_EPISODE_BOOST = 5
MANUAL_REQUEST_BOOST = 20
BULK_REQUEST_BOOST = 0
FRESH_WINDOW_HOURS = 48

# Bounds for a hand-set row priority (#696). Wide enough to clear a feed's
# base priority plus every boost, tight enough that a typo cannot park a row
# beyond anything the queue will ever enqueue.
QUEUE_PRIORITY_MIN = -1000
QUEUE_PRIORITY_MAX = 1000

_BOOST_SETTINGS = (
    ('queue_manual_boost', MANUAL_REQUEST_BOOST),
    ('queue_fresh_boost', FRESH_EPISODE_BOOST),
    ('queue_bulk_boost', BULK_REQUEST_BOOST),
)


def _resolve_boost(key: str, fallback: int) -> int:
    from database import Database
    try:
        return int(Database().get_setting(key))
    except Exception:
        return fallback


def resolve_queue_boosts() -> dict[str, int]:
    """Stored boost settings with per-key fallback to the constants.

    Inline import: a module-level Database import would be circular.
    """
    return {key: _resolve_boost(key, fallback) for key, fallback in _BOOST_SETTINGS}

DEFAULT_QUEUE_ORDER = 'queued'


def resolve_queue_order(feed_value: str | None, global_value: str | None) -> str:
    """The feed's order when valid, else the global one, else the default."""
    for value in (feed_value, global_value):
        if value in QUEUE_ORDERS:
            return value
    return DEFAULT_QUEUE_ORDER


# A feed's order picks which pending row takes each of its places; julianday() is NULL for undated rows, which sort last.
_ORDERED_PENDING_CTE = """
WITH claimable AS (
    SELECT q.id, q.podcast_id, q.priority, q.created_at,
           COALESCE(q.slot_created_at, q.created_at) AS slot_created_at,
           COALESCE(q.slot_id, q.id) AS slot_id,
           julianday(q.published_at) AS published_jd,
           CASE WHEN p.queue_order IN ({orders}) THEN p.queue_order ELSE ? END AS feed_order
    FROM auto_process_queue q
    JOIN podcasts p ON q.podcast_id = p.id{join_sql}
    WHERE q.status = 'pending'{exclude_sql}
),
ranked AS MATERIALIZED (
    SELECT id, podcast_id, priority, slot_created_at, slot_id,
           ROW_NUMBER() OVER (PARTITION BY podcast_id, priority
                              ORDER BY slot_created_at, slot_id) AS place,
           ROW_NUMBER() OVER (PARTITION BY podcast_id, priority
                              ORDER BY CASE WHEN feed_order = 'queued' THEN 0
                                            ELSE published_jd IS NULL END,
                                       CASE WHEN feed_order = 'oldest_first' THEN published_jd END ASC,
                                       CASE WHEN feed_order = 'newest_first' THEN published_jd END DESC,
                                       created_at, id) AS turn
    FROM claimable
),
ordered AS (
    SELECT r.id, r.priority, s.slot_created_at AS sort_created_at,
           s.slot_id AS sort_id, s.id AS slot_owner_id
    FROM ranked r
    JOIN ranked s ON s.podcast_id = r.podcast_id AND s.priority = r.priority AND s.place = r.turn
)
"""
_QUEUE_ORDERS_SQL = ",".join(f"'{o}'" for o in QUEUE_ORDERS)

# Same shape as `ordered` for the common case where no feed changes the order.
_QUEUED_ONLY_CTE = """
WITH ordered AS (
    SELECT q.id, q.priority, q.created_at AS sort_created_at, q.id AS sort_id,
           q.id AS slot_owner_id
    FROM auto_process_queue q
    JOIN podcasts p ON q.podcast_id = p.id{join_sql}
    WHERE q.status = 'pending'{exclude_sql}
)
"""

# Mirrors config.resolve_run_lane over one joined episodes row `e` (IS keeps a missing row at 0/1, never NULL)
# for rows with no lane of their own: a recut or a flagged episode is light;
# a pass-through feed is light unless the episode is forced to process (0).
_LANE_JOIN_SQL = "\nLEFT JOIN episodes e ON e.podcast_id = q.podcast_id AND e.episode_id = q.episode_id"
_LIGHT_ROW_SQL = (
    f"(e.reprocess_mode IS '{REPROCESS_MODE_RECUT}' OR e.passthrough_enabled IS 1 "
    "OR (COALESCE(p.passthrough_enabled, 0) != 0 AND e.passthrough_enabled IS NOT 0))"
)

_ORDERED_BY = "o.priority DESC, o.sort_created_at ASC, o.sort_id ASC"

# Bound on the row-level detail returned by get_queue_status.
_QUEUE_STATUS_ITEMS_LIMIT = 100

# Bound on the pending rows returned by get_pending_queued_episodes.
PENDING_QUEUE_LIMIT = 200
QUEUE_INSERT_CHUNK = 50
# A failed row older than this is past automatic retry; the maintenance tick deletes it.
FAILED_RETRY_WINDOW_HOURS = 48


def compute_queue_priority(feed_priority, published_at_iso, manual=False,
                            bulk=False, now=None, apply_fresh_boost=True):
    """Base feed priority plus boosts for fresh episodes, manual requests and bulk operations.

    ``manual`` is a single-episode user action (reprocess, JIT play); ``bulk`` is
    backlog work (Reprocess All, segment re-renders) that gets no boost by default,
    so it cannot starve manual requests or fresh releases.
    """
    boosts = resolve_queue_boosts()
    p = int(feed_priority or 0)
    if manual:
        p += boosts['queue_manual_boost']
    if bulk:
        p += boosts['queue_bulk_boost']
    if apply_fresh_boost and published_at_iso:
        try:
            published = datetime.fromisoformat(published_at_iso.replace('Z', '+00:00'))
            now = now or datetime.now(timezone.utc)
            if (now - published) <= timedelta(hours=FRESH_WINDOW_HOURS):
                p += boosts['queue_fresh_boost']
        except ValueError:
            pass
    return p


class QueueMixin:
    """Auto-process queue management methods."""

    def is_auto_process_enabled(self) -> bool:
        """Check if auto-process is enabled globally."""
        setting = self.get_setting('auto_process_enabled')
        return setting == 'true' if setting else True  # Default to enabled

    def is_auto_process_enabled_for_podcast(self, slug: str,
                                            podcast: dict | None = None) -> bool:
        """True when auto-process runs for this podcast under the global and per-feed settings."""
        return self.auto_process_block(slug, podcast) is None

    def auto_process_block(self, slug: str, podcast: dict | None = None) -> str | None:
        """Why auto-process is off for this podcast: 'direct', 'disabled' or 'dormant', None when it runs.

        podcast: an already-fetched row, avoiding a second get_podcast_row query."""
        global_enabled = self.is_auto_process_enabled()
        if podcast is None:
            podcast = self.get_podcast_row(slug)
        if not podcast:
            return None if global_enabled else AUTO_PROCESS_DISABLED
        if is_direct_feed(podcast):
            return AUTO_PROCESS_DIRECT
        override = podcast.get('auto_process_override')
        if override == 'true':
            return None
        if override == 'false' or not global_enabled:
            return AUTO_PROCESS_DISABLED
        return AUTO_PROCESS_DORMANT if self.is_feed_dormant(podcast) else None

    def is_feed_dormant(self, podcast: dict | None, days: int | None = None) -> bool:
        """True when dormancy is on and no client fetched this feed's served RSS within the
        threshold (days, else dormant_feed_days). A never-fetched feed counts from its creation."""
        if not has_upstream(podcast):
            return False
        days = resolve_dormant_feed_days(self) if days is None else days
        if days <= 0:
            return False
        anchor = podcast.get('last_feed_request_at') or podcast.get('created_at')
        if not anchor:
            return False
        cutoff = (utc_now() - timedelta(days=days)).strftime(ISO_FORMAT)
        return anchor < cutoff

    def get_auto_process_max_age_hours(self, podcast: dict) -> int:
        """Hours since publish within which a new episode is auto-queued."""
        hours = podcast.get('auto_process_max_age_hours_override')
        if hours is None:
            hours = self.get_setting_int('auto_process_max_age_hours',
                                         AUTO_PROCESS_MAX_AGE_HOURS_DEFAULT)
        lo, hi = AUTO_PROCESS_MAX_AGE_HOURS_BOUNDS
        return min(max(hours, lo), hi)

    def get_feed_add_backfill_count(self) -> int:
        """How many of a new feed's newest episodes are queued on its first refresh."""
        lo, hi = FEED_ADD_BACKFILL_COUNT_BOUNDS
        count = self.get_setting_int('feed_add_backfill_count', FEED_ADD_BACKFILL_COUNT_DEFAULT)
        return min(max(count, lo), hi)

    def queue_episode_for_processing(self, slug: str, episode_id: str,
                                      original_url: str, title: str = None,
                                      published_at: str = None,
                                      description: str = None,
                                      priority: int = 0) -> int | None:
        """Add an episode to the auto-process queue. Returns queue ID or None if already queued."""
        conn = self.get_connection()
        podcast = self.get_podcast_row(slug)
        if not podcast:
            logger.error(f"Cannot queue episode: podcast not found: {slug}")
            return None
        if is_direct_feed(podcast):
            return None

        try:
            cursor = conn.execute(
                """INSERT INTO auto_process_queue
                   (podcast_id, episode_id, original_url, title, published_at, description, priority)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(podcast_id, episode_id) DO NOTHING""",
                (podcast['id'], episode_id, original_url, title,
                 normalize_published_at(published_at), description, priority)
            )
            conn.commit()
            return cursor.lastrowid if cursor.rowcount > 0 else None
        except Exception as e:
            conn.rollback()
            logger.error(f"Failed to queue episode for processing: {e}")
            return None

    def queue_episodes_for_processing(
            self, slug: str, episodes: list[dict], podcast: dict | None = None,
    ) -> set[str]:
        """Queue a bounded batch and return the episode ids inserted."""
        if not episodes:
            return set()
        podcast = podcast or self.get_podcast_row(slug)
        if not podcast:
            logger.error(f"Cannot queue episodes: podcast not found: {slug}")
            return set()
        if is_direct_feed(podcast):
            return set()

        inserted = set()
        for start in range(0, len(episodes), QUEUE_INSERT_CHUNK):
            with self.transaction(immediate=True) as conn:
                for episode in episodes[start:start + QUEUE_INSERT_CHUNK]:
                    cursor = conn.execute(
                        """INSERT INTO auto_process_queue
                           (podcast_id, episode_id, original_url, title,
                            published_at, description, priority)
                           VALUES (?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(podcast_id, episode_id) DO NOTHING""",
                        (
                            podcast['id'], episode['episode_id'], episode['original_url'],
                            episode.get('title'), normalize_published_at(episode.get('published_at')),
                            episode.get('description'), episode.get('priority', 0),
                        ),
                    )
                    if cursor.rowcount:
                        inserted.add(episode['episode_id'])
        return inserted

    def upsert_episode_for_processing(self, slug: str, episode_id: str,
                                      original_url: str, title: str = None,
                                      published_at: str = None,
                                      description: str = None,
                                      priority: int = 0, *, expected_episode_pk=None,
                                      lane: str | None = None) -> int | None:
        """Add or reset an episode in the auto-process queue to 'pending'.

        Unlike queue_episode_for_processing (which skips already-queued rows), this
        reopens a completed or failed row and resets its attempts. A row already
        pending keeps its count, so a client polling a busy play request cannot
        restart the retry ladder. Used by bulk process/reprocess actions.

        A watcher can supply the row it probed to avoid queuing a deleted or replaced episode.
        ``lane`` names the lane that must claim the row (None decides at claim time) and replaces any earlier one.
        Returns the queue row ID or None on failure.
        """
        conn = self.get_connection()

        podcast = self.get_podcast_row(slug)
        if not podcast:
            logger.error(f"Cannot upsert episode for processing: podcast not found: {slug}")
            return None
        if is_direct_feed(podcast):
            return None

        podcast_id = podcast['id']

        try:
            cursor = conn.execute(
                """INSERT INTO auto_process_queue
                   (podcast_id, episode_id, original_url, title, published_at, description,
                    priority, status, attempts, error_message, lane)
                   SELECT ?, ?, ?, ?, ?, ?, ?, 'pending', 0, NULL, ?
                   WHERE ? IS NULL OR EXISTS (
                       SELECT 1 FROM episodes WHERE id = ? AND podcast_id = ? AND episode_id = ?
                         AND deletion_requested_at IS NULL)
                   ON CONFLICT(podcast_id, episode_id) DO UPDATE SET
                     status = 'pending',
                     attempts = CASE WHEN auto_process_queue.status = 'pending'
                                     THEN auto_process_queue.attempts ELSE 0 END,
                     -- A pending row's priority can only rise. Keeping the
                     -- old value guards boosts against background re-upserts;
                     -- taking MAX also lets a later JIT play or manual
                     -- reprocess climb past a bulk backlog instead of being
                     -- silently discarded (#625 follow-up).
                     priority = CASE WHEN auto_process_queue.status = 'pending'
                                     THEN MAX(auto_process_queue.priority, excluded.priority)
                                     ELSE excluded.priority END,
                     error_message = NULL,
                     original_url = excluded.original_url,
                     title = COALESCE(excluded.title, auto_process_queue.title),
                     published_at = COALESCE(excluded.published_at, auto_process_queue.published_at),
                     description = COALESCE(excluded.description, auto_process_queue.description),
                     lane = excluded.lane,
                     updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                   RETURNING id""",
                (podcast_id, episode_id, original_url, title, normalize_published_at(published_at),
                 description, priority, lane, expected_episode_pk, expected_episode_pk, podcast_id, episode_id)
            )
            row = cursor.fetchone()
            conn.commit()
            return row['id'] if row else None
        except Exception as e:
            conn.rollback()
            if expected_episode_pk is not None:
                raise
            logger.error(f"Failed to upsert episode for processing: {e}")
            return None

    def requeue_stranded_pending_episodes(self, slug: str, episodes: list[dict],
                                          reprocess_requested_at: str) -> dict:
        """Queue pending episodes that have no active queue row or run."""
        result = {'queued': [], 'skipped': []}
        if not episodes:
            return result

        with self.transaction(immediate=True) as conn:
            podcast = conn.execute(
                'SELECT id FROM podcasts WHERE slug = ?', (slug,)
            ).fetchone()
            if not podcast:
                return result

            episode_ids = [candidate['episode_id'] for candidate in episodes]
            placeholders = ','.join('?' for _ in episode_ids)
            rows = conn.execute(  # noqa: S608
                f"""SELECT e.episode_id, e.original_url, e.title, e.published_at, e.description,
                           EXISTS (SELECT 1 FROM processing_runs r
                                   WHERE r.podcast_id = e.podcast_id
                                     AND r.episode_id = e.episode_id
                                     AND r.state IN ('running', 'cancel_requested')) AS has_active_run,
                           q.status AS queue_status
                    FROM episodes e
                    LEFT JOIN auto_process_queue q
                      ON q.podcast_id = e.podcast_id AND q.episode_id = e.episode_id
                     AND q.status IN ('pending', 'processing')
                    WHERE e.podcast_id = ? AND e.status = 'pending'
                      AND e.episode_id IN ({placeholders})""",  # noqa: S608
                [podcast['id'], *episode_ids],
            ).fetchall()
            episodes_by_id = {row['episode_id']: row for row in rows}

            for candidate in episodes:
                episode_id = candidate['episode_id']
                episode = episodes_by_id.get(episode_id)
                if not episode:
                    result['skipped'].append({
                        'episodeId': episode_id, 'reason': 'Episode is no longer pending',
                    })
                    continue
                if episode['has_active_run']:
                    result['skipped'].append({
                        'episodeId': episode_id, 'reason': 'Already processing',
                    })
                    continue
                if episode['queue_status']:
                    reason = ('Already processing' if episode['queue_status'] == 'processing'
                              else 'Already queued')
                    result['skipped'].append({'episodeId': episode_id, 'reason': reason})
                    continue

                conn.execute(
                    f"""UPDATE episodes SET {EPISODE_FRESH_START_SET_SQL},
                       reprocess_mode = NULL, reprocess_requested_at = ?,
                       reprocess_source = NULL,
                       updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                       WHERE podcast_id = ? AND episode_id = ?""",  # noqa: S608
                    (reprocess_requested_at, podcast['id'], episode_id),
                )
                conn.execute(
                    """INSERT INTO auto_process_queue
                       (podcast_id, episode_id, original_url, title, published_at, description,
                        priority, status, attempts, error_message)
                       VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 0, NULL)
                       ON CONFLICT(podcast_id, episode_id) DO UPDATE SET
                         status = 'pending', attempts = 0, priority = excluded.priority,
                         error_message = NULL, original_url = excluded.original_url,
                         title = COALESCE(excluded.title, auto_process_queue.title),
                         published_at = COALESCE(excluded.published_at, auto_process_queue.published_at),
                         description = COALESCE(excluded.description, auto_process_queue.description),
                         updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')""",
                    (podcast['id'], episode_id, episode['original_url'], episode['title'],
                     normalize_published_at(episode['published_at']), episode['description'],
                     candidate['priority']),
                )
                result['queued'].append(episode_id)
        return result


    def _window_order_needed(self, global_order: str | None = None) -> bool:
        """Whether pending rows need sorting by publish date or reassigned queue slots."""
        if global_order is None:
            global_order = resolve_queue_order(None, self.get_setting('queue_order'))
        if global_order != 'queued':
            return True
        return self.get_connection().execute(
            """SELECT EXISTS (
                   SELECT 1 FROM auto_process_queue WHERE status = 'pending' AND slot_id IS NOT NULL)
               OR EXISTS (
                   SELECT 1 FROM podcasts p
                   WHERE p.queue_order IN ('oldest_first', 'newest_first')
                     AND EXISTS (SELECT 1 FROM auto_process_queue q
                                 WHERE q.podcast_id = p.id AND q.status = 'pending'))"""
        ).fetchone()[0] == 1

    def _dormant_exclusion(self) -> tuple[str, list]:
        """SQL and params leaving pending rows of dormant feeds unclaimed until the feed is fetched again.

        Mirrors auto_process_block: an explicit per-feed override and a user-requested reprocess still run."""
        days = resolve_dormant_feed_days(self)
        if days <= 0 or not self.is_auto_process_enabled():
            return '', []
        cutoff = (utc_now() - timedelta(days=days)).strftime(ISO_FORMAT)
        return (""" AND NOT (p.feed_type NOT IN ('local', 'recents')
                   AND p.auto_process_override IS NOT 'true'
                   AND COALESCE(p.last_feed_request_at, p.created_at) < ?
                   AND NOT EXISTS (SELECT 1 FROM episodes re
                                   WHERE re.podcast_id = q.podcast_id AND re.episode_id = q.episode_id
                                     AND re.reprocess_requested_at IS NOT NULL))""", [cutoff])

    def _claimable_filter(self, exclude_pairs=(), skip_dormant=False, lane=None) -> tuple[str, str, list]:
        """Join, WHERE tail and params selecting claimable pending rows; `lane` limits them to one lane."""
        exclude_sql = ""
        exclude_params = [value for pair in exclude_pairs for value in pair]
        if exclude_pairs:
            rows_sql = ",".join("(?,?)" for _ in exclude_pairs)
            exclude_sql = f" AND (p.slug, q.episode_id) NOT IN (VALUES {rows_sql})"
        join_sql = ''
        if lane == LANE_STREAM:
            exclude_sql += " AND q.lane = ?"
            exclude_params.append(LANE_STREAM)
        elif lane is not None:
            join_sql = _LANE_JOIN_SQL
            exclude_sql += f" AND q.lane IS NULL AND {'' if lane == LANE_LIGHT else 'NOT '}{_LIGHT_ROW_SQL}"
        if skip_dormant:
            dormant_sql, dormant_params = self._dormant_exclusion()
            exclude_sql += dormant_sql
            exclude_params += dormant_params
        return join_sql, exclude_sql, exclude_params

    def has_claimable_queued_episode(self, exclude_episodes=None, lane=None) -> bool:
        """Plain read: whether a claim in `lane` could find a row now. Stale answers are safe; the claim re-checks."""
        join_sql, exclude_sql, params = self._claimable_filter(list(exclude_episodes or []), True, lane)
        return self.get_connection().execute(
            "SELECT 1 FROM auto_process_queue q JOIN podcasts p ON q.podcast_id = p.id"  # noqa: S608
            f"{join_sql} WHERE q.status = 'pending'{exclude_sql} LIMIT 1", params,
        ).fetchone() is not None

    def _ordered_pending(self, exclude_pairs=(), skip_dormant=False,
                         lane=None) -> tuple[str, list]:
        """CTE text and params giving each claimable pending row its place in `ordered`; `lane` limits it to one lane."""
        global_order = resolve_queue_order(None, self.get_setting('queue_order'))
        join_sql, exclude_sql, exclude_params = self._claimable_filter(exclude_pairs, skip_dormant, lane)
        if not self._window_order_needed(global_order):
            # Every feed is 'queued': the legacy order, served by idx_queue_status_priority.
            return _QUEUED_ONLY_CTE.format(exclude_sql=exclude_sql, join_sql=join_sql), exclude_params  # noqa: S608
        cte = _ORDERED_PENDING_CTE.format(orders=_QUEUE_ORDERS_SQL, exclude_sql=exclude_sql, join_sql=join_sql)  # noqa: S608
        return cte, [global_order, *exclude_params]

    def get_pending_queued_episodes(self, limit: int = PENDING_QUEUE_LIMIT,
                                    offset: int = 0) -> list[dict]:
        """Pending queue rows in dequeue order, capped at `limit` from `offset`.

        Rows carry total_pending (the uncapped count) and the feed and episode
        processing-mode columns, so hold gating needs no per-row lookup.
        """
        cte, params = self._ordered_pending()
        cursor = self.get_connection().execute(
            f"""{cte}
               SELECT q.episode_id, q.title, q.priority, q.created_at,
                      p.slug as podcast_slug, p.title as podcast_title,
                      p.passthrough_enabled as feed_passthrough_enabled,
                      p.skip_ad_detection, p.skip_second_pass, p.detection_mode, p.chapters_mode,
                      e.passthrough_enabled as episode_passthrough_enabled,
                      e.reprocess_mode as episode_reprocess_mode,
                      q.lane as queue_lane,
                      COUNT(*) OVER () as total_pending
               FROM ordered o
               JOIN auto_process_queue q ON q.id = o.id
               JOIN podcasts p ON q.podcast_id = p.id
               LEFT JOIN episodes e
                      ON e.podcast_id = q.podcast_id AND e.episode_id = q.episode_id
               ORDER BY {_ORDERED_BY}
               LIMIT ? OFFSET ?""",  # noqa: S608
            [*params, limit, offset],
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_pending_queue_place(self, slug: str, episode_id: str) -> dict | None:
        """One pending row's priority, 1-based dequeue position and the pending total, or None."""
        cte, params = self._ordered_pending()
        row = self.get_connection().execute(
            f"""{cte}
               SELECT priority, position, total FROM (
                   SELECT q.episode_id, p.slug, q.priority,
                          ROW_NUMBER() OVER (ORDER BY {_ORDERED_BY}) AS position,
                          COUNT(*) OVER () AS total
                   FROM ordered o
                   JOIN auto_process_queue q ON q.id = o.id
                   JOIN podcasts p ON q.podcast_id = p.id
               ) WHERE slug = ? AND episode_id = ?""",  # noqa: S608
            [*params, slug, episode_id],
        ).fetchone()
        return dict(row) if row else None

    def set_queue_row_priority(self, slug: str, episode_id: str,
                               priority: int | None = None,
                               delta: int | None = None) -> int | None:
        """Set or nudge one pending row's priority; returns the stored value, or None without a pending row.

        Unlike the monotonic MAX() rule in upsert_episode_for_processing this can
        lower. A delta is applied in SQL so racing nudges on a stale read cannot
        cancel out. Re-enqueueing and restamp_pending_priorities still override it.
        """
        return self.set_queue_rows_priority([(slug, episode_id)], priority=priority, delta=delta)[(slug, episode_id)]

    def set_queue_rows_priority(self, pairs: list[tuple[str, str]], priority: int | None = None,
                                delta: int | None = None) -> dict[tuple[str, str], int | None]:
        """set_queue_row_priority for many (slug, episode_id) pairs in one transaction; None marks no pending row."""
        expr, value = ('?', priority) if delta is None else ('priority + ?', delta)
        stored: dict[tuple[str, str], int | None] = {}
        if not pairs:
            return stored
        with self.transaction(immediate=True) as conn:
            podcast_ids: dict[str, int] = {}
            for slugs in chunked(list(dict.fromkeys(slug for slug, _ in pairs))):
                placeholders = ', '.join('?' for _ in slugs)
                rows = conn.execute(
                    f"SELECT slug, id FROM podcasts WHERE slug IN ({placeholders})", slugs)  # noqa: S608
                podcast_ids.update({r['slug']: r['id'] for r in rows})
            for slug, episode_id in pairs:
                podcast_id = podcast_ids.get(slug)
                if podcast_id is None:
                    stored[(slug, episode_id)] = None
                    continue
                row = conn.execute(
                    f"""UPDATE auto_process_queue
                        SET priority = MAX(?, MIN(?, {expr})),
                            updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                        WHERE podcast_id = ? AND episode_id = ? AND status = 'pending'
                        RETURNING priority""",  # noqa: S608
                    (QUEUE_PRIORITY_MIN, QUEUE_PRIORITY_MAX, int(value), podcast_id, episode_id)).fetchone()
                stored[(slug, episode_id)] = row['priority'] if row else None
        return stored

    def count_pending_queued_episodes(self) -> int:
        """Uncapped pending-row count for the paginated queue view: the
        window-function total rides on the page's rows, which vanish past
        the last page."""
        conn = self.get_connection()
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM auto_process_queue WHERE status = 'pending'"
        ).fetchone()
        return row['n'] if row else 0

    def claim_next_queued_episode(self, exclude_episodes=None, lane=None) -> dict | None:
        """Claim the next eligible episode (of `lane`, or any) and consume its feed's first queue slot atomically."""
        with self.transaction(immediate=True) as conn:
            cte, params = self._ordered_pending(list(exclude_episodes or []), skip_dormant=True, lane=lane)
            row = conn.execute(
                f"""{cte}
                   SELECT q.*, p.slug as podcast_slug, p.title as podcast_title,
                          o.slot_owner_id, o.sort_created_at, o.sort_id
                   FROM ordered o
                   JOIN auto_process_queue q ON q.id = o.id
                   JOIN podcasts p ON q.podcast_id = p.id
                   ORDER BY {_ORDERED_BY}
                   LIMIT 1""",  # noqa: S608
                params,
            ).fetchone()
            if row is None:
                return None
            if row['slot_owner_id'] != row['id']:
                # Move the unused slot to its former owner so other feeds keep their turns.
                conn.execute(
                    "UPDATE auto_process_queue SET slot_created_at = ?, slot_id = ? WHERE id = ?",
                    (row['slot_created_at'] or row['created_at'],
                     row['slot_id'] if row['slot_id'] is not None else row['id'], row['slot_owner_id']),
                )
                conn.execute(
                    "UPDATE auto_process_queue SET slot_created_at = ?, slot_id = ? WHERE id = ?",
                    (row['sort_created_at'], row['sort_id'], row['id']),
                )
            conn.execute(
                """UPDATE auto_process_queue
                   SET status = 'processing',
                       updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                   WHERE id = ? AND status = 'pending'""",
                (row['id'],),
            )
            claimed = dict(row)
            for key in ('slot_owner_id', 'sort_created_at', 'sort_id'):
                claimed.pop(key)
            claimed['status'] = 'processing'
            return claimed

    def _update_queue_status(self, queue_id: int, status: str,
                             error_message: str = None,
                             expect_status: str = None) -> bool:
        """Write a queue row's status. Returns whether a row changed.

        Private: callers holding a claim use close_claimed_queue_row, whose
        ``expect_status`` guard keeps a mid-run requeue alive.
        """
        conn = self.get_connection()
        where = 'WHERE id = ?'
        tail = [queue_id]
        if expect_status is not None:
            where += ' AND status = ?'
            tail.append(expect_status)
        if error_message:
            cursor = conn.execute(
                f"""UPDATE auto_process_queue SET
                   status = ?,
                   error_message = ?,
                   attempts = attempts + 1,
                   updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                   {where}""",  # noqa: S608
                (status, redact_error(error_message), *tail)
            )
        else:
            cursor = conn.execute(
                f"""UPDATE auto_process_queue SET
                   status = ?,
                   updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                   {where}""",  # noqa: S608
                (status, *tail)
            )
        conn.commit()
        return cursor.rowcount > 0

    def close_claimed_queue_row(self, queue_id: int, status: str,
                                error_message: str = None) -> bool:
        """Report a drainer verdict on a row this claim still holds.

        Skipped when something re-queued the episode mid-run (degraded re-detect,
        low-ad-yield rerun), so that rerun survives. Returns whether a row changed.
        """
        return self._update_queue_status(queue_id, status, error_message,
                                         expect_status='processing')

    def reopen_claimed_queue_row_in(self, conn, slug: str, episode_id: str, *, clear_lane: bool = False) -> bool:
        """reopen_claimed_queue_row inside the caller's transaction; ``clear_lane`` also unbinds the lane."""
        return conn.execute(
            """UPDATE auto_process_queue
               SET status = 'pending',
                   lane = CASE WHEN ? THEN NULL ELSE lane END,
                   updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
               WHERE episode_id = ? AND status = 'processing'
                 AND podcast_id = (SELECT id FROM podcasts WHERE slug = ?)""",
            (int(clear_lane), episode_id, slug),
        ).rowcount > 0

    def reopen_claimed_queue_row(self, slug: str, episode_id: str) -> bool:
        """Put an episode's claimed ('processing') queue row back to pending.

        Keeps priority, created_at and attempts, so it returns to its old position.
        Returns False when no claimed row exists (run started outside the queue processor).
        """
        conn = self.get_connection()
        reopened = self.reopen_claimed_queue_row_in(conn, slug, episode_id)
        conn.commit()
        return reopened

    def queue_normal_run_in(self, conn, slug: str, episode_id: str, priority: int) -> None:
        """Queue the ordinary run for an episode in the caller's transaction: reopen its claimed row, else insert one."""
        if self.reopen_claimed_queue_row_in(conn, slug, episode_id, clear_lane=True):
            return
        conn.execute(
            "DELETE FROM auto_process_queue WHERE episode_id = ? AND status IN ('completed', 'failed') "
            "AND podcast_id = (SELECT id FROM podcasts WHERE slug = ?)", (episode_id, slug))
        episode = conn.execute(
            "SELECT e.original_url, e.title, e.published_at, e.description, e.podcast_id FROM episodes e "
            "WHERE e.podcast_id = (SELECT id FROM podcasts WHERE slug = ?) AND e.episode_id = ?",
            (slug, episode_id)).fetchone()
        if episode is None:
            return
        conn.execute(
            "INSERT INTO auto_process_queue (podcast_id, episode_id, original_url, title, published_at, "
            "description, priority) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(podcast_id, episode_id) DO UPDATE SET lane = NULL, "
            "priority = MAX(auto_process_queue.priority, excluded.priority), "
            "updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')",
            (episode['podcast_id'], episode_id, episode['original_url'] or '', episode['title'],
             normalize_published_at(episode['published_at']), episode['description'], priority))

    def get_queue_row_status(self, queue_id: int) -> str | None:
        """Current status of one queue row, or None when it is gone."""
        row = self.get_connection().execute(
            'SELECT status FROM auto_process_queue WHERE id = ?', (queue_id,)
        ).fetchone()
        return row['status'] if row else None

    def has_open_queue_row(self, slug: str, episode_id: str, lane: str | None = None) -> bool:
        """Whether the episode has a pending or claimed queue row (of ``lane``, when given)."""
        return self.get_connection().execute(
            "SELECT 1 FROM auto_process_queue q JOIN podcasts p ON q.podcast_id = p.id "
            "WHERE p.slug = ? AND q.episode_id = ? AND q.status IN ('pending', 'processing') "
            "AND (? IS NULL OR q.lane = ?) LIMIT 1",
            (slug, episode_id, lane, lane),
        ).fetchone() is not None

    def get_queue_row_lane(self, slug: str, episode_id: str) -> str | None:
        """The lane an episode's pending or claimed queue row is bound to, or None."""
        row = self.get_connection().execute(
            "SELECT q.lane FROM auto_process_queue q JOIN podcasts p ON q.podcast_id = p.id "
            "WHERE p.slug = ? AND q.episode_id = ? AND q.status IN ('pending', 'processing')",
            (slug, episode_id)).fetchone()
        return row['lane'] if row else None

    def release_unrunnable_stream_rows(self, all_feeds: bool, global_on: bool) -> int:
        """Turn queued stream rows no stream lane can run into ordinary rows and drop their never-started stream rows.

        ``all_feeds`` releases every queued row (no stream slot); otherwise only feeds whose override is off,
        or unset while the global switch is off. A running stream keeps its lane.
        """
        conn = self.get_connection()
        unrunnable = (
            "q.lane = 'stream' AND q.status = 'pending' "
            "AND NOT EXISTS (SELECT 1 FROM episodes e WHERE e.podcast_id = q.podcast_id "
            "AND e.episode_id = q.episode_id AND e.status = 'processing') "
            "AND (? OR EXISTS (SELECT 1 FROM podcasts p WHERE p.id = q.podcast_id "
            "AND (p.stream_jit_override = 0 OR (p.stream_jit_override IS NULL AND NOT ?))))")
        params = (int(all_feeds), int(global_on))
        # Read-only probe driven from the small pending set, so a no-op tick takes no write lock.
        if conn.execute(f"SELECT 1 FROM auto_process_queue q WHERE {unrunnable} LIMIT 1",  # noqa: S608
                        params).fetchone() is None:
            return 0
        with self.transaction(immediate=True) as conn:
            conn.execute(
                "DELETE FROM stream_runs WHERE state = 'fetching' AND output_seconds IS NULL "  # noqa: S608
                "AND EXISTS (SELECT 1 FROM auto_process_queue q "
                f"WHERE q.podcast_id = stream_runs.podcast_id AND q.episode_id = stream_runs.episode_id AND {unrunnable})",
                params)
            return conn.execute(
                "UPDATE auto_process_queue AS q SET lane = NULL, "  # noqa: S608
                f"updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE {unrunnable}", params).rowcount

    def close_queue_rows_for_episode_in(self, conn, slug: str, episode_id: str) -> int:
        """close_queue_rows_for_episode inside the caller's transaction."""
        return conn.execute(
            """UPDATE auto_process_queue
               SET status = 'completed',
                   updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
               WHERE podcast_id = (SELECT id FROM podcasts WHERE slug = ?)
                 AND episode_id = ?
                 AND status IN ('pending', 'processing', 'failed')""",
            (slug, episode_id)).rowcount

    def close_queue_rows_for_episode(self, slug: str, episode_id: str) -> int:
        """Mark any non-terminal queue rows for this episode as completed.

        Prevents a double trigger: a manual reprocess finishing while the
        background-enqueued row stays pending would make the queue processor re-run
        the episode. Safe on every successful finalize (no-op without a matching
        pending/processing/failed row). Returns rows touched.
        """
        conn = self.get_connection()
        try:
            rowcount = self.close_queue_rows_for_episode_in(conn, slug, episode_id)
            conn.commit()
            return rowcount
        except Exception:
            conn.rollback()
            raise

    def get_active_run_episodes(self) -> list[tuple[str, str]]:
        """(slug, episode_id) of every run still running or cancelling."""
        rows = self.get_connection().execute(
            """SELECT p.slug, r.episode_id
               FROM processing_runs r
               JOIN podcasts p ON p.id = r.podcast_id
               WHERE r.state IN ('running', 'cancel_requested')"""
        ).fetchall()
        return [(row['slug'], row['episode_id']) for row in rows]

    def close_all_queue_rows(self) -> int:
        """Mark pending and claimed queue rows completed; failed rows stay for the retry. Returns rows touched."""
        conn = self.get_connection()
        try:
            cursor = conn.execute(
                """UPDATE auto_process_queue
                   SET status = 'completed',
                       updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                   WHERE status IN ('pending', 'processing')"""
            )
            conn.commit()
            return cursor.rowcount
        except Exception:
            conn.rollback()
            raise

    def get_queue_counts(self) -> dict:
        """Auto-process queue row counts per status and in total."""
        cursor = self.get_connection().execute(
            """SELECT
               COUNT(*) FILTER (WHERE status = 'pending') as pending,
               COUNT(*) FILTER (WHERE status = 'processing') as processing,
               COUNT(*) FILTER (WHERE status = 'completed') as completed,
               COUNT(*) FILTER (WHERE status = 'failed') as failed,
               COUNT(*) as total
               FROM auto_process_queue"""
        )
        row = cursor.fetchone()
        return dict(row) if row else {'pending': 0, 'processing': 0, 'completed': 0, 'failed': 0, 'total': 0}

    def get_queue_status(self) -> dict:
        """Auto-process queue status summary, plus the pending/processing rows
        (with priority) driving the dequeue order (#625)."""
        result = self.get_queue_counts()
        cte, params = self._ordered_pending()
        items = self.get_connection().execute(
            f"""{cte}
               SELECT q.id, q.episode_id, q.status, q.priority, q.created_at,
                      p.slug as podcast_slug,
                      p.passthrough_enabled as feed_passthrough_enabled,
                      p.skip_ad_detection, p.skip_second_pass, p.detection_mode, p.chapters_mode,
                      e.passthrough_enabled as episode_passthrough_enabled,
                      e.reprocess_mode as episode_reprocess_mode,
                      q.lane as queue_lane
               FROM auto_process_queue q
               JOIN podcasts p ON q.podcast_id = p.id
               LEFT JOIN episodes e ON e.podcast_id = q.podcast_id AND e.episode_id = q.episode_id
               LEFT JOIN ordered o ON o.id = q.id
               WHERE q.status IN ('pending', 'processing')
               ORDER BY q.priority DESC, COALESCE(o.sort_created_at, q.slot_created_at, q.created_at) ASC,
                        COALESCE(o.sort_id, q.slot_id, q.id) ASC
               LIMIT ?""",  # noqa: S608
            [*params, _QUEUE_STATUS_ITEMS_LIMIT],
        ).fetchall()
        result['items'] = [dict(r) for r in items]
        return result

    def list_queue_rows(self, state: str, offset: int = 0, limit: int = 100) -> tuple[list[dict], int]:
        """One state's queue rows, paged, with the state's total.

        Pending and processing keep the get_queue_status order; failed and completed list newest update first.
        """
        conn = self.get_connection()
        total = conn.execute(
            "SELECT COUNT(*) AS n FROM auto_process_queue WHERE status = ?", (state,)).fetchone()['n']
        columns = """q.id, q.episode_id, q.status, q.priority, q.created_at, p.slug as podcast_slug,
                      q.attempts, q.error_message, q.updated_at,
                      p.passthrough_enabled as feed_passthrough_enabled,
                      p.skip_ad_detection, p.skip_second_pass, p.detection_mode, p.chapters_mode,
                      e.passthrough_enabled as episode_passthrough_enabled,
                      e.reprocess_mode as episode_reprocess_mode,
                      q.lane as queue_lane"""
        if state == 'processing':
            # The ordering CTE holds pending rows only, so a processing row sorts on its slot stamps.
            sql = f"""SELECT {columns}
               FROM auto_process_queue q
               JOIN podcasts p ON q.podcast_id = p.id
               LEFT JOIN episodes e ON e.podcast_id = q.podcast_id AND e.episode_id = q.episode_id
               WHERE q.status = ?
               ORDER BY q.priority DESC, COALESCE(q.slot_created_at, q.created_at) ASC,
                        COALESCE(q.slot_id, q.id) ASC
               LIMIT ? OFFSET ?"""  # noqa: S608
            args = [state, limit, offset]
        elif state == 'pending':
            cte, params = self._ordered_pending()
            sql = f"""{cte}
               SELECT {columns}
               FROM auto_process_queue q
               JOIN podcasts p ON q.podcast_id = p.id
               LEFT JOIN episodes e ON e.podcast_id = q.podcast_id AND e.episode_id = q.episode_id
               LEFT JOIN ordered o ON o.id = q.id
               WHERE q.status = ?
               ORDER BY q.priority DESC, COALESCE(o.sort_created_at, q.slot_created_at, q.created_at) ASC,
                        COALESCE(o.sort_id, q.slot_id, q.id) ASC
               LIMIT ? OFFSET ?"""  # noqa: S608
            args = [*params, state, limit, offset]
        else:
            sql = f"""SELECT {columns}
               FROM auto_process_queue q
               JOIN podcasts p ON q.podcast_id = p.id
               LEFT JOIN episodes e ON e.podcast_id = q.podcast_id AND e.episode_id = q.episode_id
               WHERE q.status = ?
               ORDER BY q.updated_at DESC, q.id DESC
               LIMIT ? OFFSET ?"""  # noqa: S608
            args = [state, limit, offset]
        return [dict(r) for r in conn.execute(sql, args).fetchall()], total

    def restamp_pending_priorities(self, podcast_id: int, feed_priority: int) -> int:
        """Re-stamp pending queue rows for a podcast after its feed priority changes.

        Approximation: recomputes each row with manual=False, so a manual boost
        already applied to a still-pending row is lost (a manual reprocess
        re-enqueues on its own). Returns rows touched.
        """
        conn = self.get_connection()
        apply_fresh_boost = self.get_setting_bool('process_new_episodes_first', True)
        rows = conn.execute(
            """SELECT id, published_at FROM auto_process_queue
               WHERE podcast_id = ? AND status = 'pending'""",
            (podcast_id,)
        ).fetchall()
        for row in rows:
            new_priority = compute_queue_priority(
                feed_priority, row['published_at'], manual=False,
                apply_fresh_boost=apply_fresh_boost)
            conn.execute(
                """UPDATE auto_process_queue SET priority = ?,
                   updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                   WHERE id = ?""",
                (new_priority, row['id'])
            )
        conn.commit()
        return len(rows)

    def clear_completed_queue_items(self, older_than_hours: int = 24) -> int:
        """Clear completed queue items older than specified hours. Returns count deleted."""
        conn = self.get_connection()
        cutoff = (utc_now() - timedelta(hours=older_than_hours)).strftime(ISO_FORMAT)
        cursor = conn.execute(
            """DELETE FROM auto_process_queue
               WHERE status = 'completed' AND updated_at < ?""",
            (cutoff,)
        )
        conn.commit()
        return cursor.rowcount

    def clear_expired_failed_queue_items(self, max_age_hours: int = FAILED_RETRY_WINDOW_HOURS) -> int:
        """Delete failed queue rows past the retry window; episodes are untouched. Returns count deleted."""
        conn = self.get_connection()
        cursor = conn.execute(
            """DELETE FROM auto_process_queue
               WHERE status = 'failed'
                 AND datetime(updated_at) <= datetime('now', '-' || ? || ' hours')""",
            (max_age_hours,)
        )
        conn.commit()
        return cursor.rowcount

    def clear_pending_queue_items(self) -> int:
        """Clear all pending items from the auto-process queue. Returns count deleted."""
        conn = self.get_connection()
        cursor = conn.execute(
            """DELETE FROM auto_process_queue WHERE status = 'pending'"""
        )
        conn.commit()
        return cursor.rowcount

    def reset_orphaned_queue_items(self, stuck_minutes: int = 35, max_attempts: int = 3,
                                   exclude_running=None) -> tuple[int, int]:
        """Reset queue items stuck in 'processing' for too long.

        Catches orphans left by a worker crash or kill. Items at max_attempts are
        marked 'failed'; others reset to 'pending' without incrementing attempts,
        since an orphan reset is not a failure (only _handle_processing_failure
        increments).

        Args:
            stuck_minutes: Minutes after which a 'processing' item counts as orphaned
            max_attempts: Retry limit before marking permanently failed
            exclude_running: (slug, episode_id) pairs holding a live processing slot.
                Age cannot tell a slow run from a crash, so these stay claimed.

        Returns (reset_count, failed_count).
        """
        conn = self.get_connection()

        # json_each keeps the exclusion a bound parameter instead of a
        # placeholder list built into the SQL text.
        live_keys = json.dumps(
            [f"{slug}:{episode_id}" for slug, episode_id in (exclude_running or ())])
        params = (max_attempts, f'-{stuck_minutes}', live_keys)

        # First: Mark items that exceeded max attempts as permanently failed
        cursor = conn.execute(
            """UPDATE auto_process_queue
               SET status = 'failed',
                   updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
                   error_message = 'Exceeded max retry attempts'
               WHERE status = 'processing'
               AND attempts >= ?
               AND datetime(updated_at) < datetime('now', ? || ' minutes')
               AND COALESCE((SELECT p.slug FROM podcasts p WHERE p.id = podcast_id), '')
                   || ':' || episode_id NOT IN (SELECT value FROM json_each(?))
               RETURNING id, episode_id""",
            params
        )
        failed_items = cursor.fetchall()

        # Second: Reset items under max attempts, NO attempt increment (orphan != failure)
        cursor = conn.execute(
            """UPDATE auto_process_queue
               SET status = 'pending',
                   updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
                   error_message = 'Reset after worker crash (no attempt penalty)'
               WHERE status = 'processing'
               AND attempts < ?
               AND datetime(updated_at) < datetime('now', ? || ' minutes')
               AND COALESCE((SELECT p.slug FROM podcasts p WHERE p.id = podcast_id), '')
                   || ':' || episode_id NOT IN (SELECT value FROM json_each(?))
               RETURNING id, episode_id""",
            params
        )
        reset_items = cursor.fetchall()
        conn.commit()

        for row in failed_items:
            logger.warning(f"Queue item exceeded max attempts, marking failed: id={row['id']}, episode_id={row['episode_id']}")
        for row in reset_items:
            logger.info(f"Reset orphaned queue item (no attempt penalty): id={row['id']}, episode_id={row['episode_id']}")

        return len(reset_items), len(failed_items)

    def reset_failed_queue_items(self, max_retries: int = 4,
                                 max_age_hours: int = FAILED_RETRY_WINDOW_HOURS,
                                 *, force: bool = False) -> int:
        """Reset failed queue items eligible for automatic retry with backoff.

        Default max_retries=4 gives initial + 3 retries, 5m/15m/30m apart. Resets only
        episodes with status 'failed' or 'streamed' (a preview whose normal run failed), not
        'permanently_failed', retry_count < max_retries and a failure within max_age_hours.
        force=True ignores the backoff and the window and keeps only the retry limit.
        """
        conn = self.get_connection()
        cursor = conn.execute(
            """UPDATE auto_process_queue
               SET status = 'pending',
                   updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
               WHERE id IN (
                   SELECT q.id
                   FROM auto_process_queue q
                   JOIN episodes e ON q.podcast_id = e.podcast_id
                                    AND q.episode_id = e.episode_id
                   WHERE q.status = 'failed'
                     AND e.status IN ('failed', 'streamed')
                     AND e.retry_count < ?
                     AND (? OR (
                         datetime(q.updated_at) > datetime('now', '-' || ? || ' hours')
                         AND datetime(q.updated_at) < datetime('now',
                             CASE
                                 WHEN q.attempts <= 1 THEN '-5 minutes'
                                 WHEN q.attempts = 2 THEN '-15 minutes'
                                 WHEN q.attempts = 3 THEN '-30 minutes'
                                 ELSE '-60 minutes'
                             END
                         )
                     ))
               )
               RETURNING id, episode_id""",
            (max_retries, int(force), max_age_hours)
        )
        reset_items = cursor.fetchall()
        conn.commit()
        for row in reset_items:
            logger.info(f"Reset failed queue item for retry: id={row['id']}, episode_id={row['episode_id']}")
        return len(reset_items)

    # Pending recuts: review decisions recorded but not yet cut into audio.

    def mark_episode_pending_recut(self, slug: str, episode_id: str) -> None:
        """Stamp an episode as having unapplied review decisions.

        Idempotent, first-write-wins, so several edits still recut once. Mid-run the
        stamp is bumped to now instead, so the run's completion (which clears only
        stamps older than its start) cannot swallow a decision its cuts never saw.
        While a chapters claim is held the stamp moves strictly past the stored one,
        so a chapters-only rebuild, which clears only the stamp it read, leaves it.
        """
        now = utc_now_iso()
        conn = self.get_connection()
        conn.execute(
            """UPDATE episodes
               SET pending_recut_at = CASE
                   WHEN status = 'processing' THEN ?
                   WHEN chapters_regen_started_at IS NOT NULL THEN
                       CASE WHEN pending_recut_at >= ?
                            THEN strftime('%Y-%m-%dT%H:%M:%SZ', pending_recut_at, '+1 second')
                            ELSE ? END
                   ELSE COALESCE(pending_recut_at, ?) END
               WHERE episode_id = ?
                 AND podcast_id = (SELECT id FROM podcasts WHERE slug = ?)""",
            (now, now, now, now, episode_id, slug)
        )
        conn.commit()

    def clear_episode_pending_recut(self, slug: str, episode_id: str,
                                    before: str | None = None,
                                    chapters_claim: str | None = None) -> None:
        """Drop the stamp once a recut has applied the decisions.

        `before` clears only a stamp at or before that time, so a decision recorded
        after a run started survives. `chapters_claim` (a chapters-only rebuild's
        claim_chapters_regen stamp) clears only while that claim is still held and the
        episode is processed, so a run started during the rebuild keeps the stamp.
        """
        conn = self.get_connection()
        conn.execute(
            """UPDATE episodes SET pending_recut_at = NULL
               WHERE episode_id = ?
                 AND podcast_id = (SELECT id FROM podcasts WHERE slug = ?)
                 AND (? IS NULL OR pending_recut_at <= ?)
                 AND (? IS NULL OR (chapters_regen_started_at = ?
                                    AND status = 'processed'))""",
            (episode_id, slug, before, before, chapters_claim, chapters_claim)
        )
        conn.commit()

    def get_episodes_pending_recut(self, limit: int = 1000,
                                   slug: str | None = None) -> list[dict]:
        """Episodes with unapplied review decisions, oldest stamp first.

        `slug` scopes the result to one feed.
        """
        conn = self.get_connection()
        # has_segments/has_transcript/has_markers cheaply mirror the recut preconditions
        # with string tests (polled endpoint, segments run to hundreds of KB): segments
        # must be a non-empty list, markers only present ('[]' recuts fine).
        # has_queue_row separates an episode with a run coming from one left 'pending'
        # by a cleared queue.
        cursor = conn.execute(
            f"""SELECT e.episode_id, e.title, e.status, e.original_url,
                      e.pending_recut_at, p.slug AS podcast_slug,
                      p.title AS podcast_title,
                      d.original_segments_json IS NOT NULL
                          AND d.original_segments_json != '[]' AS has_segments,
                      {HAS_TRANSCRIPT_SQL.format(a='d')} AS has_transcript,
                      d.ad_markers_json IS NOT NULL AS has_markers,
                      EXISTS (SELECT 1 FROM auto_process_queue q
                              WHERE q.podcast_id = e.podcast_id
                                AND q.episode_id = e.episode_id
                                AND q.status IN ('pending', 'processing'))
                          AS has_queue_row
               FROM episodes e
               JOIN podcasts p ON e.podcast_id = p.id
               LEFT JOIN episode_details d ON d.episode_id = e.id
               WHERE e.pending_recut_at IS NOT NULL
                 AND (? IS NULL OR p.slug = ?)
               ORDER BY e.pending_recut_at ASC
               LIMIT ?""",  # noqa: S608
            (slug, slug, limit)
        )
        return [dict(row) for row in cursor.fetchall()]

    # Deferred-episode lifecycle: offline queue (#482), rate-limit hold (#696)

    @staticmethod
    def _deferred_service_clause(service, col):
        """WHERE fragment and params selecting one deferred_service, or every
        service when None. NULL reads as DEFER_SERVICE_LLM."""
        if service is not None:
            return f"AND COALESCE({col}, '{DEFER_SERVICE_LLM}') = ?", [service]
        return "", []

    def get_deferred_episodes(self, service: str | None = None) -> list[dict]:
        """Deferred episodes, oldest deferral first; `service` narrows to one owner."""
        clause, params = self._deferred_service_clause(service, 'e.deferred_service')
        conn = self.get_connection()
        cursor = conn.execute(
            f"""SELECT e.*, p.slug AS podcast_slug, p.title AS podcast_title
                FROM episodes e
                JOIN podcasts p ON e.podcast_id = p.id
                WHERE e.status = 'deferred'
                  {clause}
                ORDER BY e.deferred_at ASC""",  # noqa: S608
            params
        )
        return [dict(row) for row in cursor.fetchall()]

    def count_deferred_episodes(self, service: str | None = None) -> int:
        """Number of deferred episodes; filters as get_deferred_episodes."""
        clause, params = self._deferred_service_clause(service, 'deferred_service')
        conn = self.get_connection()
        row = conn.execute(
            f"""SELECT COUNT(*) AS n FROM episodes
                WHERE status = 'deferred'
                  {clause}""",  # noqa: S608
            params
        ).fetchone()
        return row['n'] if row else 0

    def expire_deferred_episodes(self, ttl_hours: int) -> list[dict]:
        """Fail deferred episodes whose TTL has run out.

        Marked permanently_failed (a plain 'failed' would be resurrected by the
        reset_failed_queue_items retry ladder), and the matching queue row is closed
        too. Returns the expired rows for failure webhooks.
        """
        conn = self.get_connection()
        rows = conn.execute(
            """SELECT e.id, e.podcast_id, e.episode_id, e.title, e.error_message,
                      p.slug AS podcast_slug, p.title AS podcast_title
               FROM episodes e
               JOIN podcasts p ON e.podcast_id = p.id
               WHERE e.status = 'deferred'
                 AND datetime(e.deferred_at) < datetime('now', '-' || ? || ' hours')""",
            (ttl_hours,)
        ).fetchall()
        expired = []
        for row in rows:
            row = dict(row)
            message = redact_error(f"Offline queue TTL expired after {ttl_hours} hours: "
                                   f"{row['error_message'] or 'service unreachable'}")
            row['error_message'] = message
            cursor = conn.execute(
                """UPDATE episodes
                   SET status = 'permanently_failed',
                       error_message = ?,
                       deferred_at = NULL,
                       deferred_service = NULL,
                       updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                   WHERE id = ? AND status = 'deferred'""",
                (message, row['id'])
            )
            if cursor.rowcount != 1:
                # Lost a race with a concurrent user action (e.g. a manual
                # reprocess flipped it to pending between the SELECT and this
                # UPDATE); its fresh queue row must not be failed either.
                continue
            conn.execute(
                """UPDATE auto_process_queue
                   SET status = 'failed',
                       error_message = ?,
                       updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                   WHERE podcast_id = ? AND episode_id = ?
                     AND status != 'completed'""",
                (message, row['podcast_id'], row['episode_id'])
            )
            logger.warning(
                "Offline queue TTL expired for %s:%s after %dh; marking permanently_failed",
                row['podcast_slug'], row['episode_id'], ttl_hours,
            )
            expired.append(row)
        conn.commit()
        return expired

    def requeue_deferred_episodes(
            self, services: set[str], episode_ids: set[int] | None = None) -> int:
        """Requeue matching deferred episodes while preserving their TTL."""
        requeued = 0
        for episode in self.get_deferred_episodes():
            if episode_ids is not None and episode['id'] not in episode_ids:
                continue
            service = episode.get('deferred_service') or DEFER_SERVICE_LLM
            if service not in services:
                continue
            slug = episode['podcast_slug']
            if not (episode.get('reprocess_requested_at')
                    or self.is_auto_process_enabled_for_podcast(slug)):
                continue
            self.upsert_episode_for_processing(
                slug, episode['episode_id'], episode['original_url'],
                title=episode.get('title'),
                published_at=episode.get('published_at'),
                description=episode.get('description'),
            )
            self.upsert_episode(
                slug, episode['episode_id'],
                status='pending', error_message=None,
            )
            logger.info(
                "%s released, re-queued %s:%s",
                service, slug, episode['episode_id'],
            )
            requeued += 1
        return requeued
