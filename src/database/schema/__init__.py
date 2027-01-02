"""Schema initialization and migration mixin for MinusPod database."""
import fcntl
import sqlite3
import logging
import json
import os
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from database.episodes import normalize_published_at
from database.youtube import arm_done_rechecks
from utils.text import is_timezone_drift, normalize_title_for_match
from utils.time import parse_iso_utc, utc_now, utc_now_iso
from youtube.urls import thumbnail_url
from utils.db_backup import snapshot_database

logger = logging.getLogger(__name__)

# Rows read per page by the duplicate-marker collapse, so a large library does
# not land in memory at once inside the startup schema lock.
_COLLAPSE_BATCH_ROWS = 500
# Bump to rerun the variant re-encode repair on every database.
_VARIANT_REENCODE_REVISION = '2'


def _unwrap_encoded_list(raw):
    """JSON text of the list buried under extra string encodings, or None when raw is not such a value."""
    value, wrapped = raw, False
    while isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
        wrapped = isinstance(value, str) or wrapped
    return json.dumps(value) if wrapped and isinstance(value, list) else None


_OLD_FINGERPRINT_SENTENCE = (
    "fingerprint spans are projected lengths, so prefer the transcript's precise edges.")
_NEW_FINGERPRINT_SENTENCE = (
    "fingerprint spans are measured audio matches, but the transcript's precise "
    "edges are still preferred where they extend the span.")

_SEARCH_CHANGE_TRIGGER_NAMES = (
    'search_change_podcasts_insert', 'search_change_podcasts_delete',
    'search_change_podcasts_update', 'search_change_episodes_insert',
    'search_change_episodes_delete', 'search_change_episodes_update',
    'search_change_details_insert', 'search_change_details_delete',
    'search_change_details_update', 'search_change_patterns_insert',
    'search_change_patterns_delete', 'search_change_patterns_update',
    'search_change_sponsors_insert', 'search_change_sponsors_delete',
    'search_change_sponsors_update',
)
_SEARCH_CHANGE_TRIGGER_MARKER = 'search_change_triggers_v1'

# The hold reason inside the snippet _file_corroborated_hold_approvals writes.
_AUTO_FILED_REASON_RE = re.compile(r'\s*corroborated (\S+) hold')


# SQL DDL constants live in tables.py - re-exported for backward compat
from database.schema.tables import (
    CLIENT_IDENTITY_INDEX_SQL, COMMUNITY_ACTIVITY_INDEX_SQL, COMMUNITY_OUTBOX_INDEX_SQL, DOWNLOAD_INDEX_SQL, LISTENING_INDEX_SQL, LISTENING_TOTALS_TRIGGERS, PATTERN_CUT_LOG_INDEX_SQL, STREAM_LISTENERS_INDEX_SQL, STREAM_RUNS_INDEX_SQL, EPISODE_FEED_DETAILS_TRIGGERS, EPISODE_MARKER_REFS_INDEX_SQL,
    EPISODE_DETECTION_MARKERS_TRIGGERS, EPISODE_MARKER_REFS_TRIGGERS,
    EPISODE_SNAP_STATS_TRIGGERS,
    CLEANUP_PATTERN_INDEX, CLEANUP_PENDING_ACTIVE_INDEX, CLEANUP_STATUS_INDEX,
    FINGERPRINT_MATCH_INDEXES, PATTERN_CLEANUP_INDEXES, SCHEMA_SQL, SPONSOR_CLEANUP_INDEXES, TABLE_DDL,
)
from database.sponsorblock_backfill import sponsorblock_backfill_candidates
from database.fingerprint_cleanup import delete_matches_for_missing_episodes
from database.fingerprint_matches import BACKFILL_GATE, OUT_OF_SCOPE_LOG_CAP
from database.schema.deferred import DeferredUpgradeMixin
from utils.platform_hosts import platform_for_urls
from database.ad_scope import AD_SCOPE_VERSION_SQL, PLATFORM_SCOPE_GATE, SPONSORBLOCK_SOURCE_GATE, seed_ad_scope_tables_once
from database.patterns import PATTERN_CATALOG_VERSION_SQL, _parse_bounds
from database.podcasts import normalize_network_id
from database.community_stats import COMMUNITY_ACTIVITY_GATE

from database.settings import ENABLE_AD_REVIEW_GATE, FEED_AUTH_DEFAULT_GATE, HOLD_FOR_REVIEW_UPGRADE_MARKER, migration_recorded as _migration_done, registry_default
from database.search import (
    SEARCH_CHANGE_JOURNAL_DDL,
    SEARCH_CHANGE_TRIGGERS_SQL,
    SEARCH_INDEX_DDL,
)
from brand_matchers import find_foreign_sponsors, declared_sponsor_names_lower
from pattern_cleanup_hash import review_hash
from config import (
    CORRECTION_ORIGIN_AUTO_PASS2, CORRECTION_ORIGIN_USER, HOLD_REASON_DIFFERENTIAL_UNCORROBORATED,
    PASS2_AUTOAPPROVE_SNIPPET_PREFIX, count_pending_review, env_backed_value_set,
    RSS_REFRESH_MINUTES_DEFAULT, RSS_REFRESH_MINUTES_MAX, RSS_REFRESH_MINUTES_MIN,
    SEGMENT_CATEGORIES, SEGMENT_ACTIONS, resolve_segment_category_actions_map,
    inserted_ad_row_for_legacy_switch, coerce_bool_setting, resolve_segment_override_actions_map,
)
from utils.markers import EDGE_TOLERANCE, collapse_duplicate_markers
from utils.text import extract_text_in_range

# The episodes status CHECK, tolerant of whitespace; group 1 ends at the last listed status.
_STATUS_CHECK_RE = re.compile(r"(CHECK\s*\(\s*\"?status\"?\s+IN\s*\([^)]*?'deferred')(\s*\))", re.I)

# 2.63.2-2.67.0 snippets named the differential hold by its short form.
_LEGACY_SNIPPET_REASONS = {'differential': HOLD_REASON_DIFFERENTIAL_UNCORROBORATED}


@contextmanager
def _migration_file_lock(data_dir):
    """Cross-process serializing lock for schema migrations.

    Both gunicorn workers race the schema init path. The work is idempotent, but
    each would log its own "Migration: Created X" line and double write contention.
    The second worker blocks until the first releases, then short-circuits each
    already-stamped gate.
    """
    lock_path = os.path.join(str(data_dir), '.migration.lock')
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


_SPLIT_CHAIN_WINDOW_S = 60


# Chapter prompt shipped through 2.103.3, kept to recognise a saved copy of it.
_CHAPTER_PROMPT_THROUGH_2_103_3 = """Analyze this podcast transcript segment and identify {num_splits} major topic changes.

The segment runs from {segment_start} to {segment_end}.

For each topic change, provide the timestamp (from the [MM:SS] markers) and a short title (3-7 words).

OUTPUT FORMAT:
Return ONLY topic lines, one per line. No introduction, no explanation, no numbering.
Each line must be exactly: MM:SS Topic Title Here

Example:
05:30 Discussion of AI Trends
12:45 New Product Announcements

Only include clear topic transitions, not minor tangents. Skip the very beginning since that's already a chapter.{continuation_block}{description_block}{hints_block}

Transcript:
{transcript}"""


# Data columns of each old listening table that carry over unchanged, in table order.
_LISTENING_COPY_COLUMNS = {
    'listening_progress': 'podcast_id, episode_id, position_seconds, duration_seconds, played, '
                          'processed_version, changed_at, device_id, seq, deleted',
    'listening_up_next': 'position, podcast_id, episode_id',
    'listening_up_next_state': 'changed_at, device_id, seq',
    'listening_statistics': 'device_id, day, slug, listened, saved_by_speed, saved_by_trimming, skipped, '
                            'saved_by_ad_cuts, seq',
    'listening_items': 'kind, id, value, changed_at, device_id, seq',
}


class SchemaMixin(DeferredUpgradeMixin):
    """Schema initialization and migration methods."""

    @staticmethod
    def _table_exists(conn, name: str) -> bool:
        """True iff a table or view named `name` is registered in sqlite_master."""
        cursor = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name = ?",
            (name,),
        )
        return cursor.fetchone() is not None

    @staticmethod
    def _drop_search_change_triggers(conn) -> None:
        for name in _SEARCH_CHANGE_TRIGGER_NAMES:
            conn.execute(f'DROP TRIGGER IF EXISTS {name}')

    @staticmethod
    def _execute_search_change_trigger_ddl(conn, replace: bool) -> None:
        statements = [
            part.strip() + 'END;'
            for part in SEARCH_CHANGE_TRIGGERS_SQL.split('END;')
            if part.strip()
        ]
        if len(statements) != len(_SEARCH_CHANGE_TRIGGER_NAMES):
            raise RuntimeError('Invalid search change trigger definitions')
        if replace:
            SchemaMixin._drop_search_change_triggers(conn)
        for statement in statements:
            conn.execute(statement)

    def _init_schema(self):
        """Initialize database schema with cross-worker serialization + retry.

        The fcntl lock serializes the second gunicorn worker; the retry loop covers
        contention from processes (manual sqlite3 sessions, scripts) that bypass it.
        """
        with _migration_file_lock(self.data_dir):
            max_retries = 5
            base_delay = 0.5  # seconds

            for attempt in range(max_retries):
                try:
                    self._init_schema_inner()
                    return
                except sqlite3.OperationalError as e:
                    if "database is locked" in str(e) and attempt < max_retries - 1:
                        delay = base_delay * (2 ** attempt)  # Exponential backoff
                        logger.warning(
                            f"Database locked during schema init, retrying in {delay:.1f}s "
                            f"(attempt {attempt + 1}/{max_retries})"
                        )
                        time.sleep(delay)
                    else:
                        raise

    def _init_schema_inner(self):
        """Initialize database schema (inner method called with retry wrapper)."""
        conn = self.get_connection()

        # Check if database already has tables (existing database)
        cursor = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='podcasts'"
        )
        is_existing_db = cursor.fetchone() is not None
        self._fresh_schema = not is_existing_db

        if is_existing_db:
            # For existing databases, only create new tables and run migrations
            # Don't run full SCHEMA_SQL as indexes may reference columns that don't exist yet
            logger.debug(f"Existing database found at {self.db_path}, running migrations...")
            self._create_new_tables_only(conn)
            self._run_schema_migrations()
        else:
            # Fresh database - run full schema
            conn.executescript(SCHEMA_SQL)
            conn.commit()
            logger.info(f"Database schema initialized at {self.db_path}")
            # Still run migrations to ensure all columns exist
            self._run_schema_migrations()
        # After migrations (they may drop triggers); legacy databases can lack episode_details.
        installed = {row['name'] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'trigger' AND tbl_name = 'episode_details'")}
        missing = [ddl for name, ddl in {**EPISODE_FEED_DETAILS_TRIGGERS,
                                         **EPISODE_SNAP_STATS_TRIGGERS,
                                         **EPISODE_DETECTION_MARKERS_TRIGGERS,
                                         **EPISODE_MARKER_REFS_TRIGGERS}.items()
                   if name not in installed and self._table_exists(conn, 'episode_details')]
        for statement in missing:
            conn.execute(statement)
        if (self._table_exists(conn, 'listening_totals')
                and self._table_exists(conn, 'listening_items')
                and self._table_exists(conn, 'listening_statistics')
                and self._table_exists(conn, 'listening_sessions')):
            listening_installed = {row['name'] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' "
                "AND tbl_name IN ('listening_items', 'listening_statistics', 'listening_sessions')")}
            missing_listening = [ddl for name, ddl in LISTENING_TOTALS_TRIGGERS.items()
                                 if name not in listening_installed]
            for statement in missing_listening:
                conn.execute(statement)
            unseeded = conn.execute(
                "SELECT 1 FROM (SELECT profile_id FROM listening_items UNION SELECT profile_id FROM listening_statistics "
                "UNION SELECT profile_id FROM listening_sessions) u "
                "WHERE NOT EXISTS (SELECT 1 FROM listening_totals t WHERE t.profile_id = u.profile_id) LIMIT 1"
            ).fetchone() is not None
            if missing_listening or unseeded:
                conn.execute(
                    "INSERT OR REPLACE INTO listening_totals (profile_id, live_items, live_bytes, total_items, stats_rows, "
                    "session_rows, counters_closed, stats_version) SELECT p.id, "
                    "(SELECT COUNT(value) FROM listening_items WHERE profile_id = p.id), "
                    "(SELECT COALESCE(SUM(length(CAST(value AS BLOB))), 0) FROM listening_items WHERE profile_id = p.id), "
                    "(SELECT COUNT(*) FROM listening_items WHERE profile_id = p.id), "
                    "(SELECT COUNT(*) FROM listening_statistics WHERE profile_id = p.id), "
                    "(SELECT COUNT(*) FROM listening_sessions WHERE profile_id = p.id), "
                    "COALESCE((SELECT counters_closed FROM listening_totals WHERE profile_id = p.id), 0), "
                    "COALESCE((SELECT stats_version FROM listening_totals WHERE profile_id = p.id), 0) FROM profiles p "
                    "WHERE EXISTS (SELECT 1 FROM listening_items WHERE profile_id = p.id) "
                    "OR EXISTS (SELECT 1 FROM listening_statistics WHERE profile_id = p.id) "
                    "OR EXISTS (SELECT 1 FROM listening_sessions WHERE profile_id = p.id) "
                    "OR EXISTS (SELECT 1 FROM listening_totals WHERE profile_id = p.id)")
        for statement in PATTERN_CATALOG_VERSION_SQL + AD_SCOPE_VERSION_SQL:
            conn.execute(statement)
        seed_ad_scope_tables_once(conn)
        self._backfill_platform_from_urls(conn)
        conn.commit()

    # Tables created on existing databases that pre-date them, using the current-shape
    # DDL from tables.py (TABLE_DDL), so later column ALTERs are no-ops for them. The
    # ALTER migrations in _run_schema_migrations bring older-build tables to the same
    # shape. addressing_log is the sentinel for the boot log; newer tables go after it.
    _MIGRATION_CREATED_TABLES = (
        'ad_patterns',
        'audio_cue_templates',
        'audio_fingerprints',
        'audio_fingerprint_matches',
        'pattern_corrections',
        'known_sponsors',
        'sponsor_normalizations',
        'processing_history',
        'model_pricing',
        'token_usage',
        'ad_reviewer_log',
        'podping_hosts',
        'llm_call_usage',
        'systemone_call_diagnostics',
        'addressing_log',
        'processing_runs',
        'upload_reservations',
        'feed_subscriber_keys',
        'api_tokens',
        'profiles',
        'device_tokens',
        'pairing_codes',
        'client_processing_requests',
        'client_events',
        'profile_follows',
        'client_feed_additions',
        'episode_downloads',
        'ip_geo_cache',
        'provider_spend_reservations',
        'failover_events',
        'pattern_cleanup_runs',
        'pattern_cleanup_suggestions',
        'pattern_cleanup_checks',
        'pattern_cleanup_deleted_actions',
        'sponsor_cleanup_suggestions',
        'episode_feed_details',
        'episode_snap_stats',
        'episode_detection_markers',
        'episode_marker_refs',
        'deferred_upgrade_steps',
        'ad_scope_networks',
        'ad_scope_platforms',
        'community_pattern_snapshots',
        'community_outbox',
        'pattern_cut_log',
        'community_activity',
        'community_sponsors',
        'gpodder_pushed',
        'abs_podcasts',
        'abs_pushed',
        'abs_pending_trims',
        'listening_progress',
        'listening_up_next',
        'listening_up_next_state',
        'listening_statistics',
        'listening_items',
        'listening_totals',
        'listening_sessions',
        'listening_session_parts',
        'listening_rollups',
        'listening_rolled_ids',
        'listening_wraps',
        'stream_listeners',
        'stream_runs',
    )

    def _create_new_tables_only(self, conn):
        """Create new tables for existing databases without running indexes."""
        # Sentinel: addressing_log marks the original batch of tables; if it
        # exists, skip the boot "Created new tables..." log about that batch.
        sentinel_existed = self._table_exists(conn, 'addressing_log')
        for table in self._MIGRATION_CREATED_TABLES:
            conn.execute(TABLE_DDL[table])
        conn.execute(EPISODE_MARKER_REFS_INDEX_SQL)
        conn.execute(COMMUNITY_OUTBOX_INDEX_SQL)
        # Old-shape listening tables get their indexes from the per-profile rebuild.
        listening_indexes = () if self._listening_is_old_shape(conn) else LISTENING_INDEX_SQL
        for statement in CLIENT_IDENTITY_INDEX_SQL + listening_indexes + PATTERN_CUT_LOG_INDEX_SQL + COMMUNITY_ACTIVITY_INDEX_SQL + STREAM_LISTENERS_INDEX_SQL + STREAM_RUNS_INDEX_SQL:
            conn.execute(statement)

        # Create indexes for processing_history
        conn.execute("CREATE INDEX IF NOT EXISTS idx_history_processed_at ON processing_history(processed_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_history_podcast_episode ON processing_history(podcast_id, episode_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_history_podcast_episode_status ON processing_history(podcast_id, episode_id, status)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_history_episode_podcast ON processing_history(episode_id, podcast_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_history_status ON processing_history(status)")

        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ad_reviewer_log_episode "
            "ON ad_reviewer_log(episode_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_ad_reviewer_log_podcast "
            "ON ad_reviewer_log(podcast_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_podping_hosts_last_seen "
            "ON podping_hosts(last_seen_at DESC)"
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_llm_call_usage_run ON llm_call_usage(run_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_llm_call_usage_episode ON llm_call_usage(podcast_id, episode_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_llm_call_usage_provider_model ON llm_call_usage(provider_key, configured_model)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_llm_call_usage_created ON llm_call_usage(created_at DESC)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_llm_call_usage_state ON llm_call_usage(state)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_systemone_call_diagnostics_created ON systemone_call_diagnostics(created_at DESC)")
        # The provider/credential_slot index is created in _run_schema_migrations,
        # after the ALTER that adds credential_slot to pre-existing tables.
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_addressing_log_episode "
            "ON addressing_log(episode_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_addressing_log_podcast "
            "ON addressing_log(podcast_slug)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_feed_subscriber_keys_podcast "
            "ON feed_subscriber_keys(podcast_id, revoked_at)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_provider_spend_provider_day "
            "ON provider_spend_reservations(provider, created_at, status)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_failover_events_created "
            "ON failover_events(created_at DESC)"
        )
        for statement in PATTERN_CLEANUP_INDEXES + SPONSOR_CLEANUP_INDEXES + DOWNLOAD_INDEX_SQL + FINGERPRINT_MATCH_INDEXES:
            conn.execute(statement)
        conn.execute("DROP INDEX IF EXISTS idx_upload_reservations_active_target")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_upload_reservations_active_target "
            "ON upload_reservations(podcast_id, scope, target_key) "
            "WHERE state IN ('reserved', 'prepared', 'publishing')"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_upload_reservations_owner "
            "ON upload_reservations(owner_pid, owner_pid_start, state)"
        )

        conn.commit()
        if not sentinel_existed:
            logger.info("Created new tables for cross-episode training and processing history")

    def _add_column_if_missing(self, conn, table: str, column: str,
                               definition: str, existing_columns: set) -> bool:
        """Add a column to a table if it doesn't already exist.

        Returns True if the column was added, False if it already existed.
        """
        if column in existing_columns:
            return False
        try:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            conn.commit()
            logger.info(f"Migration: Added {column} column to {table} table")
            return True
        except Exception as e:
            logger.warning(f"Migration failed for {table}.{column}: {e}")
            return False

    def _rename_column_if_needed(self, conn, table: str, old_name: str,
                                  new_name: str, existing_columns: set) -> bool:
        """Rename a column if the old name exists and new name doesn't."""
        if old_name in existing_columns and new_name not in existing_columns:
            try:
                conn.execute(f"ALTER TABLE {table} RENAME COLUMN {old_name} TO {new_name}")
                conn.commit()
                logger.info(f"Migration: Renamed {table}.{old_name} to {new_name}")
                return True
            except Exception as e:
                logger.warning(f"Migration failed for {table} rename {old_name}: {e}")
        return False

    def _get_table_columns(self, conn, table: str) -> set:
        """Get the set of column names for a table."""
        cursor = conn.execute(f"PRAGMA table_info({table})")
        return {row['name'] for row in cursor.fetchall()}

    def _add_streamed_episode_status(self, conn):
        """Add 'streamed' to the episodes status CHECK by rebuilding the table from its own DDL, keeping every column and index."""
        gate = 'episodes_status_streamed_v1'
        if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone():
            return
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='episodes'").fetchone()
        try:
            if row and "'streamed'" not in row[0]:
                logger.info("Migration: Updating episodes table CHECK constraint for streamed status...")
                new_sql, hits = _STATUS_CHECK_RE.subn(r"\1,'streamed'\2", row[0], count=1)
                if not hits:
                    raise RuntimeError(
                        "episodes status CHECK not recognised (expected CHECK(status IN (..., 'deferred'))); "
                        "table left unchanged")
                self._rebuild_episodes_table(conn, new_sql, gate)
                logger.info("Migration: Successfully updated episodes table CHECK constraint for streamed status")
            else:
                conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
                conn.commit()
        except Exception as e:
            logger.error(f"Migration failed for episodes streamed CHECK constraint: {e}")
            raise

    def _rebuild_episodes_table(self, conn, new_sql, gate):
        """Swap in the episodes table defined by ``new_sql`` with every row, in one transaction."""
        if "'streamed'" not in new_sql:
            raise RuntimeError("episodes status CHECK not recognised; table left unchanged")
        new_sql = re.sub(r'^CREATE TABLE (IF NOT EXISTS )?["`\[\]]?episodes["`\[\]]?', 'CREATE TABLE episodes_new',
                         new_sql, count=1, flags=re.I)
        columns = ', '.join(f'"{r["name"]}"' for r in conn.execute("PRAGMA table_info(episodes)"))
        seq_row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'episodes'").fetchone()
        seq = seq_row[0] if seq_row else None
        dependents = conn.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL "
            "AND ((type = 'index' AND tbl_name = 'episodes' AND name NOT LIKE 'sqlite_autoindex%') "
            "OR (type IN ('trigger', 'view') AND (tbl_name = 'episodes' OR sql LIKE '%episodes%')))"
        ).fetchall()
        conn.commit()
        # Foreign-key enforcement can only change outside a transaction.
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DROP TABLE IF EXISTS episodes_new")
            for dep in dependents:
                if dep['type'] != 'index':
                    conn.execute(f'DROP {dep["type"].upper()} IF EXISTS "{dep["name"]}"')
            conn.execute(new_sql)
            conn.execute(f"INSERT INTO episodes_new ({columns}) SELECT {columns} FROM episodes")  # noqa: S608
            conn.execute("DROP TABLE episodes")
            conn.execute("ALTER TABLE episodes_new RENAME TO episodes")
            if seq is not None:
                # AUTOINCREMENT: keep the old high-water mark so deleted ids are never reused.
                conn.execute("DELETE FROM sqlite_sequence WHERE name = 'episodes'")
                conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('episodes', ?)", (seq,))
            for dep in dependents:
                conn.execute(dep['sql'])
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")
        broken = conn.execute("PRAGMA foreign_key_check(episodes)").fetchall()
        if broken:
            logger.warning(f"Migration: {len(broken)} episodes row(s) fail a foreign key after the rebuild")

    def _add_episode_columns(self, conn):
        """Add every additive episodes column. Re-run after each table rebuild
        below, whose hardcoded DDL carries only the columns of its own era."""
        ep_cols = self._get_table_columns(conn, 'episodes')
        episodes_migrations = [
            ('ad_detection_status', 'TEXT DEFAULT NULL'),
            ('created_at', "TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))"),
            ('artwork_url', 'TEXT'),
            ('processed_file', 'TEXT'),
            ('original_file', 'TEXT'),
            ('processed_at', 'TEXT'),
            ('processed_version', 'INTEGER DEFAULT 0'),
            ('original_duration', 'REAL'),
            ('ads_removed_firstpass', 'INTEGER DEFAULT 0'),
            ('ads_removed_secondpass', 'INTEGER DEFAULT 0'),
            ('description', 'TEXT'),
            ('content_encoded', 'TEXT'),
            ('itunes_summary', 'TEXT'),
            ('reprocess_mode', 'TEXT'),
            ('reprocess_requested_at', 'TEXT'),
            ('published_at', 'TEXT'),
            ('retry_count', 'INTEGER DEFAULT 0'),
            ('episode_number', 'INTEGER'),
            # Phase C: held-for-review denormalized count (no JSON parse in list views)
            ('pending_review_count', 'INTEGER NOT NULL DEFAULT 0'),
            # Offline queue (#482)
            ('deferred_at', 'TEXT'),
            ('deferred_service', 'TEXT'),
            # First rate-limited failure of the current streak (#1122)
            ('rate_limited_since', 'TEXT'),
            # RSS-declared duration for DAI fill comparison (#519)
            ('rss_duration', 'REAL'),
            # Upstream podcast:chapters JSON URL (#560)
            ('upstream_chapters_url', 'TEXT'),
            # Upstream podcast:transcript URL + MIME type (2.98.0)
            ('upstream_transcript_url', 'TEXT'),
            ('upstream_transcript_type', 'TEXT'),
            # Degraded pass-1 completion: sanitized error when a transient,
            # non-auth LLM failure published on pattern/cross-fetch markers
            # alone. NULL on a clean run.
            ('detection_degraded', 'TEXT'),
            # Low-ad-yield policy rerun stamp: set once, ever, when the policy
            # requeues this episode. NULL means the policy has not fired.
            ('low_yield_rerun_at', 'TEXT'),
            # Mode the last full run processed the episode in; NULL on older rows.
            ('processed_mode', 'TEXT'),
            # Provenance of the current reprocess_requested_at stamp: 'jit'
            # for a play request, NULL for a person or an automatic rerun.
            ('reprocess_source', 'TEXT'),
            ('season_number', 'INTEGER'),
            # Upstream itunes:episodeType (full, bonus, trailer), #1158
            ('episode_type', 'TEXT'),
            # Upstream item tags MinusPod does not own, as JSON, served for items that left the feed (#1257)
            ('itunes_explicit', 'TEXT'),
            ('item_extras', 'TEXT'),
            # The item's <link>, the publisher's page for the episode; NULL until a refresh sees it
            ('item_link', 'TEXT'),
            ('p20_item_json', 'TEXT'),
            # Review decisions recorded but not yet cut into the audio. Set
            # when an audio-affecting correction lands, cleared when a recut
            # completes, so one episode edited several times recuts once.
            ('pending_recut_at', 'TEXT'),
            # Lifetime time-saved counter dedup (#727): saving already credited
            # to the total_time_saved stat for this episode's latest cut.
            ('credited_time_saved', 'REAL'),
            # Chapter regeneration runs in a background thread; the stamp
            # marks it in flight and the error is the last failure.
            ('chapters_regen_started_at', 'TEXT'),
            ('chapters_regen_error', 'TEXT'),
            # Per-episode pass-through override, issue #746.
            ('passthrough_enabled', 'INTEGER'),
            # Served enclosure length (RSS spec): byte size of processed_file.
            ('processed_size_bytes', 'INTEGER'),
            # Manual approval: set while a processed episode waits to be served.
            ('approval_pending_at', 'TEXT'),
            ('approved_at', 'TEXT'),
            ('author', 'TEXT'),
        ]
        for col, definition in episodes_migrations:
            self._add_column_if_missing(conn, 'episodes', col, definition, ep_cols)
        self._add_column_if_missing(conn, 'episodes', 'first_fetched_at', 'TEXT', ep_cols)

    # Tables whose rows mean an episode has real state and must never be
    # deleted as an orphan duplicate. ad_reviewer_log.podcast_id has TEXT
    # affinity, so it matches on episode_id alone to avoid a false delete.
    _EPISODE_STATE_TABLES = (
        ('processing_history', 'h', 'h.podcast_id = e.podcast_id AND h.episode_id = e.episode_id'),
        ('pattern_corrections', 'pc', 'pc.podcast_id = e.podcast_id AND pc.episode_id = e.episode_id'),
        ('processing_runs', 'r', 'r.podcast_id = e.podcast_id AND r.episode_id = e.episode_id'),
        ('auto_process_queue', 'q', 'q.podcast_id = e.podcast_id AND q.episode_id = e.episode_id'),
        ('stream_runs', 'sr', 'sr.podcast_id = e.podcast_id AND sr.episode_id = e.episode_id'),
        ('cue_detections', 'cd', 'cd.podcast_id = e.podcast_id AND cd.episode_id = e.episode_id'),
        ('addressing_log', 'al', 'al.podcast_slug = p.slug AND al.episode_id = e.episode_id'),
        ('ad_reviewer_log', 'rl', 'rl.episode_id = e.episode_id'),
        ('llm_call_usage', 'lu', 'lu.podcast_id = e.podcast_id AND lu.episode_id = e.episode_id'),
        ('listening_progress', 'lp', 'lp.podcast_id = e.podcast_id AND lp.episode_id = e.episode_id'),
        ('listening_up_next', 'lun', 'lun.podcast_id = e.podcast_id AND lun.episode_id = e.episode_id'),
    )

    def _backfill_platform_from_urls(self, conn) -> None:
        """One-shot: a feed keeps its ad platform only when its feed or recent enclosure URL names it.

        A platform that was found in feed text moves to dai_platform_hint, so no pattern scope or share uses it.
        """
        gate = 'podcasts_dai_platform_from_urls_v1'
        if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone():
            return
        if not (self._table_exists(conn, 'ad_scope_platforms') and self._table_exists(conn, 'podcasts')
                and {'source_url', 'dai_platform', 'dai_platform_hint'} <= set(self._get_table_columns(conn, 'podcasts'))):
            return
        has_episodes = (self._table_exists(conn, 'episodes')
                        and {'podcast_id', 'original_url'} <= set(self._get_table_columns(conn, 'episodes')))
        platforms = [(r['id'], json.loads(r['signatures'])) for r in conn.execute(
            'SELECT id, signatures FROM ad_scope_platforms WHERE retired = 0 ORDER BY position, id')]
        moved = 0
        for row in conn.execute("SELECT id, source_url, dai_platform FROM podcasts "
                                "WHERE dai_platform IS NOT NULL AND dai_platform != ''").fetchall():
            episodes = conn.execute('SELECT original_url FROM episodes WHERE podcast_id = ? ORDER BY id DESC LIMIT 10',
                                    (row['id'],)) if has_episodes else []
            found = platform_for_urls([row['source_url']], platforms, [r['original_url'] for r in episodes])
            if found != row['dai_platform']:
                conn.execute('UPDATE podcasts SET dai_platform = ?, dai_platform_hint = ? WHERE id = ?',
                             (found, row['dai_platform'], row['id']))
                moved += 1
        conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
        if moved:
            logger.info(f"Migration: {moved} feed(s) had an ad platform found only in feed text; "
                        "kept as a label, not used for matching or sharing")

    def _dedup_orphan_discovered_episodes(self, conn) -> None:
        """One-shot cleanup: removes the state-free orphan of a discovered
        duplicate pair left by a stale pre-fix published_at (see
        episodes.py's fuzzy GUID-change match)."""
        gate = 'dedup_orphan_discovered_episodes_v1'
        if not (self._table_exists(conn, 'episodes') and self._table_exists(conn, 'podcasts')):
            return
        if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone():
            return

        state_fragments = ['EXISTS(SELECT 1 FROM episode_details ed '
                           'WHERE ed.episode_id = e.id) AS has_details']
        for table, alias, cond in self._EPISODE_STATE_TABLES:
            if self._table_exists(conn, table):
                # table/alias/cond come from the fixed tuple above, not user input.
                state_fragments.append(
                    f"EXISTS(SELECT 1 FROM {table} {alias} WHERE {cond}) AS has_{table}")  # noqa: S608
            else:
                state_fragments.append(f"0 AS has_{table}")

        rows = conn.execute(
            "SELECT e.id, e.podcast_id, e.episode_id, e.title, e.published_at, "  # noqa: S608
            "e.status, e.processed_file, e.passthrough_enabled, p.slug, "
            + ', '.join(state_fragments)
            + " FROM episodes e JOIN podcasts p ON e.podcast_id = p.id "
              "WHERE e.title IS NOT NULL AND e.published_at IS NOT NULL"
        ).fetchall()

        groups: dict[tuple, list] = {}
        for row in rows:
            title_key = normalize_title_for_match(row['title'])
            if not title_key:
                continue
            groups.setdefault((row['podcast_id'], title_key), []).append(dict(row))

        def has_state(row) -> bool:
            if (row['status'] != 'discovered' or bool(row['processed_file'])
                    or row['passthrough_enabled'] is not None):
                return True
            return any(row[f'has_{table}']
                       for table in ('details',) + tuple(t for t, _, _ in self._EPISODE_STATE_TABLES))

        to_delete = []
        for group_rows in groups.values():
            if len(group_rows) < 2:
                continue
            group_rows.sort(key=lambda r: r['published_at'])
            clusters = [[group_rows[0]]]
            for row in group_rows[1:]:
                anchor_dt = parse_iso_utc(clusters[-1][0]['published_at'])
                this_dt = parse_iso_utc(row['published_at'])
                if anchor_dt and this_dt and is_timezone_drift(anchor_dt, this_dt):
                    clusters[-1].append(row)
                else:
                    clusters.append([row])

            for members in clusters:
                if len(members) < 2:
                    continue
                stateful = [r for r in members if has_state(r)]
                orphans = [r for r in members if not has_state(r)]
                if not orphans:
                    continue
                if stateful:
                    to_delete.extend(orphans)
                else:
                    oldest_id = min(r['id'] for r in members)
                    to_delete.extend(r for r in members if r['id'] != oldest_id)

        if to_delete:
            ids = [r['id'] for r in to_delete]
            placeholders = ','.join('?' for _ in ids)
            conn.execute(
                f"DELETE FROM episodes WHERE id IN ({placeholders})",  # noqa: S608
                ids)
            if self._table_exists(conn, 'search_index'):
                # Skipped on an old DB that hasn't reached the search_index
                # creation step yet; the index is rebuilt from episodes anyway.
                pairs = [(r['episode_id'], r['slug']) for r in to_delete]
                for start in range(0, len(pairs), _COLLAPSE_BATCH_ROWS):
                    self._delete_indexed_episodes(conn, pairs[start:start + _COLLAPSE_BATCH_ROWS])
            logger.info(
                f"Migration: removed {len(to_delete)} orphan discovered-episode "
                "duplicate(s) left by a stale pre-fix published_at"
            )
        conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (gate,))
        conn.commit()

    def _run_schema_migrations(self):
        """Run schema migrations for existing databases."""
        # Import here to avoid circular imports at module level
        from database import DEFAULT_SYSTEM_PROMPT, DEFAULT_VERIFICATION_PROMPT
        from database.settings import DEFAULT_MODEL_PRICING

        conn = self.get_connection()

        # Ensure schema_migrations exists before any sub-step references
        # it. Avoids cascading failures if an earlier sub-migration fails
        # before reaching its own CREATE TABLE IF NOT EXISTS.
        conn.execute("""
            CREATE TABLE IF NOT EXISTS schema_migrations (
                name TEXT PRIMARY KEY,
                applied_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
            )
        """)
        conn.commit()

        self._add_column_if_missing(conn, 'client_events', 'announced_ready', 'INTEGER',
                                    self._get_table_columns(conn, 'client_events'))
        dl_cols = self._get_table_columns(conn, 'episode_downloads')
        self._add_column_if_missing(conn, 'episode_downloads', 'last_request_line', 'TEXT', dl_cols)
        self._add_column_if_missing(conn, 'episode_downloads', 'last_request_headers', 'TEXT', dl_cols)
        self._add_column_if_missing(
            conn, 'episode_downloads', 'device_id',
            'INTEGER REFERENCES device_tokens(id) ON DELETE SET NULL', dl_cols)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_episode_downloads_device ON episode_downloads(device_id)")
        self._add_column_if_missing(
            conn, 'profiles', 'listening_library_id', 'TEXT', self._get_table_columns(conn, 'profiles'))
        self._add_column_if_missing(
            conn, 'profiles', 'listening_purged_seq', 'INTEGER NOT NULL DEFAULT 0',
            self._get_table_columns(conn, 'profiles'))
        # The old horizon covered both tables; start the items horizon there so no device misses a resync.
        if self._add_column_if_missing(
                conn, 'profiles', 'listening_items_purged_seq', 'INTEGER NOT NULL DEFAULT 0',
                self._get_table_columns(conn, 'profiles')):
            conn.execute("UPDATE profiles SET listening_items_purged_seq = listening_purged_seq")
            conn.commit()
        self._add_column_if_missing(
            conn, 'device_tokens', 'app_version', 'TEXT', self._get_table_columns(conn, 'device_tokens'))
        self._add_column_if_missing(
            conn, 'profiles', 'requests_reset_at', 'TEXT', self._get_table_columns(conn, 'profiles'))
        self._add_column_if_missing(
            conn, 'profiles', 'match_allowance_remaining', 'INTEGER NOT NULL DEFAULT 500',
            self._get_table_columns(conn, 'profiles'))
        self._add_column_if_missing(
            conn, 'profiles', 'match_lease_until', 'TEXT', self._get_table_columns(conn, 'profiles'))
        # Every feed that exists now was added by the administrator (no client path existed), so 0 is right for old rows.
        self._add_column_if_missing(
            conn, 'podcasts', 'device_added', 'INTEGER NOT NULL DEFAULT 0', self._get_table_columns(conn, 'podcasts'))
        self._add_column_if_missing(
            conn, 'device_tokens', 'feed_key_secret_enc', 'TEXT', self._get_table_columns(conn, 'device_tokens'))
        ledger_cols = self._get_table_columns(conn, 'llm_call_usage')
        self._add_column_if_missing(
            conn, 'llm_call_usage', 'logical_call_id', 'TEXT', ledger_cols)
        self._add_column_if_missing(
            conn, 'llm_call_usage', 'dispatch_latency_ms', 'INTEGER', ledger_cols)
        self._add_column_if_missing(
            conn, 'llm_call_usage', 'call_latency_ms', 'INTEGER', ledger_cols)
        self._add_column_if_missing(
            conn, 'llm_call_usage', 'error_class', 'TEXT', ledger_cols)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_llm_call_usage_logical "
            "ON llm_call_usage(logical_call_id)")
        pricing_cols = self._get_table_columns(conn, 'model_pricing')
        self._add_column_if_missing(
            conn, 'model_pricing', 'cache_read_cost_per_mtok', 'REAL', pricing_cols)

        # Episodes table columns
        self._add_episode_columns(conn)

        # Episode details table columns
        det_cols = self._get_table_columns(conn, 'episode_details')

        # Renames (legacy column names)
        self._rename_column_if_needed(conn, 'episode_details', 'claude_prompt', 'first_pass_prompt', det_cols)
        self._rename_column_if_needed(conn, 'episode_details', 'claude_raw_response', 'first_pass_response', det_cols)

        # Refresh after renames
        det_cols = self._get_table_columns(conn, 'episode_details')
        details_migrations = [
            ('second_pass_prompt', 'TEXT'),
            ('second_pass_response', 'TEXT'),
            ('audio_analysis_json', 'TEXT'),
            ('transcript_vtt', 'TEXT'),
            ('chapters_json', 'TEXT'),
            ('original_transcript_text', 'TEXT'),
            ('original_segments_json', 'TEXT'),
            ('final_segments_json', 'TEXT'),
            # Layer 3 cross-fetch differential result (additive; never dropped)
            ('dai_differential_json', 'TEXT'),
            # Authoritative applied cut list (original-episode coordinates) the
            # served chapters JSON was generated against; the recut chapter
            # remap loads it instead of reconstructing from was_cut markers.
            ('applied_cuts_json', 'TEXT'),
            # Transcript holes re-transcribed without speech, skipped on reprocess.
            ('repair_holes_json', 'TEXT'),
            # Upstream transcript differential result (2.98.0)
            ('upstream_transcript_json', 'TEXT'),
            ('transcript_source', 'TEXT'),
            ('transcript_source_url', 'TEXT'),
        ]
        for col, definition in details_migrations:
            self._add_column_if_missing(conn, 'episode_details', col, definition, det_cols)

        # Podcasts table columns
        pod_cols = self._get_table_columns(conn, 'podcasts')
        podcasts_migrations = [
            ('network_id', 'TEXT'),
            ('dai_platform', 'TEXT'),
            ('dai_platform_hint', 'TEXT'),
            ('dai_platform_override', 'TEXT'),
            ('source_guid', 'TEXT'),
            ('source_guid_status', 'TEXT'),
            ('direct_enabled', 'INTEGER DEFAULT 0'),
            # The channel's podcast:person, podroll and funding tags as cleaned JSON, refreshed with the feed
            ('channel_extras', 'TEXT'),
            ('network_id_override', 'TEXT'),
            ('audio_analysis_override', 'TEXT'),
            ('created_at', "TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))"),
            ('auto_process_override', 'TEXT'),
            ('abs_sync_excluded', 'INTEGER NOT NULL DEFAULT 0'),
            ('auto_process_max_age_hours_override', 'INTEGER'),
            ('language_override', 'TEXT'),
            ('download_user_agent_override', 'TEXT'),
            ('feed_user_agent_override', 'TEXT'),
            ('title_override', 'TEXT'),
            ('description_override', 'TEXT'),
            ('detection_mode', 'TEXT'),
            ('cue_template_score_override', 'REAL'),
            ('cue_create_from_pairs_override', 'INTEGER'),
            ('cue_cut_matches_override', 'INTEGER'),
            ('cue_pair_min_break_override', 'REAL'),
            ('cue_pair_max_break_override', 'REAL'),
            ('cue_pair_max_break_fraction_override', 'REAL'),
            ('cue_snap_confidence_override', 'REAL'),
            ('cue_snap_lead_override', 'REAL'),
            ('cue_snap_lag_override', 'REAL'),
            ('cue_block_reach_override', 'REAL'),
            ('silence_snap_enabled', 'INTEGER'),
            ('transition_snap_enabled', 'INTEGER'),
            # Layer 3 cross-fetch differential opt-in
            ('differential_fetch_enabled', 'INTEGER'),
            ('differential_fetch_mode', 'TEXT'),
            # Phase C held-for-review per-feed settings
            ('max_ad_duration_override', 'REAL'),
            ('max_ad_duration_reject_override', 'REAL'),
            ('ad_detection_exclude_start_override', 'REAL'),
            ('splice_veto_enabled', 'INTEGER'),
            ('cue_gated_approval', 'INTEGER DEFAULT 0'),
            ('skip_second_pass', 'INTEGER'),
            # Per-feed opt-out for the upstream-transcript differential
            # (2.98.0); NULL inherits transcript_differential_enabled.
            ('transcript_differential', 'INTEGER'),
            ('max_episodes', 'INTEGER'),
            ('etag', 'TEXT'),
            ('last_modified_header', 'TEXT'),
            # Nullable INTEGER, no DEFAULT: NULL means "use the global
            # only_expose_processed_default" (2.0.20+). 2.0.19 databases had DEFAULT 0;
            # the conversion step below rewrites that.
            ('only_expose_processed_episodes', 'INTEGER'),
            ('require_manual_approval', 'INTEGER'),
            # Last refresh attempt (success or failure), so the staggered
            # scheduler does not re-select a failing feed every tick.
            ('last_refresh_attempt_at', 'TEXT'),
            # Feed refresh failure tracking (#516)
            ('refresh_failure_count', 'INTEGER DEFAULT 0'),
            ('last_refresh_error', 'TEXT'),
            ('last_refresh_error_at', 'TEXT'),
            ('last_refresh_failure_at', 'TEXT'),
            ('backfill_pending', 'INTEGER NOT NULL DEFAULT 0'),
            # Adaptive refresh schedule; NULL next_refresh_at is due now
            ('next_refresh_at', 'TEXT'),
            ('refresh_interval_seconds', 'INTEGER'),
            ('refresh_interval_reason', 'TEXT'),
            ('last_refresh_ok_at', 'TEXT'),
            ('retry_after_until', 'TEXT'),
            # One early repair attempt for a cache that cannot be served without its marker; cleared by a render
            ('marker_repair_tried_at', 'TEXT'),
            ('http_hint_seconds', 'INTEGER'),
            ('update_hint_seconds', 'INTEGER'),
            ('feed_complete', 'INTEGER DEFAULT 0'),
            ('last_refresh_error_kind', 'TEXT'),
            # Unparseable-feed backoff state
            ('parse_failure_count', 'INTEGER DEFAULT 0'),
            ('last_parse_failure_at', 'TEXT'),
            # Website link + pass-through mode (#521)
            ('website_url', 'TEXT'),
            ('passthrough_enabled', 'INTEGER'),
            # Skip ad detection (#538)
            ('skip_ad_detection', 'INTEGER'),
            # Per-feed chapter mode (#560)
            ('chapters_mode', 'TEXT'),
            # Chapter list in served descriptions (#720)
            ('chapters_in_notes', 'TEXT'),
            # Review links in served descriptions
            ('review_links_in_notes', 'TEXT'),
            ('use_publisher_assets', 'TEXT'),
            # Processing summary in served descriptions
            ('processing_summary_in_notes', 'TEXT'),
            # Ad chapters per-feed overrides
            ('ad_chapters_enabled_override', 'TEXT'),
            ('ad_chapter_categories_override', 'TEXT'),
            # Served-feed GUID scheme (#598): NULL/0 = upstream GUIDs,
            # 1 = MinusPod episode ids. Existing feeds stay NULL (off).
            ('own_episode_guids', 'INTEGER'),
            # Last received podping timestamp (podping-listener feature)
            ('last_podping_at', 'TEXT'),
            # Upstream <podcast:podping> declaration (#579). podping_uses is a
            # nullable bool: NULL when the feed carries no tag. hive_accounts
            # is a JSON array of accounts allowed to podping this feed.
            ('podping_uses', 'INTEGER'),
            ('podping_hive_accounts', 'TEXT'),
            # When the declaration was last read from the upstream body. NULL
            # means never, which is what lets a 304 force one full fetch to
            # read it instead of waiting for the feed to change (#579).
            ('podping_checked_at', 'TEXT'),
            # When a full body was last read with the raw-<channel> logic.
            # NULL lets a 304 force one full fetch to repair the row (#596).
            ('channel_metadata_at', 'TEXT'),
            # Per-feed segment category action overrides (issue #565): partial
            # JSON map of category -> action, merged over the global
            # segment_category_actions setting at resolve time.
            ('segment_category_actions', 'TEXT'),
            # Per-feed segment action override rows: partial JSON map of
            # known_pattern/inserted_ad -> action, merged over the global
            # segment_override_actions setting at resolve time.
            ('segment_override_actions', 'TEXT'),
            # Per-feed opt-in for show-segment (intro/outro/recap) detection
            # (issue #565); NULL = inherit the detect_show_segments global
            # setting, 0 = explicit off, 1 = explicit on.
            ('detect_show_segments', 'INTEGER'),
            # Per-feed opt-in for removing short host asks; NULL inherits the snip_short_asks global.
            ('snip_short_asks', 'INTEGER'),
            # Per-feed override for holding uncertain detections; NULL inherits the hold_for_review global.
            ('hold_for_review', 'INTEGER'),
            # Cue-only mode: transcription opt-out and safety policy
            ('skip_transcription', 'INTEGER'),
            ('cue_only_safety', 'TEXT'),
            # Queue priority (#625): NULL/0 = normal, 10 = high, -10 = low
            ('queue_priority', 'INTEGER'),
            # Processing order of the feed's queued episodes; NULL = global queue_order
            ('queue_order', 'TEXT'),
            # Episode title blacklist: JSON array of glob patterns matched
            # case-insensitively; title_skip_action controls served-RSS
            # visibility (NULL/'serve_original' keep, 'hide' drops it).
            ('title_skip_patterns', 'TEXT'),
            # Title allowlist: when non-empty, a title matching none is skipped.
            ('title_include_patterns', 'TEXT'),
            # Episode description blacklist (#835): same glob semantics as
            # title_skip_patterns, matched against the plain-text description.
            ('description_skip_patterns', 'TEXT'),
            ('description_trim_pattern', 'TEXT'),
            ('description_trim_mode', "TEXT DEFAULT 'to_end'"),
            ('title_skip_action', 'TEXT'),
            ('min_duration_seconds', 'REAL'),
            ('max_duration_seconds', 'REAL'),
            # Per-feed low-ad-yield action override; NULL = use the global
            # low_ad_yield_action setting.
            ('low_ad_yield_action', 'TEXT'),
            # Per-feed episode run log storage (#660); NULL = follow the
            # global setting, 'on' = store, 'off' = never store.
            ('episode_logs', 'TEXT'),
            # Per-feed retention override; NULL = follow the global
            # retention_days setting, 0 = archive (never delete), N = N days.
            ('retention_days_override', 'INTEGER'),
            ('deletion_requested_at', 'TEXT'),
            # Per-feed pre-cut original audio override; NULL = follow the
            # global keep_original_audio setting, 0 = off, 1 = on.
            ('keep_original_audio_override', 'INTEGER'),
            ('audio_replacement_sound_override', 'INTEGER'),
            ('audio_mp3_stream_copy_override', 'INTEGER'),
            ('audio_normalize_override', 'INTEGER'),
            ('vad_gap_cut_speechless_override', 'INTEGER'),
            ('stream_jit_override', 'INTEGER'),
            ('stream_followup_override', 'INTEGER'),
            ('media_address_override', 'INTEGER'),
            # Local feeds: 'subscribed' (upstream RSS) or 'local' (imported
            # archive with no upstream). Immutable after creation.
            ('feed_type', "TEXT NOT NULL DEFAULT 'subscribed'"),
            ('p20_channel_json', 'TEXT'),
            ('author', 'TEXT'),
            ('explicit', 'INTEGER'),
            ('categories', 'TEXT'),
            # Operator hints appended to the LLM prompt for this feed (#709).
            ('detection_notes', 'TEXT'),
            ('chapter_notes', 'TEXT'),
            # Description timestamps become the chapters; NULL/1 = on, 0 = off.
            ('show_notes_chapters', 'INTEGER'),
            # Durable artwork negative cache: JSON map of candidate URL -> {status, at},
            # so a broken cover is not retried before its backoff elapses, even after a restart.
            ('artwork_failure_state', 'TEXT'),
            # YouTube feeds: source identity plus per-feed SponsorBlock
            # overrides (NULL inherits the global setting).
            ('youtube_source_kind', 'TEXT'),
            ('youtube_source_id', 'TEXT'),
            ('youtube_include_shorts', 'INTEGER'),
            ('yt_process_delay_minutes_override', 'INTEGER'),
            ('yt_probe_attempts_override', 'INTEGER'),
            ('yt_probe_interval_minutes_override', 'INTEGER'),
            ('yt_llm_fallback_override', 'INTEGER'),
            ('yt_ceiling_llm_fallback_override', 'INTEGER'),
            ('yt_llm_on_top_override', 'INTEGER'),
            ('yt_captions_override', 'INTEGER'),
            ('yt_hide_private_override', 'INTEGER'),
            ('yt_transcribe_override', 'INTEGER'),
            ('title_prefix_author', 'INTEGER DEFAULT 1'),
        ]
        for col, definition in podcasts_migrations:
            self._add_column_if_missing(conn, 'podcasts', col, definition, pod_cols)
        self._add_column_if_missing(conn, 'podcasts', 'last_feed_request_at', 'TEXT', pod_cols)

        if self._table_exists(conn, 'episodes'):
            episode_cols = self._get_table_columns(conn, 'episodes')
            self._add_column_if_missing(
                conn, 'episodes', 'deletion_requested_at', 'TEXT', episode_cols)
            self._add_column_if_missing(
                conn, 'episodes', 'deletion_removes_row', 'INTEGER', episode_cols)
            for col, definition in (
                    ('quality_rating', 'INTEGER'),
                    ('quality_notes', 'TEXT'),
                    ('quality_rated_at', 'TEXT')):
                self._add_column_if_missing(conn, 'episodes', col, definition, episode_cols)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_activity_at "
                         "ON episodes(COALESCE(processed_at, updated_at))")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_retained_by_processed "
                         "ON episodes(processed_at, id, podcast_id, episode_id) WHERE original_file IS NOT NULL")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_retained_by_id "
                         "ON episodes(id, podcast_id, processed_at, episode_id) WHERE original_file IS NOT NULL")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_retained_by_feed "
                         "ON episodes(podcast_id, processed_at, id, episode_id) WHERE original_file IS NOT NULL")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_quality_rated_at "
                         "ON episodes(quality_rated_at) WHERE quality_rating IS NOT NULL")
            for col, definition in (
                    ('youtube_video_id', 'TEXT'),
                    ('sb_state', 'TEXT'),
                    ('sb_next_check_at', 'TEXT'),
                    ('sb_attempts', 'INTEGER NOT NULL DEFAULT 0'),
                    ('sb_segment_uuids', 'TEXT'),
                    ('sb_last_error', 'TEXT'),
                    ('sb_note', 'TEXT'),
                    ('sb_submissions', 'TEXT'),
                    ('sb_votes_cast', 'TEXT'),
                    ('sb_seen_uuids', 'TEXT'),
                    ('sb_recut_markers', 'TEXT'),
                    ('yt_metadata_at', 'TEXT')):
                self._add_column_if_missing(conn, 'episodes', col, definition, episode_cols)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_sb_next_check "
                         "ON episodes(sb_next_check_at) WHERE sb_next_check_at IS NOT NULL")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_sb_marked "
                         "ON episodes(id) WHERE sb_segment_uuids IS NOT NULL AND sb_segment_uuids != '[]'")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_sb_state "
                         "ON episodes(sb_state) WHERE sb_state IS NOT NULL")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_sb_waiting "
                         "ON episodes(sb_state) WHERE sb_state IN ('waiting','probing')")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_youtube_video_id "
                         "ON episodes(youtube_video_id) WHERE youtube_video_id IS NOT NULL")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_pending_recut "
                         "ON episodes(pending_recut_at) WHERE pending_recut_at IS NOT NULL")
            if 'approval_pending_at' in self._get_table_columns(conn, 'episodes'):
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_approval_pending "
                             "ON episodes(approval_pending_at) WHERE approval_pending_at IS NOT NULL")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_feed_counts "
                             "ON episodes(podcast_id, status, created_at, approval_pending_at)")

        # audio_cue_templates table columns
        act_cols = self._get_table_columns(conn, 'audio_cue_templates')
        act_migrations = [
            ('score_threshold', 'REAL'),
            ('remove_with_ad', 'INTEGER NOT NULL DEFAULT 1'),
            ('cut_matches', 'INTEGER'),
        ]
        for col, definition in act_migrations:
            self._add_column_if_missing(conn, 'audio_cue_templates', col, definition, act_cols)

        # pattern_corrections table columns
        # Provenance + suppression for false-positive text in cross-episode matching
        # (2.76.0). source_hold_reason records the hold gate behind a false_positive;
        # fp_suppressed excludes its text_snippet from get_podcast_false_positive_texts
        # (see the suppress_differential_fp_texts backfill).
        pcorr_cols = self._get_table_columns(conn, 'pattern_corrections')
        pcorr_migrations = [
            ('podcast_id', 'INTEGER REFERENCES podcasts(id) ON DELETE SET NULL'),
            ('source_hold_reason', 'TEXT'),
            ('fp_suppressed', 'INTEGER DEFAULT 0'),
            ('origin', "TEXT NOT NULL DEFAULT 'user'"),
            # 2.97.34: the hold an auto-filed confirm released; older rows group by bounds.
            ('hold_id', 'TEXT'),
            ('addressing_mode', 'TEXT'),
            # Original audio duration (s) when the correction was saved; tells a later run the audio changed.
            ('audio_duration', 'REAL'),
        ]
        for col, definition in pcorr_migrations:
            self._add_column_if_missing(conn, 'pattern_corrections', col, definition, pcorr_cols)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_corrections_podcast_episode "
            "ON pattern_corrections(podcast_id, episode_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_history_episode_podcast "
            "ON processing_history(episode_id, podcast_id)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_history_podcast_episode_status "
            "ON processing_history(podcast_id, episode_id, status)"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_processing_runs_active_episode "
            "ON processing_runs(podcast_id, episode_id) "
            "WHERE state IN ('running', 'cancel_requested')"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_processing_runs_owner "
            "ON processing_runs(owner_pid, owner_pid_start) "
            "WHERE state IN ('running', 'cancel_requested')"
        )
        runs_cols = self._get_table_columns(conn, 'processing_runs')
        self._add_column_if_missing(conn, 'processing_runs', 'route_snapshot_json', 'TEXT', runs_cols)
        self._add_column_if_missing(
            conn, 'processing_runs', 'lane', "TEXT NOT NULL DEFAULT 'main'", runs_cols)
        upload_cols = self._get_table_columns(conn, 'upload_reservations')
        self._add_column_if_missing(
            conn, 'upload_reservations', 'backup_name', 'TEXT', upload_cols)
        self._add_column_if_missing(
            conn, 'upload_reservations', 'backup_target_name', 'TEXT', upload_cols)
        self._add_column_if_missing(
            conn, 'upload_reservations', 'recovery_state', 'TEXT', upload_cols)
        provider_cols = self._get_table_columns(conn, 'provider_spend_reservations')
        self._add_column_if_missing(
            conn, 'provider_spend_reservations', 'run_id', 'TEXT', provider_cols)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_provider_spend_run "
            "ON provider_spend_reservations(run_id, status)"
        )
        # credential_slot: per-account rate accounting; NULL on historical
        # rows reads as 'primary'.
        llm_usage_cols = self._get_table_columns(conn, 'llm_call_usage')
        slot_added = self._add_column_if_missing(
            conn, 'llm_call_usage', 'credential_slot', 'TEXT', llm_usage_cols)
        if slot_added or 'credential_slot' in llm_usage_cols:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_llm_call_usage_provider_slot_created "
                "ON llm_call_usage(provider_key, credential_slot, created_at DESC)"
            )
        # dispatch_count/reserved_tokens: manual caps count SDK dispatches and
        # reserve an in-flight token estimate (#747).
        self._add_column_if_missing(
            conn, 'llm_call_usage', 'dispatch_count',
            'INTEGER NOT NULL DEFAULT 1', llm_usage_cols)
        self._add_column_if_missing(
            conn, 'llm_call_usage', 'reserved_tokens', 'INTEGER', llm_usage_cols)
        conn.commit()
        marker = 'scope_pattern_corrections_podcast_once'
        if (self._table_exists(conn, 'episodes')
                and not conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = ?", (marker,)
        ).fetchone()):
            conn.execute(
                "UPDATE pattern_corrections SET podcast_id = ("
                "SELECT MIN(e.podcast_id) FROM episodes e "
                "WHERE e.episode_id = pattern_corrections.episode_id "
                "GROUP BY e.episode_id HAVING COUNT(*) = 1) "
                "WHERE podcast_id IS NULL AND episode_id IS NOT NULL "
                "AND (SELECT COUNT(*) FROM episodes e "
                "WHERE e.episode_id = pattern_corrections.episode_id) = 1"
            )
            conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (marker,))
            conn.commit()

        # 2.104.0: community sync is retired; a stored true must not switch a later client on.
        marker = 'community_sync_retired_off_once'
        if (self._table_exists(conn, 'settings')
                and not conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = ?", (marker,)
        ).fetchone()):
            conn.execute(
                "UPDATE settings SET value = 'false', updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') "
                "WHERE key = 'community_sync_enabled' AND value != 'false'"
            )
            conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (marker,))
            conn.commit()

        # Delete marks from before auto-finish were never completed; clear them so the sweep deletes nothing on upgrade.
        marker = 'clear_stale_episode_deletion_marks_once'
        if (self._table_exists(conn, 'episodes')
                and not conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = ?", (marker,)
        ).fetchone()):
            conn.execute(
                "UPDATE episodes SET deletion_requested_at = NULL, deletion_removes_row = NULL "
                "WHERE deletion_requested_at IS NOT NULL"
            )
            conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (marker,))
            conn.commit()

        # 2.0.19 -> 2.0.20: convert only_expose_processed_episodes from INTEGER DEFAULT 0
        # to nullable INTEGER, treating the old 0 default as NULL ("use global default").
        # Explicit per-feed 1 values are preserved. Idempotent via the PRAGMA check below.
        col_info = conn.execute("PRAGMA table_info(podcasts)").fetchall()
        oepe_col = next((row for row in col_info
                         if row['name'] == 'only_expose_processed_episodes'), None)
        if oepe_col is not None and oepe_col['dflt_value'] is not None:
            logger.info(
                "Converting podcasts.only_expose_processed_episodes "
                "from INTEGER DEFAULT 0 to plain nullable INTEGER"
            )
            conn.execute(
                "ALTER TABLE podcasts ADD COLUMN "
                "only_expose_processed_episodes_v2 INTEGER"
            )
            conn.execute(
                "UPDATE podcasts SET only_expose_processed_episodes_v2 = "
                "CASE WHEN only_expose_processed_episodes = 1 THEN 1 ELSE NULL END"
            )
            conn.execute(
                "ALTER TABLE podcasts DROP COLUMN only_expose_processed_episodes"
            )
            conn.execute(
                "ALTER TABLE podcasts RENAME COLUMN "
                "only_expose_processed_episodes_v2 TO only_expose_processed_episodes"
            )
            conn.commit()

        # Backfill: pre-v1.0.41 rows may store RFC 2822 dates which break
        # SQLite lexicographic sorting.  After first run this is a no-op.
        try:
            cursor = conn.execute(
                "SELECT id, published_at FROM episodes "
                "WHERE published_at IS NOT NULL "
                "AND SUBSTR(published_at, 1, 1) NOT BETWEEN '0' AND '9'"
            )
            fixed = 0
            for row in cursor:
                normalized = normalize_published_at(row['published_at'])
                if normalized != row['published_at']:
                    conn.execute(
                        "UPDATE episodes SET published_at = ? WHERE id = ?",
                        (normalized, row['id'])
                    )
                    fixed += 1
            if fixed:
                conn.commit()
                logger.info(f"Migration: Normalized {fixed} RFC 2822 published_at dates to ISO 8601")
        except Exception as e:
            logger.warning(f"published_at normalization migration: {e}")

        self._dedup_orphan_discovered_episodes(conn)

        # Addressing log columns (per-mode yield and waste)
        # Nullable on purpose: NULL marks rows from before yield recording
        # existed, so aggregates can exclude them from yield denominators.
        if self._table_exists(conn, 'addressing_log'):
            addr_cols = self._get_table_columns(conn, 'addressing_log')
            for col in ('ads_proposed', 'ads_kept', 'ads_dropped_invalid_ref',
                        'ads_dropped_out_of_window', 'ads_dropped_too_long'):
                self._add_column_if_missing(
                    conn, 'addressing_log', col, 'INTEGER', addr_cols)

        # NULL on old rows keeps them out of the per-mode splits.
        rl_cols = self._get_table_columns(conn, 'ad_reviewer_log')
        self._add_column_if_missing(
            conn, 'ad_reviewer_log', 'addressing_mode', 'TEXT', rl_cols)

        self._add_column_if_missing(
            conn, 'abs_podcasts', 'max_episodes_to_keep', 'INTEGER', self._get_table_columns(conn, 'abs_podcasts'))
        # Older records also include episodes found in the library. Leave those unverified.
        self._add_column_if_missing(
            conn, 'abs_pushed', 'sent_slug', 'TEXT', self._get_table_columns(conn, 'abs_pushed'))

        # Ad patterns table columns
        ap_cols = self._get_table_columns(conn, 'ad_patterns')
        self._add_column_if_missing(conn, 'ad_patterns', 'avg_duration', 'REAL', ap_cols)
        self._add_column_if_missing(conn, 'ad_patterns', 'duration_samples', 'INTEGER DEFAULT 0', ap_cols)

        # Community-pattern columns (2.4.0). source is a CHECK column but
        # SQLite allows ADD COLUMN with DEFAULT; the CHECK is enforced via the
        # SCHEMA_SQL CREATE TABLE, and existing rows default to 'local'.
        ap_cols = self._get_table_columns(conn, 'ad_patterns')
        self._add_column_if_missing(conn, 'ad_patterns', 'source', "TEXT NOT NULL DEFAULT 'local'", ap_cols)
        self._add_column_if_missing(conn, 'ad_patterns', 'community_id', 'TEXT', ap_cols)
        self._add_column_if_missing(conn, 'ad_patterns', 'version', 'INTEGER NOT NULL DEFAULT 1', ap_cols)
        self._add_column_if_missing(conn, 'ad_patterns', 'submitted_app_version', 'TEXT', ap_cols)
        self._add_column_if_missing(
            conn, 'ad_patterns', 'protected_from_sync',
            'INTEGER NOT NULL DEFAULT 0', ap_cols,
        )

        # source_language (#252): ISO 639-1 code of the transcript the pattern
        # was learned from. Nullable; matcher treats null as language-agnostic.
        ap_cols = self._get_table_columns(conn, 'ad_patterns')
        self._add_column_if_missing(conn, 'ad_patterns', 'source_language', 'TEXT', ap_cols)

        # content_hash (#400): hash of the published per-pattern file a community row
        # synced from; the thin-index sync skips unchanged rows by it. Existing rows
        # have none, so the first sync re-fetches each once.
        ap_cols = self._get_table_columns(conn, 'ad_patterns')
        self._add_column_if_missing(conn, 'ad_patterns', 'content_hash', 'TEXT', ap_cols)

        # category (#565): segment category (sponsor/cross_promo/etc) the
        # pattern was learned from. NULL or unknown reads back as None, so a
        # pre-migration row shows as uncategorized rather than as a sponsor.
        ap_cols = self._get_table_columns(conn, 'ad_patterns')
        self._add_column_if_missing(conn, 'ad_patterns', 'category', 'TEXT', ap_cols)

        # community_last_confirmed_at (staleness trust tiers): ISO timestamp
        # the community submitter last re-verified the pattern still airs.
        # Nullable; feeds compute_pattern_trust alongside created_at.
        ap_cols = self._get_table_columns(conn, 'ad_patterns')
        self._add_column_if_missing(conn, 'ad_patterns', 'community_last_confirmed_at', 'TEXT', ap_cols)

        # Indexes for source filtering and community_id lookup (idempotent)
        try:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_patterns_source "
                "ON ad_patterns(source, is_active)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_patterns_community_id "
                "ON ad_patterns(community_id) WHERE community_id IS NOT NULL"
            )
            conn.commit()
        except Exception as e:
            logger.warning(f"Community pattern index creation: {e}")

        # idx_patterns_scope was only in the retired, never-executed MIGRATION_INDEXES_SQL,
        # so no existing database has it. Fresh databases get it from SCHEMA_SQL.
        try:
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_patterns_scope "
                "ON ad_patterns(scope, network_id, podcast_id) WHERE is_active = 1"
            )
            conn.commit()
        except Exception as e:
            logger.warning(f"idx_patterns_scope index creation: {e}")

        # known_sponsors.tags (2.4.0)
        ks_cols = self._get_table_columns(conn, 'known_sponsors')
        self._add_column_if_missing(conn, 'known_sponsors', 'tags', "TEXT NOT NULL DEFAULT '[]'", ks_cols)
        # known_sponsors.segment_category (2.94.11): operator-set category
        # every read naming the sponsor is filed under.
        self._add_column_if_missing(conn, 'known_sponsors', 'segment_category', 'TEXT', ks_cols)
        # known_sponsors.origin: 'sync' when only a community sync created the row; NULL is local.
        self._add_column_if_missing(conn, 'known_sponsors', 'origin', 'TEXT', ks_cols)
        for name in ('cleanup_name_reviewed_at', 'cleanup_name_reviewed_hash'):
            self._add_column_if_missing(conn, 'known_sponsors', name, 'TEXT', ks_cols)

        # podcasts.tags and podcasts.user_tags (2.4.0)
        pod_cols = self._get_table_columns(conn, 'podcasts')
        self._add_column_if_missing(conn, 'podcasts', 'tags', "TEXT NOT NULL DEFAULT '[]'", pod_cols)
        self._add_column_if_missing(conn, 'podcasts', 'user_tags', "TEXT NOT NULL DEFAULT '[]'", pod_cols)

        # episodes.tags (2.4.0)
        ep_cols = self._get_table_columns(conn, 'episodes')
        self._add_column_if_missing(conn, 'episodes', 'tags', "TEXT NOT NULL DEFAULT '[]'", ep_cols)

        # Sponsor reseed runs at the END of this migration (see below), after
        # `_migrate_sponsor_fk` so it operates on dedup'd rows.

        # Migration: Update episodes status CHECK constraint to include 'permanently_failed'
        # SQLite doesn't support ALTER TABLE to modify constraints, so we recreate the table
        try:
            cursor = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='episodes'")
            create_sql = cursor.fetchone()
            if create_sql and 'permanently_failed' not in create_sql[0]:
                logger.info("Migration: Updating episodes table CHECK constraint for permanently_failed status...")

                # Get current column list from old table
                cursor = conn.execute("PRAGMA table_info(episodes)")
                old_columns = [row['name'] for row in cursor.fetchall()]

                # 1. Create new table with correct constraint (matches current SCHEMA_SQL).
                # Drop any orphan _new table from an interrupted run so re-entry is
                # idempotent, not a "table episodes_new already exists" crash-loop (db-schema-1).
                conn.execute("DROP TABLE IF EXISTS episodes_new")
                conn.execute("""
                    CREATE TABLE episodes_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        podcast_id INTEGER NOT NULL,
                        episode_id TEXT NOT NULL,
                        original_url TEXT NOT NULL,
                        title TEXT,
                        description TEXT,
                        status TEXT DEFAULT 'pending' CHECK(status IN ('pending','processing','processed','failed','permanently_failed')),
                        retry_count INTEGER DEFAULT 0,
                        processed_file TEXT,
                        original_file TEXT,
                        processed_at TEXT,
                        processed_version INTEGER DEFAULT 0,
                        original_duration REAL,
                        new_duration REAL,
                        ads_removed INTEGER DEFAULT 0,
                        ads_removed_firstpass INTEGER DEFAULT 0,
                        ads_removed_secondpass INTEGER DEFAULT 0,
                        error_message TEXT,
                        ad_detection_status TEXT DEFAULT NULL CHECK(ad_detection_status IN (NULL, 'success', 'failed')),
                        artwork_url TEXT,
                        episode_number INTEGER,
                        tags TEXT NOT NULL DEFAULT '[]',
                        reprocess_mode TEXT,
                        reprocess_requested_at TEXT,
                        published_at TEXT,
                        created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                        updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                        FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE,
                        UNIQUE(podcast_id, episode_id)
                    )
                """)

                # Get new table columns
                cursor = conn.execute("PRAGMA table_info(episodes_new)")
                new_columns = [row['name'] for row in cursor.fetchall()]

                # Find common columns (exist in both tables)
                common_columns = [c for c in old_columns if c in new_columns]
                columns_str = ', '.join(common_columns)

                # Disable FK to prevent CASCADE deleting episode_details during DROP
                conn.execute("PRAGMA foreign_keys = OFF")

                # 2. Copy data (only common columns, defaults fill the rest)
                conn.execute(f"""
                    INSERT INTO episodes_new ({columns_str})
                    SELECT {columns_str} FROM episodes
                """)  # noqa: S608

                # 3. Drop old table
                conn.execute("DROP TABLE episodes")

                # 4. Rename new table
                conn.execute("ALTER TABLE episodes_new RENAME TO episodes")

                # 5. Recreate indexes
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_podcast ON episodes(podcast_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_status ON episodes(status)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_processed_at ON episodes(processed_at)")
                # Recreate the rest of the fresh-schema lookup indexes that
                # DROP TABLE episodes removed, so a migrated DB matches a fresh
                # one (db-schema-2 / db-schema-7).
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_podcast_id ON episodes(podcast_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_episode_id ON episodes(episode_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_podcast_episode ON episodes(podcast_id, episode_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_created_at ON episodes(created_at)")

                conn.commit()

                # Re-enable FK enforcement
                conn.execute("PRAGMA foreign_keys = ON")
                # The DDL above predates the later additive columns; put them back.
                self._add_episode_columns(conn)
                logger.info("Migration: Successfully updated episodes table CHECK constraint")
        except Exception as e:
            logger.error(f"Migration failed for episodes CHECK constraint: {e}")
            raise  # This is critical - app cannot function without this migration

        # Migration: Update episodes status CHECK constraint to include 'discovered'
        try:
            cursor = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='episodes'")
            create_sql = cursor.fetchone()
            if create_sql and 'discovered' not in create_sql[0]:
                logger.info("Migration: Updating episodes table CHECK constraint for discovered status...")

                cursor = conn.execute("PRAGMA table_info(episodes)")
                old_columns = [row['name'] for row in cursor.fetchall()]

                # Idempotent re-entry: clear any orphan _new from an interrupted run.
                conn.execute("DROP TABLE IF EXISTS episodes_new")
                conn.execute("""
                    CREATE TABLE episodes_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        podcast_id INTEGER NOT NULL,
                        episode_id TEXT NOT NULL,
                        original_url TEXT NOT NULL,
                        title TEXT,
                        description TEXT,
                        status TEXT DEFAULT 'pending' CHECK(status IN ('discovered','pending','processing','processed','failed','permanently_failed')),
                        retry_count INTEGER DEFAULT 0,
                        processed_file TEXT,
                        original_file TEXT,
                        processed_at TEXT,
                        processed_version INTEGER DEFAULT 0,
                        original_duration REAL,
                        new_duration REAL,
                        ads_removed INTEGER DEFAULT 0,
                        ads_removed_firstpass INTEGER DEFAULT 0,
                        ads_removed_secondpass INTEGER DEFAULT 0,
                        error_message TEXT,
                        ad_detection_status TEXT DEFAULT NULL CHECK(ad_detection_status IN (NULL, 'success', 'failed')),
                        artwork_url TEXT,
                        episode_number INTEGER,
                        tags TEXT NOT NULL DEFAULT '[]',
                        reprocess_mode TEXT,
                        reprocess_requested_at TEXT,
                        published_at TEXT,
                        created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                        updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                        FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE,
                        UNIQUE(podcast_id, episode_id)
                    )
                """)

                cursor = conn.execute("PRAGMA table_info(episodes_new)")
                new_columns = [row['name'] for row in cursor.fetchall()]
                common_columns = [c for c in old_columns if c in new_columns]
                columns_str = ', '.join(common_columns)

                # Disable FK to prevent CASCADE deleting episode_details during DROP
                conn.execute("PRAGMA foreign_keys = OFF")

                conn.execute(f"""
                    INSERT INTO episodes_new ({columns_str})
                    SELECT {columns_str} FROM episodes
                """)  # noqa: S608

                conn.execute("DROP TABLE episodes")
                conn.execute("ALTER TABLE episodes_new RENAME TO episodes")

                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_podcast ON episodes(podcast_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_status ON episodes(status)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_processed_at ON episodes(processed_at)")
                # Recreate the rest of the fresh-schema lookup indexes that
                # DROP TABLE episodes removed (db-schema-2 / db-schema-7).
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_podcast_id ON episodes(podcast_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_episode_id ON episodes(episode_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_podcast_episode ON episodes(podcast_id, episode_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_created_at ON episodes(created_at)")

                conn.commit()

                # Re-enable FK enforcement
                conn.execute("PRAGMA foreign_keys = ON")
                # The DDL above predates the later additive columns; put them back.
                self._add_episode_columns(conn)
                logger.info("Migration: Successfully updated episodes table CHECK constraint for discovered status")
        except Exception as e:
            logger.error(f"Migration failed for episodes discovered CHECK constraint: {e}")
            raise

        # Add 'deferred' to the episodes status CHECK (offline queue, #482), via the
        # same table rebuild as the 'discovered' block above. The guard matches the
        # quoted CHECK literal so the deferred_at/deferred_service columns don't satisfy it.
        try:
            cursor = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='episodes'")
            create_sql = cursor.fetchone()
            if create_sql and "'deferred'" not in create_sql[0]:
                logger.info("Migration: Updating episodes table CHECK constraint for deferred status...")

                cursor = conn.execute("PRAGMA table_info(episodes)")
                old_columns = [row['name'] for row in cursor.fetchall()]

                # Idempotent re-entry: clear any orphan _new from an interrupted run.
                conn.execute("DROP TABLE IF EXISTS episodes_new")
                conn.execute("""
                    CREATE TABLE episodes_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        podcast_id INTEGER NOT NULL,
                        episode_id TEXT NOT NULL,
                        original_url TEXT NOT NULL,
                        title TEXT,
                        description TEXT,
                        status TEXT DEFAULT 'pending' CHECK(status IN ('discovered','pending','processing','processed','failed','permanently_failed','deferred')),
                        retry_count INTEGER DEFAULT 0,
                        processed_file TEXT,
                        original_file TEXT,
                        processed_at TEXT,
                        processed_version INTEGER DEFAULT 0,
                        original_duration REAL,
                        new_duration REAL,
                        ads_removed INTEGER DEFAULT 0,
                        ads_removed_firstpass INTEGER DEFAULT 0,
                        ads_removed_secondpass INTEGER DEFAULT 0,
                        pending_review_count INTEGER NOT NULL DEFAULT 0,
                        error_message TEXT,
                        deferred_at TEXT,
                        deferred_service TEXT,
                        ad_detection_status TEXT DEFAULT NULL CHECK(ad_detection_status IN (NULL, 'success', 'failed')),
                        artwork_url TEXT,
                        episode_number INTEGER,
                        tags TEXT NOT NULL DEFAULT '[]',
                        reprocess_mode TEXT,
                        reprocess_requested_at TEXT,
                        published_at TEXT,
                        created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                        updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                        FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE,
                        UNIQUE(podcast_id, episode_id)
                    )
                """)

                cursor = conn.execute("PRAGMA table_info(episodes_new)")
                new_columns = [row['name'] for row in cursor.fetchall()]
                common_columns = [c for c in old_columns if c in new_columns]
                columns_str = ', '.join(common_columns)

                # Disable FK to prevent CASCADE deleting episode_details during DROP
                conn.execute("PRAGMA foreign_keys = OFF")

                conn.execute(f"""
                    INSERT INTO episodes_new ({columns_str})
                    SELECT {columns_str} FROM episodes
                """)  # noqa: S608

                conn.execute("DROP TABLE episodes")
                conn.execute("ALTER TABLE episodes_new RENAME TO episodes")

                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_podcast ON episodes(podcast_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_status ON episodes(status)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_processed_at ON episodes(processed_at)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_podcast_id ON episodes(podcast_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_episode_id ON episodes(episode_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_podcast_episode ON episodes(podcast_id, episode_id)")
                conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_created_at ON episodes(created_at)")

                conn.commit()

                # Re-enable FK enforcement
                conn.execute("PRAGMA foreign_keys = ON")
                # The DDL above predates the later additive columns; put them back.
                self._add_episode_columns(conn)
                logger.info("Migration: Successfully updated episodes table CHECK constraint for deferred status")
        except Exception as e:
            logger.error(f"Migration failed for episodes deferred CHECK constraint: {e}")
            raise

        self._add_streamed_episode_status(conn)

        # Migration: Create auto_process_queue table if not exists
        try:
            fresh = not self._table_exists(conn, 'auto_process_queue')
            conn.execute("""
                CREATE TABLE IF NOT EXISTS auto_process_queue (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    podcast_id INTEGER NOT NULL,
                    episode_id TEXT NOT NULL,
                    original_url TEXT NOT NULL,
                    title TEXT,
                    status TEXT DEFAULT 'pending' CHECK(status IN ('pending','processing','completed','failed')),
                    attempts INTEGER DEFAULT 0,
                    error_message TEXT,
                    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE,
                    UNIQUE(podcast_id, episode_id)
                )
            """)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_queue_status ON auto_process_queue(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_queue_created ON auto_process_queue(created_at)")
            conn.execute("DROP INDEX IF EXISTS idx_queue_podcast_episode")
            conn.execute("DROP INDEX IF EXISTS idx_episode_details_episode_id")
            conn.commit()
            if fresh:
                logger.info("Migration: Created auto_process_queue table")
        except Exception as e:
            logger.debug(f"auto_process_queue table creation (may already exist): {e}")

        # Migration: Add published_at to auto_process_queue if missing
        try:
            cursor = conn.execute("PRAGMA table_info(auto_process_queue)")
            queue_columns = [row['name'] for row in cursor.fetchall()]
            if 'published_at' not in queue_columns:
                conn.execute("""
                    ALTER TABLE auto_process_queue
                    ADD COLUMN published_at TEXT
                """)
                conn.commit()
                logger.info("Migration: Added published_at column to auto_process_queue table")
        except Exception as e:
            logger.debug(f"auto_process_queue published_at migration: {e}")

        # Migration: Add description to auto_process_queue if missing
        try:
            cursor = conn.execute("PRAGMA table_info(auto_process_queue)")
            queue_columns = [row['name'] for row in cursor.fetchall()]
            if 'description' not in queue_columns:
                conn.execute("""
                    ALTER TABLE auto_process_queue
                    ADD COLUMN description TEXT
                """)
                conn.commit()
                logger.info("Migration: Added description column to auto_process_queue table")
        except Exception as e:
            logger.debug(f"auto_process_queue description migration: {e}")

        # Migration: Add priority to auto_process_queue if missing, plus the
        # index that orders the dequeue by it (#625)
        try:
            cursor = conn.execute("PRAGMA table_info(auto_process_queue)")
            queue_columns = [row['name'] for row in cursor.fetchall()]
            if 'priority' not in queue_columns:
                conn.execute("""
                    ALTER TABLE auto_process_queue
                    ADD COLUMN priority INTEGER DEFAULT 0
                """)
                conn.commit()
                logger.info("Migration: Added priority column to auto_process_queue table")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_queue_status_priority "
                "ON auto_process_queue(status, priority DESC, created_at)"
            )
            conn.commit()
        except Exception as e:
            logger.debug(f"auto_process_queue priority migration: {e}")

        queue_columns = {row['name'] for row in conn.execute("PRAGMA table_info(auto_process_queue)")}
        self._add_column_if_missing(conn, 'auto_process_queue', 'slot_created_at', 'TEXT', queue_columns)
        self._add_column_if_missing(conn, 'auto_process_queue', 'slot_id', 'INTEGER', queue_columns)
        self._add_column_if_missing(conn, 'auto_process_queue', 'lane', 'TEXT', queue_columns)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_queue_status_updated "
            "ON auto_process_queue(status, updated_at DESC, id DESC)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_queue_pending_lane "
            "ON auto_process_queue(status, lane) WHERE lane IS NOT NULL"
        )
        conn.commit()

        # Queued rows can carry the raw feed date; the processing order needs ISO 8601.
        try:
            marker = 'normalize_queue_published_at_once'
            if not _migration_done(conn, marker):
                queue_fixed = self._normalize_queue_published_at(conn)
                if queue_fixed:
                    logger.info(f"Migration: Normalized {queue_fixed} queued published_at dates to ISO 8601")
                conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (marker,))
                conn.commit()
        except Exception as e:
            logger.warning(f"queue published_at normalization migration: {e}")

        # Create new indexes for podcasts table (will fail silently if already exist)
        try:
            conn.execute("CREATE INDEX IF NOT EXISTS idx_podcasts_network_id ON podcasts(network_id)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_podcasts_dai_platform ON podcasts(dai_platform)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_podcasts_source_guid ON podcasts(lower(source_guid))")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_podcasts_source_url ON podcasts(source_url)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_original_url ON episodes(original_url)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_episodes_latest ON episodes(COALESCE(published_at, created_at), id)")
            conn.commit()
        except Exception as e:
            logger.debug(f"Index creation (may already exist): {e}")

        # Performance indexes for Phase 3 optimization
        performance_indexes = [
            # Compound index for episode queries by podcast + status
            'CREATE INDEX IF NOT EXISTS idx_episodes_podcast_status ON episodes(podcast_id, status)',
            # Published date for sorting recent episodes
            'CREATE INDEX IF NOT EXISTS idx_episodes_published ON episodes(published_at DESC)',
            # Pending YouTube metadata backfill: lets the 10-minute poll skip every stamped episode
            'CREATE INDEX IF NOT EXISTS idx_episodes_yt_metadata_pending ON episodes(podcast_id, published_at DESC, id DESC) WHERE yt_metadata_at IS NULL',
            # Recents feed: status filter plus publish-date order
            'CREATE INDEX IF NOT EXISTS idx_episodes_status_published ON episodes(status, published_at DESC, id DESC)',
            # Pattern corrections queries
            'CREATE INDEX IF NOT EXISTS idx_corrections_episode ON pattern_corrections(episode_id)',
            'CREATE INDEX IF NOT EXISTS idx_corrections_type ON pattern_corrections(correction_type)',
            # Ad patterns by podcast
            'CREATE INDEX IF NOT EXISTS idx_patterns_podcast ON ad_patterns(podcast_id)',
        ]
        for idx_sql in performance_indexes:
            try:
                conn.execute(idx_sql)
            except Exception as e:
                logger.debug(f"Index creation (may already exist): {e}")
        conn.commit()

        # Migration: Create FTS5 search index table
        try:
            fresh = not self._table_exists(conn, 'search_index')
            conn.execute(SEARCH_INDEX_DDL.format(name='search_index'))
            conn.commit()
            if fresh:
                logger.info("Migration: Created FTS5 search_index table")
        except Exception as e:
            logger.debug(f"FTS5 search_index creation (may already exist): {e}")

        search_sources = (
            'podcasts', 'episodes', 'episode_details', 'ad_patterns', 'known_sponsors')
        if all(self._table_exists(conn, table) for table in search_sources):
            installed = {row['name'] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'trigger' "  # noqa: S608
                f"AND name IN ({','.join('?' for _ in _SEARCH_CHANGE_TRIGGER_NAMES)})",
                _SEARCH_CHANGE_TRIGGER_NAMES,
            ).fetchall()}
            marker_exists = conn.execute(
                "SELECT 1 FROM schema_migrations WHERE name = ?",
                (_SEARCH_CHANGE_TRIGGER_MARKER,),
            ).fetchone()
            if not marker_exists or installed != set(_SEARCH_CHANGE_TRIGGER_NAMES):
                conn.execute('BEGIN IMMEDIATE')
                conn.execute(SEARCH_CHANGE_JOURNAL_DDL)
                self._execute_search_change_trigger_ddl(
                    conn, replace=not marker_exists)
                conn.execute(
                    "INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)",
                    (_SEARCH_CHANGE_TRIGGER_MARKER,),
                )
                conn.commit()
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_episodes_podcast_title_published "
                "ON episodes(podcast_id, title, published_at)"
            )
            conn.commit()

        # Auto-populate search index if empty
        search_index_freshly_populated = False
        try:
            cursor = conn.execute("SELECT 1 FROM search_index LIMIT 1")
            if cursor.fetchone() is None:
                logger.info("Search index is empty, rebuilding...")
                count = self.rebuild_search_index()
                search_index_freshly_populated = True
                logger.info(f"Search index populated with {count} items")
        except Exception as e:
            logger.warning(f"Failed to auto-populate search index: {e}")

        # Migration: Create auth_failures table for login-lockout tracking
        try:
            fresh = not self._table_exists(conn, 'auth_failures')
            conn.execute("""
                CREATE TABLE IF NOT EXISTS auth_failures (
                    ip TEXT PRIMARY KEY,
                    failed_count INTEGER NOT NULL DEFAULT 0,
                    first_failed_at TEXT NOT NULL,
                    last_failed_at TEXT NOT NULL,
                    locked_until TEXT
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_auth_failures_last ON auth_failures(last_failed_at)"
            )
            conn.commit()
            if fresh:
                logger.info("Migration: Created auth_failures table")
        except Exception as e:
            logger.debug(f"auth_failures table creation (may already exist): {e}")

        # Migration: Convert numeric podcast_ids to slugs in ad_patterns table
        # This fixes a bug where auto-created patterns stored numeric IDs instead of slugs
        self._migrate_pattern_podcast_ids()

        # Migration: Clean up contaminated patterns (>3500 chars)
        # These are patterns created from merged multi-ad spans and will never match
        self._cleanup_contaminated_patterns()

        # Migration: Update default prompts to v1.0.2 (DAI tagline guidance)
        try:
            cursor = conn.execute(
                "SELECT value, is_default FROM settings WHERE key = 'system_prompt'"
            )
            row = cursor.fetchone()
            if row and row['is_default'] and 'TAGLINE' not in (row['value'] or ''):
                conn.execute(
                    "UPDATE settings SET value = ? WHERE key = 'system_prompt'",
                    (DEFAULT_SYSTEM_PROMPT,)
                )
                conn.commit()
                logger.info("Migration: Updated default system_prompt to v1.0.2 (DAI tagline guidance)")
        except Exception as e:
            logger.warning(f"Migration failed for system_prompt v1.0.2: {e}")

        try:
            cursor = conn.execute(
                "SELECT value, is_default FROM settings WHERE key = 'verification_prompt'"
            )
            row = cursor.fetchone()
            if row and row['is_default'] and 'brand tagline ads' not in (row['value'] or ''):
                conn.execute(
                    "UPDATE settings SET value = ? WHERE key = 'verification_prompt'",
                    (DEFAULT_VERIFICATION_PROMPT,)
                )
                conn.commit()
                logger.info("Migration: Updated default verification_prompt to v1.0.2 (DAI tagline guidance)")
        except Exception as e:
            logger.warning(f"Migration failed for verification_prompt v1.0.2: {e}")

        # Migration: Update default prompts to v1.0.8 (platform-inserted ads guidance)
        try:
            cursor = conn.execute(
                "SELECT value, is_default FROM settings WHERE key = 'system_prompt'"
            )
            row = cursor.fetchone()
            if row and row['is_default'] and 'PLATFORM-INSERTED ADS' not in (row['value'] or ''):
                conn.execute(
                    "UPDATE settings SET value = ? WHERE key = 'system_prompt'",
                    (DEFAULT_SYSTEM_PROMPT,)
                )
                conn.commit()
                logger.info("Migration: Updated default system_prompt to v1.0.8 (platform-inserted ads)")
        except Exception as e:
            logger.warning(f"Migration failed for system_prompt v1.0.8: {e}")

        try:
            cursor = conn.execute(
                "SELECT value, is_default FROM settings WHERE key = 'verification_prompt'"
            )
            row = cursor.fetchone()
            if row and row['is_default'] and 'PLATFORM-INSERTED ADS' not in (row['value'] or ''):
                conn.execute(
                    "UPDATE settings SET value = ? WHERE key = 'verification_prompt'",
                    (DEFAULT_VERIFICATION_PROMPT,)
                )
                conn.commit()
                logger.info("Migration: Updated default verification_prompt to v1.0.8 (platform-inserted ads)")
        except Exception as e:
            logger.warning(f"Migration failed for verification_prompt v1.0.8: {e}")

        # Migration: refresh default reviewer prompts. The marker phrases
        # below are unique to v2.1.2's array-output prompt and absent from
        # earlier reviewer prompts. Only touches is_default=1 rows.
        try:
            from database import DEFAULT_REVIEW_PROMPT, DEFAULT_RESURRECT_PROMPT
            for key, value, marker in (
                ('review_prompt', DEFAULT_REVIEW_PROMPT, 'KEEP THE AD (return one segment)'),
                ('resurrect_prompt', DEFAULT_RESURRECT_PROMPT, 'RESURRECT (return one segment)'),
            ):
                row = conn.execute(
                    "SELECT value, is_default FROM settings WHERE key = ?",
                    (key,)
                ).fetchone()
                if row and row['is_default'] and marker not in (row['value'] or ''):
                    conn.execute(
                        "UPDATE settings SET value = ? WHERE key = ?",
                        (value, key)
                    )
                    conn.commit()
                    logger.info(f"Migration: Updated default {key} to v2.1.2 (array output)")
        except Exception as e:
            logger.warning(f"Migration failed for reviewer prompts v2.1.2: {e}")

        # Migration: Create token usage tables and seed default model pricing
        try:
            fresh = not self._table_exists(conn, 'model_pricing')
            conn.execute("""
                CREATE TABLE IF NOT EXISTS model_pricing (
                    model_id TEXT PRIMARY KEY,
                    match_key TEXT,
                    raw_model_id TEXT,
                    display_name TEXT NOT NULL,
                    input_cost_per_mtok REAL NOT NULL,
                    output_cost_per_mtok REAL NOT NULL,
                    source TEXT DEFAULT 'legacy',
                    updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS token_usage (
                    model_id TEXT PRIMARY KEY,
                    match_key TEXT,
                    total_input_tokens INTEGER NOT NULL DEFAULT 0,
                    total_output_tokens INTEGER NOT NULL DEFAULT 0,
                    total_cost REAL NOT NULL DEFAULT 0.0,
                    call_count INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                )
            """)
            # Seed default pricing (ON CONFLICT DO NOTHING preserves manual edits).
            # Uses the old column format: match_key, raw_model_id and source are added
            # by the ALTER TABLE block that follows, then backfilled.
            for model_id, info in DEFAULT_MODEL_PRICING.items():
                conn.execute(
                    """INSERT INTO model_pricing
                           (model_id, display_name,
                            input_cost_per_mtok, output_cost_per_mtok)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(model_id) DO NOTHING""",
                    (model_id, info['name'], info['input'], info['output'])
                )
            conn.commit()
            if fresh:
                logger.info("Migration: Created token usage tables and seeded model pricing")
        except Exception as e:
            logger.warning(f"Migration failed for token usage tables: {e}")

        # Migration: Add match_key, raw_model_id, source columns to model_pricing
        try:
            from config import normalize_model_key
            mp_cols = self._get_table_columns(conn, 'model_pricing')
            self._add_column_if_missing(conn, 'model_pricing', 'match_key', 'TEXT', mp_cols)
            self._add_column_if_missing(conn, 'model_pricing', 'raw_model_id', 'TEXT', mp_cols)
            self._add_column_if_missing(conn, 'model_pricing', 'source', "TEXT DEFAULT 'legacy'", mp_cols)

            # Backfill match_key. Skip rows whose normalized key another row owns: that
            # NULL-match_key row is an unused duplicate (lookups go by match_key), and
            # forcing the UPDATE would hit the UNIQUE index and fail the migration on
            # every restart.
            rows = conn.execute(
                "SELECT model_id FROM model_pricing WHERE match_key IS NULL"
            ).fetchall()
            if rows:
                backfilled = 0
                for row in rows:
                    key = normalize_model_key(row['model_id'])
                    taken = conn.execute(
                        "SELECT 1 FROM model_pricing WHERE match_key = ? LIMIT 1",
                        (key,)
                    ).fetchone()
                    if taken:
                        continue
                    conn.execute(
                        "UPDATE model_pricing SET match_key = ?, raw_model_id = ? WHERE model_id = ?",
                        (key, row['model_id'], row['model_id'])
                    )
                    backfilled += 1

                # Deduplicate non-NULL collisions, keeping the highest rowid per match_key.
                # NULL match_keys are left alone: un-keyable duplicates, not rows to delete.
                dupes = conn.execute("""
                    SELECT model_id, match_key FROM model_pricing
                    WHERE match_key IS NOT NULL AND rowid NOT IN (
                        SELECT MAX(rowid) FROM model_pricing
                        WHERE match_key IS NOT NULL
                        GROUP BY match_key
                    )
                """).fetchall()
                if dupes:
                    for dupe in dupes:
                        logger.info(f"Migration: Removing duplicate model_pricing row: "
                                    f"model_id={dupe['model_id']} match_key={dupe['match_key']}")
                    conn.execute("""
                        DELETE FROM model_pricing
                        WHERE match_key IS NOT NULL AND rowid NOT IN (
                            SELECT MAX(rowid) FROM model_pricing
                            WHERE match_key IS NOT NULL
                            GROUP BY match_key
                        )
                    """)
                conn.commit()
                if backfilled:
                    logger.info(f"Migration: Backfilled match_key for {backfilled} model_pricing rows")

            # Create UNIQUE index on match_key (after backfill + dedup)
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_model_pricing_match_key ON model_pricing(match_key)"
            )
            conn.commit()

            # Add match_key to token_usage
            tu_cols = self._get_table_columns(conn, 'token_usage')
            self._add_column_if_missing(conn, 'token_usage', 'match_key', 'TEXT', tu_cols)

            # Backfill match_key for existing token_usage rows
            tu_rows = conn.execute(
                "SELECT model_id FROM token_usage WHERE match_key IS NULL"
            ).fetchall()
            if tu_rows:
                for row in tu_rows:
                    key = normalize_model_key(row['model_id'])
                    conn.execute(
                        "UPDATE token_usage SET match_key = ? WHERE model_id = ?",
                        (key, row['model_id'])
                    )
                conn.commit()
                logger.info(f"Migration: Backfilled match_key for {len(tu_rows)} token_usage rows")
        except Exception as e:
            logger.warning(f"Migration failed for match_key backfill: {e}")

        # Migration: Add token tracking columns to processing_history
        hist_cols = self._get_table_columns(conn, 'processing_history')
        for col, definition in [
            ('input_tokens', 'INTEGER DEFAULT 0'),
            ('output_tokens', 'INTEGER DEFAULT 0'),
            ('llm_cost', 'REAL DEFAULT 0.0'),
            ('audio_cues_detected', 'INTEGER DEFAULT 0'),
            # Per-run pipeline stats (#519)
            ('processing_stats_json', 'TEXT'),
            # MinusPod version that produced this run (2.78.4)
            ('app_version', 'TEXT'),
            # Run log pointer (#660): data-dir-relative path
            ('log_file', 'TEXT'),
            # Ledger correlation key: links to llm_call_usage.run_id
            ('run_id', 'TEXT'),
            # Stream preview runs, kept out of totals
            ('is_stream', 'INTEGER NOT NULL DEFAULT 0'),
            ('stream_outcome', 'TEXT'),
            ('stream_speed', 'REAL'),
        ]:
            self._add_column_if_missing(conn, 'processing_history', col, definition, hist_cols)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_history_is_stream ON processing_history(is_stream, processed_at DESC)")
        conn.commit()

        # Stream rows written before the history columns existed carry mode, outcome and speed only in the stats JSON.
        marker = 'backfill_stream_history_columns_once'
        if not conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (marker,)).fetchone():
            conn.execute(
                "UPDATE processing_history SET is_stream = 1, "
                "stream_outcome = json_extract(processing_stats_json, '$.stream_outcome'), "
                "stream_speed = json_extract(processing_stats_json, '$.stream_speed') "
                "WHERE is_stream = 0 AND processing_stats_json LIKE '%stream%' AND json_valid(processing_stats_json) "
                "AND json_extract(processing_stats_json, '$.mode') = 'stream'")
            conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (marker,))
            conn.commit()

        # Migration: retention_period_minutes -> retention_days
        try:
            retention_days_exists = conn.execute(
                "SELECT COUNT(*) FROM settings WHERE key = 'retention_days'"
            ).fetchone()[0]

            if not retention_days_exists:
                env_minutes = os.environ.get('RETENTION_PERIOD')
                if env_minutes:
                    days = max(1, round(int(env_minutes) / 1440))
                else:
                    existing = conn.execute(
                        "SELECT value, is_default FROM settings WHERE key = 'retention_period_minutes'"
                    ).fetchone()
                    if existing and not existing['is_default']:
                        days = max(1, round(int(existing['value']) / 1440))
                    else:
                        days = 30
                conn.execute(
                    "INSERT INTO settings (key, value, is_default) VALUES ('retention_days', ?, 1)",
                    (str(days),)
                )
                conn.commit()
                logger.info(f"Migration: Created retention_days setting = {days}")
        except Exception as e:
            logger.warning(f"Migration failed for retention_days: {e}")

        try:
            from database import DEFAULT_REVIEW_PROMPT, DEFAULT_RESURRECT_PROMPT
            ad_reviewer_seeds = [
                ('review_model', 'same_as_pass'),
                ('review_max_boundary_shift', '60'),
                ('review_prompt', DEFAULT_REVIEW_PROMPT),
                ('resurrect_prompt', DEFAULT_RESURRECT_PROMPT),
            ]
            for key, value in ad_reviewer_seeds:
                conn.execute(
                    """INSERT INTO settings (key, value, is_default) VALUES (?, ?, 1)
                       ON CONFLICT(key) DO NOTHING""",
                    (key, value)
                )
            conn.commit()
            self._migrate_user_prompts_to_placeholders(conn)
        except Exception as e:
            logger.warning(f"Migration failed for ad reviewer settings: {e}")

        # v2.2.0: migrate ad_patterns.sponsor TEXT to a sponsor_id FK on known_sponsors;
        # add ad_patterns.created_by and pattern_corrections.sponsor_id; extend the
        # pattern_corrections CHECK with 'auto_promotion' and 'create'.
        try:
            self._migrate_sponsor_fk(conn)
        except Exception as e:
            logger.error(f"Sponsor FK migration failed: {e}")

        # 2.2.10: clear sponsor_id on patterns the 2.2.7 alias backfill mislabeled as Zyn.
        self._cleanup_zyn_cascade(conn)

        # 2.88.2: give audio_fingerprints.pattern_id a real FK with cascade.
        try:
            self._migrate_fingerprint_cascade(conn)
        except Exception as e:
            logger.error(f"Fingerprint cascade migration failed: {e}")

        # Per-stage LLM tunables: rename ad_detection_max_tokens -> detection_max_tokens.
        try:
            self._migrate_ad_detection_max_tokens(conn)
        except Exception as e:
            logger.warning(f"ad_detection_max_tokens migration failed: {e}")

        # 2.2.11: clear a mis-attributed brand sponsor on ad markers (JSON in
        # episode_details.ad_markers_json) whose transcript window lacks the canonical
        # brand. The marker sponsor was frozen at detection time, so the 2.2.10 pattern
        # cleanup alone does not fix what the editor shows for existing ads.
        self._cleanup_zyn_ad_markers(conn)

        # 2.95.2: one-shot fold of duplicate pass-1/pass-2 markers for the same span
        # (they used to double-count pending_review_count); write path no longer produces them.
        self._collapse_duplicate_ad_markers(conn)

        # 2.97.32: tag pass-2 auto-filed confirms by origin; runs after the
        # sponsor FK rebuild so the column exists in its final table.
        self._backfill_correction_origin(conn)
        self._backfill_correction_audio_duration(conn)
        # 2.97.37: the backfill above once stored 'differential' for 2.63.2-2.67.0 snippets.
        self._repair_differential_source_hold_reason(conn)

        # 2.5.7: retire kitchen-sink ad_patterns that name multiple foreign
        # sponsors in their text_template. The merge guard prevents new ones
        # going forward; this disables what's already there.
        try:
            self._cleanup_multi_sponsor_patterns(conn)
        except Exception as e:
            logger.warning(f"Multi-sponsor pattern cleanup failed: {e}")

        # 2.5.13: retire patterns whose sponsor name appears <2 times in the text_template.
        # Real ads repeat the brand; a single mention is a host name-drop the verification
        # pass mis-classified. create_pattern_from_ad now guards against new ones.
        try:
            self._cleanup_low_mention_patterns(conn)
        except Exception as e:
            logger.warning(f"Low-mention pattern cleanup failed: {e}")

        # Sponsor seed reseed (2.4.0): the CSV is authoritative. Runs last so
        # `_migrate_sponsor_fk` has already deduped case-variants from v2.1.x rows.
        # UPDATE on name match preserves `id` for existing `ad_patterns.sponsor_id`
        # FKs; orphans are soft-deleted (is_active=0), not dropped.
        try:
            self._reseed_known_sponsors(conn)
        except Exception as e:
            logger.error(f"Sponsor reseed failed: {e}")

        # One-shot repair: patterns created before 2.4.6 by text_pattern_matcher have
        # `intro_variants` / `outro_variants` double-JSON-encoded, which the community
        # export exploded into single characters. Rows that parse to a list on the
        # first decode are skipped.
        try:
            self._repair_double_encoded_variants(conn)
        except Exception as e:
            logger.error(f"Variant re-encode repair failed: {e}")

        # Pre-2.4.7 community imports preserved the source pattern's scope
        # (usually 'podcast') without a podcast_id, so they never matched.
        # Re-stamp every source=community row to scope='global'.
        try:
            self._normalize_community_scope(conn)
        except Exception as e:
            logger.error(f"Community scope normalize failed: {e}")

        self._run_feed_auth_default(conn)

        # ENV_BACKED_SETTINGS registry sync (2.5.23+), idempotent, every boot. See
        # src/config.py for the contract. The corrective pass never overwrites a value;
        # it only flips is_default in the protective direction.
        try:
            self._run_env_backed_settings_migration(conn)
        except Exception as e:
            logger.error(f"env-backed settings migration failed: {e}")

        # Shipped prompts track the current default while the row is still
        # flagged is_default. Not in _seed_default_settings: that path returns
        # early on any database with podcasts in it.
        try:
            self._refresh_shipped_prompt_defaults(conn)
        except Exception as e:
            logger.error(f"shipped prompt refresh failed: {e}")

        try:
            self._adopt_capped_chapter_prompt(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"chapter prompt adoption failed: {e}")

        # One-shot backfill of processing_history.ads_detected (2.5.29); see
        # _run_backfill_history_ads_detected. Its rollback() only touches this
        # migration's writes because the schema_migrations commit() at the top of this
        # method finalized any earlier sub-migration.
        try:
            self._run_backfill_history_ads_detected(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"history ads_detected backfill failed: {e}")

        # v2 backfill (2.5.30), corrected predicate. v1 compared history.ads_detected to
        # ads_removed_firstpass, the pass-1 detection count (pre-reviewer), but the buggy
        # 2.5.27 writer captured post-reviewer cuts, so v1 only matched episodes where the
        # reviewer rejected zero ads. v2 uses ads_removed - ads_removed_secondpass, which
        # equals pass-1 cuts however many ads the reviewer rejected or resurrected.
        try:
            self._run_backfill_history_ads_detected_v2(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"history ads_detected v2 backfill failed: {e}")

        # One-shot correction of Opus 4.8 token cost (2.6.2). Calls booked at
        # 15/75 (Opus 4.0, via prefix-match fallback) instead of 5/25.
        try:
            self._run_correct_opus48_token_cost(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"opus 4.8 token cost correction failed: {e}")

        # One-shot recompute of Sonnet 5 / Fable 5 token cost (2.32.2): they had no default
        # pricing and no live fetch on unknown openai-compatible domains, so calls booked
        # $0. Recompute from DEFAULT_MODEL_PRICING where cost is 0 but tokens exist.
        try:
            self._run_recompute_sonnet5_fable5_token_cost(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"sonnet5/fable5 token cost recompute failed: {e}")

        # One-shot: add Opus 5.6 / Sonnet 5.6 pricing rows and re-price their $0 calls.
        try:
            self._run_price_opus56_sonnet56_models(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"opus56/sonnet56 pricing step failed: {e}")

        # Clear stale skip_second_pass values left by the 0.1.165-0.1.242
        # column (2.83.1), so #599 reintroduces the toggle off everywhere.
        try:
            self._run_reset_legacy_skip_second_pass(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"legacy skip_second_pass reset failed: {e}")

        try:
            self._run_feed_processing_defaults_migration(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"feed processing defaults migration failed: {e}")

        try:
            self._run_hold_for_review_upgrade_migration(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"hold_for_review upgrade migration failed: {e}")

        # Episodes a pre-2.96.2 rate-limit hold parked as deferred go back
        # to the queue they were claimed from.
        try:
            self._run_requeue_rate_limit_held_episodes(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"rate-limit held episode requeue failed: {e}")

        # Episodes credited under the pre-2.96.3 counter have a NULL
        # credited_time_saved, which would double-credit them on the next run.
        try:
            self._run_backfill_credited_time_saved(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"credited_time_saved backfill failed: {e}")

        # Repair covers left stale by the skipped-download bug (#596).
        try:
            self._run_redownload_stale_artwork(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"artwork re-download priming failed: {e}")

        try:
            self._run_ad_chapter_title_defaults(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"ad chapter title default migration failed: {e}")

        # One-shot clear of system-seeded model defaults (2.86.4): a stale
        # model id written by the old hardcoded-default seeding logic must
        # not survive into the new require-explicit-model contract.
        try:
            self._run_clear_seeded_model_defaults(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"seeded model defaults clear failed: {e}")

        # One-shot reindex so discovered/pending episodes are searchable too (2.95.2),
        # not just status='processed'. search_index is derived, so this is safe to redo.
        try:
            self._run_reindex_search_all_episode_statuses(
                conn, already_rebuilt=search_index_freshly_populated)
        except Exception as e:
            conn.rollback()
            logger.error(f"search index reindex failed: {e}")

        # One-shot reindex so descriptions are stored as plain text, not RSS HTML (2.100.12).
        plain_text_rebuilt = search_index_freshly_populated
        try:
            plain_text_rebuilt |= self._run_reindex_search_plain_text(
                conn, already_rebuilt=search_index_freshly_populated)
        except Exception as e:
            conn.rollback()
            logger.error(f"search index plain-text reindex failed: {e}")

        # Re-strip rows indexed before tags collapsed to a space ("legacy.All") (2.100.13).
        # Skipped when the step above rebuilt in this boot: one rebuild covers both.
        try:
            self._run_reindex_search_plain_text(
                conn, already_rebuilt=plain_text_rebuilt,
                name='search_index_plain_text_2_100_13')
        except Exception as e:
            conn.rollback()
            logger.error(f"search index plain-text re-strip failed: {e}")

        try:
            self._run_youtube_drop_private_placeholders(conn)
            self._run_youtube_drop_private_placeholders(
                conn, 'youtube_drop_private_placeholders_failed', ('failed', 'permanently_failed'))
        except Exception as e:
            conn.rollback()
            logger.error(f"youtube private placeholder cleanup failed: {e}")

        try:
            self._run_oneoffs_artwork_backfill(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"one-offs artwork backfill failed: {e}")

        try:
            self._run_split_piece_bounds_repair(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"split piece bounds repair failed: {e}")

        try:
            self._run_clear_pending_recut_without_audio(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"pending recut stamp cleanup failed: {e}")

        # Per-boot, not schema_migrations-gated: seeds an absent model row
        # from OPENAI_MODEL, run after the clear above so a stale default is
        # removed and reseeded in the same boot.
        try:
            self._seed_model_settings_from_env(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"model settings env seed failed: {e}")

        # Refresh default prompts to mention audio cue evidence (#350). Idempotent via a
        # per-prompt marker phrase: only a still-default prompt lacking it is overwritten,
        # so user-customized prompts (is_default=0) are untouched.
        try:
            from database import DEFAULT_REVIEW_PROMPT, DEFAULT_RESURRECT_PROMPT
            for key, value, marker in (
                ('system_prompt', DEFAULT_SYSTEM_PROMPT, 'LABELLED AUDIO CUES'),
                ('verification_prompt', DEFAULT_VERIFICATION_PROMPT, 'AUDIO CUE SIGNALS'),
                ('review_prompt', DEFAULT_REVIEW_PROMPT, 'AUDIO CUE SIGNALS'),
                ('resurrect_prompt', DEFAULT_RESURRECT_PROMPT, 'AUDIO CUE SIGNALS'),
            ):
                row = conn.execute(
                    "SELECT value, is_default FROM settings WHERE key = ?",
                    (key,)
                ).fetchone()
                if row and row['is_default'] and marker not in (row['value'] or ''):
                    conn.execute(
                        "UPDATE settings SET value = ? WHERE key = ?",
                        (value, key),
                    )
                    conn.commit()
                    logger.info(
                        f"Migration: Updated default {key} with audio cue guidance (#350)"
                    )
        except Exception as e:
            conn.rollback()
            logger.warning(f"Migration failed for audio cue prompt refresh: {e}")

        # Refresh the default review prompt so its examples match the shape
        # _build_user_prompt actually sends (#695). Same idempotent rule as
        # the refresh above: stored defaults only, gated on a marker.
        try:
            from database import DEFAULT_REVIEW_PROMPT
            row = conn.execute(
                "SELECT value, is_default FROM settings WHERE key = 'review_prompt'"
            ).fetchone()
            if (row and row['is_default']
                    and 'CANDIDATE AD START' not in (row['value'] or '')):
                conn.execute(
                    "UPDATE settings SET value = ? WHERE key = 'review_prompt'",
                    (DEFAULT_REVIEW_PROMPT,),
                )
                conn.commit()
                logger.info(
                    "Migration: Updated default review_prompt examples to the "
                    "timestamped candidate-marker format (#695)"
                )
        except Exception as e:
            conn.rollback()
            logger.warning(f"Migration failed for review prompt example refresh: {e}")

        # Per-feed audio cue templates (#350): user-marked ding/stinger samples for the
        # cue matcher. The CREATE keeps the originally shipped shape (no score_threshold)
        # and is a no-op safety net on current boots, where SCHEMA_SQL or TABLE_DDL already
        # made the table. The ALTERs add pcm/scope columns to older tables (additive, no
        # data loss); score_threshold comes from the act_migrations block above.
        try:
            fresh = not self._table_exists(conn, 'audio_cue_templates')
            conn.execute("""
                CREATE TABLE IF NOT EXISTS audio_cue_templates (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    podcast_id INTEGER NOT NULL,
                    label TEXT NOT NULL,
                    source_episode_id TEXT,
                    source_offset_s REAL NOT NULL,
                    duration_s REAL NOT NULL,
                    sample_rate INTEGER NOT NULL,
                    n_coeffs INTEGER NOT NULL,
                    mfcc_blob BLOB NOT NULL,
                    pcm_blob BLOB,
                    pcm_sample_rate INTEGER,
                    scope TEXT NOT NULL DEFAULT 'podcast' CHECK(scope IN ('network', 'podcast')),
                    network_id TEXT,
                    cue_type TEXT NOT NULL DEFAULT 'ad_break_boundary',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    created_by TEXT DEFAULT 'user',
                    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
                )
            """)
            if not fresh:
                cols = self._get_table_columns(conn, 'audio_cue_templates')
                self._add_column_if_missing(conn, 'audio_cue_templates', 'pcm_blob', 'BLOB', cols)
                self._add_column_if_missing(conn, 'audio_cue_templates', 'pcm_sample_rate', 'INTEGER', cols)
                self._add_column_if_missing(
                    conn, 'audio_cue_templates', 'scope',
                    "TEXT NOT NULL DEFAULT 'podcast'", cols,
                )
                self._add_column_if_missing(conn, 'audio_cue_templates', 'network_id', 'TEXT', cols)
                # Cue type added after the initial 2.9.0 columns. ALTER omits the CHECK
                # (SQLite keeps it only on fresh-table DDL); the app layer validates, and
                # the default keeps existing rows at the back-compat 'boundary' role.
                self._add_column_if_missing(
                    conn, 'audio_cue_templates', 'cue_type',
                    "TEXT NOT NULL DEFAULT 'ad_break_boundary'", cols,
                )
            # One-time rebuild for DBs created while cue_type still had a CHECK, which
            # SQLite can't ALTER and which would reject later cue types (#350
            # content_transition). config.AUDIO_CUE_TYPES + the API validate instead,
            # matching ALTER-path DBs. Nothing FK-references the table, so drop/rename is
            # safe. Runs only while the CHECK is present.
            cue_sql_row = conn.execute(
                "SELECT sql FROM sqlite_master "
                "WHERE type='table' AND name='audio_cue_templates'"
            ).fetchone()
            if cue_sql_row and 'CHECK(cue_type' in (cue_sql_row[0] or ''):
                cue_cols = (
                    "id, podcast_id, label, source_episode_id, source_offset_s, "
                    "duration_s, sample_rate, n_coeffs, mfcc_blob, pcm_blob, "
                    "pcm_sample_rate, scope, network_id, cue_type, enabled, "
                    "score_threshold, remove_with_ad, cut_matches, "
                    "created_at, created_by"
                )
                before = conn.execute(
                    "SELECT COUNT(*) FROM audio_cue_templates").fetchone()[0]
                conn.execute("""
                    CREATE TABLE audio_cue_templates_rebuild (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        podcast_id INTEGER NOT NULL,
                        label TEXT NOT NULL,
                        source_episode_id TEXT,
                        source_offset_s REAL NOT NULL,
                        duration_s REAL NOT NULL,
                        sample_rate INTEGER NOT NULL,
                        n_coeffs INTEGER NOT NULL,
                        mfcc_blob BLOB NOT NULL,
                        pcm_blob BLOB,
                        pcm_sample_rate INTEGER,
                        scope TEXT NOT NULL DEFAULT 'podcast' CHECK(scope IN ('network', 'podcast')),
                        network_id TEXT,
                        cue_type TEXT NOT NULL DEFAULT 'ad_break_boundary',
                        enabled INTEGER NOT NULL DEFAULT 1,
                        score_threshold REAL,
                        remove_with_ad INTEGER NOT NULL DEFAULT 1,
                        cut_matches INTEGER,
                        created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                        created_by TEXT DEFAULT 'user',
                        FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
                    )
                """)
                conn.execute(
                    f"INSERT INTO audio_cue_templates_rebuild ({cue_cols}) "  # noqa: S608
                    f"SELECT {cue_cols} FROM audio_cue_templates"
                )
                after = conn.execute(
                    "SELECT COUNT(*) FROM audio_cue_templates_rebuild").fetchone()[0]
                if after != before:
                    conn.execute("DROP TABLE audio_cue_templates_rebuild")
                    raise RuntimeError(
                        f"cue_type CHECK rebuild row mismatch: {before} != {after}")
                conn.execute("DROP TABLE audio_cue_templates")
                conn.execute(
                    "ALTER TABLE audio_cue_templates_rebuild "
                    "RENAME TO audio_cue_templates")
                logger.info(
                    "Migration: dropped legacy cue_type CHECK on "
                    "audio_cue_templates (%d rows preserved)", before)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_cue_templates_feed "
                "ON audio_cue_templates(podcast_id, enabled)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_cue_templates_scope "
                "ON audio_cue_templates(scope, network_id, podcast_id) WHERE enabled = 1"
            )
            conn.commit()
            if fresh:
                logger.info("Migration: Created audio_cue_templates table")
        except Exception as e:
            conn.rollback()
            logger.warning(f"audio_cue_templates table creation: {e}")

        # Per-cue detection telemetry (#350): advisory-only, additive, no data loss risk.
        # The CREATE keeps the originally shipped shape; the edge_distance_s /
        # unused_reason ALTERs below bring it to the current SCHEMA_SQL shape.
        try:
            fresh_cd = not self._table_exists(conn, 'cue_detections')
            conn.execute("""
                CREATE TABLE IF NOT EXISTS cue_detections (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    podcast_id INTEGER NOT NULL,
                    episode_id TEXT NOT NULL,
                    template_id INTEGER,
                    label TEXT,
                    cue_type TEXT,
                    role TEXT,
                    source TEXT NOT NULL DEFAULT 'template',
                    start_s REAL NOT NULL,
                    end_s REAL NOT NULL,
                    match_score REAL,
                    confidence REAL,
                    outcome TEXT NOT NULL DEFAULT 'none',
                    verdict TEXT NOT NULL DEFAULT 'pending' CHECK(verdict IN ('pending', 'confirmed', 'rejected')),
                    edge_distance_s REAL,
                    unused_reason TEXT,
                    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
                )
            """)
            # Rebuild cue_detections to drop the legacy outcome CHECK ('below_threshold' needs it gone).
            # Row-count verified before drop; idempotent (gate: CHECK(outcome in sqlite_master SQL).
            cd_sql_row = conn.execute(
                "SELECT sql FROM sqlite_master "
                "WHERE type='table' AND name='cue_detections'"
            ).fetchone()
            if cd_sql_row and 'CHECK(outcome' in (cd_sql_row[0] or ''):
                cd_cols = (
                    "id, podcast_id, episode_id, template_id, label, cue_type, "
                    "role, source, start_s, end_s, match_score, confidence, "
                    "outcome, verdict, created_at"
                )
                before_cd = conn.execute(
                    "SELECT COUNT(*) FROM cue_detections").fetchone()[0]
                # One explicit transaction: create/insert/drop/rename roll back
                # atomically on any mid-way crash, leaving no orphan. Self-heal
                # first drops any orphan a prior crashed rebuild left behind.
                conn.execute("DROP TABLE IF EXISTS cue_detections_rebuild")
                conn.execute("BEGIN")
                conn.execute("""
                    CREATE TABLE cue_detections_rebuild (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        podcast_id INTEGER NOT NULL,
                        episode_id TEXT NOT NULL,
                        template_id INTEGER,
                        label TEXT,
                        cue_type TEXT,
                        role TEXT,
                        source TEXT NOT NULL DEFAULT 'template',
                        start_s REAL NOT NULL,
                        end_s REAL NOT NULL,
                        match_score REAL,
                        confidence REAL,
                        outcome TEXT NOT NULL DEFAULT 'none',
                        verdict TEXT NOT NULL DEFAULT 'pending' CHECK(verdict IN ('pending', 'confirmed', 'rejected')),
                        created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                        FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
                    )
                """)
                conn.execute(
                    f"INSERT INTO cue_detections_rebuild ({cd_cols}) "  # noqa: S608
                    f"SELECT {cd_cols} FROM cue_detections"
                )
                after_cd = conn.execute(
                    "SELECT COUNT(*) FROM cue_detections_rebuild").fetchone()[0]
                if after_cd != before_cd:
                    raise RuntimeError(
                        f"outcome CHECK rebuild row mismatch: {before_cd} != {after_cd}")
                conn.execute("DROP TABLE cue_detections")
                conn.execute(
                    "ALTER TABLE cue_detections_rebuild "
                    "RENAME TO cue_detections")
                conn.execute("COMMIT")
                logger.info(
                    "Migration: dropped legacy outcome CHECK on "
                    "cue_detections (%d rows preserved)", before_cd)
            # Near-miss / diagnostics columns (#350): additive, nullable, no CHECK, so ALTER
            # is safe on fresh and rebuilt tables. edge_distance_s: signed distance from an
            # above-threshold cue to the nearest pre-snap LLM ad edge on its eligible side.
            # unused_reason: why an outcome='none' cue went unused.
            cd_cols_now = self._get_table_columns(conn, 'cue_detections')
            self._add_column_if_missing(
                conn, 'cue_detections', 'edge_distance_s', 'REAL', cd_cols_now)
            self._add_column_if_missing(
                conn, 'cue_detections', 'unused_reason', 'TEXT', cd_cols_now)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_cue_detections_episode "
                "ON cue_detections(episode_id)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_cue_detections_feed "
                "ON cue_detections(podcast_id, created_at DESC)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_cue_detections_template "
                "ON cue_detections(template_id)"
            )
            conn.commit()
            if fresh_cd:
                logger.info("Migration: Created cue_detections table")
        except Exception as e:
            conn.rollback()
            logger.warning(f"cue_detections table creation: {e}")

        # cue_candidate_scans: cached result of the on-demand recurring-sound
        # scan. Additive, no data-loss risk. Shares the SCHEMA_SQL DDL.
        try:
            fresh_ccs = not self._table_exists(conn, 'cue_candidate_scans')
            conn.execute(TABLE_DDL['cue_candidate_scans'])
            conn.commit()
            if fresh_ccs:
                logger.info("Migration: Created cue_candidate_scans table")
        except Exception as e:
            conn.rollback()
            logger.warning(f"cue_candidate_scans table creation: {e}")

        # cue_threshold_scans: cached result of the threshold-suggest sweep.
        # Additive, no data-loss risk. Shares the SCHEMA_SQL DDL.
        try:
            fresh_cts = not self._table_exists(conn, 'cue_threshold_scans')
            conn.execute(TABLE_DDL['cue_threshold_scans'])
            conn.commit()
            if fresh_cts:
                logger.info("Migration: Created cue_threshold_scans table")
        except Exception as e:
            conn.rollback()
            logger.warning(f"cue_threshold_scans table creation: {e}")

        # cue_candidate_dismissals: feed-wide "not a cue" feedback (2.44.0).
        # One row per dismissed sound; the candidate scan marks matching
        # candidates dismissed. fingerprint = JSON array of fpcalc -raw ints.
        try:
            fresh_ccd = not self._table_exists(conn, 'cue_candidate_dismissals')
            conn.execute(TABLE_DDL['cue_candidate_dismissals'])
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_cue_dismissals_podcast
                ON cue_candidate_dismissals(podcast_id)
            """)
            conn.commit()
            if fresh_ccd:
                logger.info("Migration: Created cue_candidate_dismissals table")
        except Exception as e:
            conn.rollback()
            logger.warning(f"cue_candidate_dismissals table creation: {e}")

        # cue_cross_episode_scans: cached result of the cross-episode body scan
        # (D1b, #350). Additive, no data-loss risk. Shares the SCHEMA_SQL DDL.
        try:
            fresh_ces = not self._table_exists(conn, 'cue_cross_episode_scans')
            conn.execute(TABLE_DDL['cue_cross_episode_scans'])
            conn.commit()
            if fresh_ces:
                logger.info("Migration: Created cue_cross_episode_scans table")
        except Exception as e:
            conn.rollback()
            logger.warning(f"cue_cross_episode_scans table creation: {e}")

        # cue_window_optimize_scans: per-template window optimizer cache (D2a, #350).
        # Keyed by template_id alone. Additive, no data-loss risk. Shares the
        # SCHEMA_SQL DDL.
        try:
            fresh_wos = not self._table_exists(conn, 'cue_window_optimize_scans')
            conn.execute(TABLE_DDL['cue_window_optimize_scans'])
            conn.commit()
            if fresh_wos:
                logger.info("Migration: Created cue_window_optimize_scans table")
        except Exception as e:
            conn.rollback()
            logger.warning(f"cue_window_optimize_scans table creation: {e}")

        # claim_epoch (finding 4): a monotone token bumped on each claim so a
        # stale worker's save cannot overwrite a newer claim. Additive column on
        # the four cached-scan tables; existing rows default to 0. Idempotent.
        for _scan_table in ('cue_candidate_scans', 'cue_threshold_scans',
                            'cue_cross_episode_scans', 'cue_window_optimize_scans'):
            try:
                cols = {r[1] for r in conn.execute(
                    f"PRAGMA table_info({_scan_table})").fetchall()}
                self._add_column_if_missing(
                    conn, _scan_table, 'claim_epoch',
                    'INTEGER NOT NULL DEFAULT 0', cols)
            except Exception as e:
                conn.rollback()
                logger.warning(f"{_scan_table}.claim_epoch migration: {e}")

        # Pattern cleanup review stamps. After the sponsor FK table rebuild,
        # which copies only the columns it knows.
        try:
            ap_cols = self._get_table_columns(conn, 'ad_patterns')
            self._add_column_if_missing(conn, 'ad_patterns', 'cleanup_reviewed_at', 'TEXT', ap_cols)
            self._add_column_if_missing(conn, 'ad_patterns', 'cleanup_reviewed_hash', 'TEXT', ap_cols)
            self._add_column_if_missing(conn, 'ad_patterns', 'cleanup_stats_reviewed', 'TEXT', ap_cols)
            # 1 while a newly learned pattern waits for automatic cleanup, else NULL.
            self._add_column_if_missing(conn, 'ad_patterns', 'cleanup_queued', 'INTEGER', ap_cols)
            # Merge-member and measured DAI times inside a queued pattern's span (JSON list), for its review.
            self._add_column_if_missing(conn, 'ad_patterns', 'cleanup_hard_times', 'TEXT', ap_cols)
            conn.execute("CREATE INDEX IF NOT EXISTS idx_patterns_cleanup_queued "
                         "ON ad_patterns(cleanup_queued) WHERE cleanup_queued IS NOT NULL")
            run_cols = self._get_table_columns(conn, 'pattern_cleanup_runs')
            self._add_column_if_missing(conn, 'pattern_cleanup_runs', 'error_count',
                                        'INTEGER NOT NULL DEFAULT 0', run_cols)
        except Exception as e:
            conn.rollback()
            logger.warning(f"ad_patterns cleanup review columns migration: {e}")

        cleanup_category_gate = 'pattern_cleanup_category_kind'
        if not conn.execute(
                "SELECT 1 FROM schema_migrations WHERE name = ?",
                (cleanup_category_gate,)).fetchone():
            def migrate_cleanup_review_hashes():
                rows = conn.execute(
                    "SELECT ap.id, ap.text_template, ap.sponsor_id, ap.category, "
                    "ap.cleanup_reviewed_hash, ks.name "
                    "FROM ad_patterns ap LEFT JOIN known_sponsors ks ON ks.id = ap.sponsor_id "
                    "WHERE cleanup_reviewed_hash IS NOT NULL"
                ).fetchall()
                for row in rows:
                    legacy = review_hash(row['text_template'], row['name'])
                    if row['cleanup_reviewed_hash'] == legacy:
                        conn.execute(
                            "UPDATE ad_patterns SET cleanup_reviewed_hash = ? WHERE id = ?",
                            (review_hash(row['text_template'], row['name'], row['category']), row['id']))

            sql_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' "
                "AND name = 'pattern_cleanup_suggestions'").fetchone()
            if sql_row and "'category'" not in (sql_row['sql'] or ''):
                conn.commit()
                conn.execute('PRAGMA foreign_keys = OFF')
                try:
                    conn.execute('BEGIN IMMEDIATE')
                    sequence_row = conn.execute(
                        "SELECT seq FROM sqlite_sequence WHERE name = 'pattern_cleanup_suggestions'").fetchone()
                    previous_sequence = sequence_row['seq'] if sequence_row else 0
                    conn.execute("""
                        CREATE TABLE pattern_cleanup_suggestions_new (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            run_id INTEGER REFERENCES pattern_cleanup_runs(id) ON DELETE SET NULL,
                            pattern_id INTEGER NOT NULL REFERENCES ad_patterns(id) ON DELETE CASCADE,
                            kind TEXT NOT NULL CHECK(kind IN ('trim', 'split', 'rename', 'retire', 'flag', 'category')),
                            status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'approved', 'rejected', 'undone')),
                            confidence REAL,
                            reasons TEXT NOT NULL DEFAULT '[]',
                            payload TEXT NOT NULL DEFAULT '{}',
                            before TEXT,
                            applied TEXT,
                            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                            reviewed_at TEXT
                        )""")
                    conn.execute("""
                        INSERT INTO pattern_cleanup_suggestions_new
                            (id, run_id, pattern_id, kind, status, confidence, reasons,
                             payload, before, applied, created_at, reviewed_at)
                        SELECT id, run_id, pattern_id, kind, status, confidence, reasons,
                               payload, before, applied, created_at, reviewed_at
                        FROM pattern_cleanup_suggestions""")
                    conn.execute('DROP TABLE pattern_cleanup_suggestions')
                    conn.execute(
                        'ALTER TABLE pattern_cleanup_suggestions_new '
                        'RENAME TO pattern_cleanup_suggestions')
                    rebuilt_sequence = conn.execute(
                        "SELECT seq FROM sqlite_sequence WHERE name = 'pattern_cleanup_suggestions'").fetchone()
                    sequence = max(
                        previous_sequence,
                        rebuilt_sequence['seq'] if rebuilt_sequence else 0,
                    )
                    if rebuilt_sequence:
                        conn.execute(
                            "UPDATE sqlite_sequence SET seq = ? WHERE name = 'pattern_cleanup_suggestions'",
                            (sequence,))
                    elif previous_sequence:
                        conn.execute(
                            "INSERT INTO sqlite_sequence (name, seq) VALUES ('pattern_cleanup_suggestions', ?)",
                            (previous_sequence,))
                    for index_sql in PATTERN_CLEANUP_INDEXES:
                        conn.execute(index_sql)
                    migrate_cleanup_review_hashes()
                    conn.execute(
                        'INSERT INTO schema_migrations (name) VALUES (?)',
                        (cleanup_category_gate,))
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
                finally:
                    conn.execute('PRAGMA foreign_keys = ON')
            else:
                migrate_cleanup_review_hashes()
                conn.execute(
                    'INSERT INTO schema_migrations (name) VALUES (?)',
                    (cleanup_category_gate,))
                conn.commit()

        ap_cols = self._get_table_columns(conn, 'ad_patterns')
        self._add_column_if_missing(conn, 'ad_patterns', 'audio_removed',
                                    'INTEGER NOT NULL DEFAULT 0', ap_cols)
        for name in ('community_vote', 'community_vote_reason', 'community_vote_at', 'community_removal_reason',
                     'community_submitted_at', 'community_submit_result', 'community_synced_hash',
                     'community_synced_sponsor', 'community_synced_language', 'community_synced_text',
                     'community_variant_id'):
            self._add_column_if_missing(conn, 'ad_patterns', name, 'TEXT', ap_cols)
        fp_cols = self._get_table_columns(conn, 'audio_fingerprints')
        for name, definition in (('enabled', 'INTEGER NOT NULL DEFAULT 1'),
                                 ('source_podcast_slug', 'TEXT'),
                                 ('source_episode_id', 'TEXT'),
                                 ('source_start', 'REAL'),
                                 ('source_end', 'REAL')):
            self._add_column_if_missing(conn, 'audio_fingerprints', name, definition, fp_cols)

        cleanup_ledger_cols = self._get_table_columns(conn, 'llm_call_usage')
        for name in ('cleanup_run_id', 'cleanup_pattern_id'):
            self._add_column_if_missing(conn, 'llm_call_usage', name, 'INTEGER', cleanup_ledger_cols)
        cleanup_run_cols = self._get_table_columns(conn, 'pattern_cleanup_runs')
        self._add_column_if_missing(conn, 'pattern_cleanup_runs', 'accounting_version',
                                    'INTEGER', cleanup_run_cols)
        cleanup_suggestion_cols = self._get_table_columns(conn, 'pattern_cleanup_suggestions')
        for name in ('superseded_at', 'pattern_scope', 'podcast_slug'):
            self._add_column_if_missing(conn, 'pattern_cleanup_suggestions', name,
                                        'TEXT', cleanup_suggestion_cols)
        snapshot_cols = self._get_table_columns(conn, 'community_pattern_snapshots')
        self._add_column_if_missing(conn, 'community_pattern_snapshots', 'server_origin', 'TEXT', snapshot_cols)
        cleanup_accounting_gate = 'pattern_cleanup_accounting_v1'
        if not conn.execute('SELECT 1 FROM schema_migrations WHERE name = ?',
                            (cleanup_accounting_gate,)).fetchone():
            conn.execute('DROP INDEX IF EXISTS idx_cleanup_suggestions_pending')
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_cleanup_suggestions_pending "
                         "ON pattern_cleanup_suggestions(pattern_id, kind) "
                         "WHERE status = 'pending' AND superseded_at IS NULL")
            conn.execute("""UPDATE pattern_cleanup_suggestions
                SET pattern_scope = json_extract(before, '$.scope'),
                    podcast_slug = CASE WHEN json_extract(before, '$.scope') = 'podcast'
                                        AND json_type(before, '$.podcast_id') = 'text'
                                   THEN json_extract(before, '$.podcast_id') END
                WHERE pattern_scope IS NULL AND json_valid(before)
                  AND json_extract(before, '$.scope') IN ('podcast', 'network', 'global')""")
            conn.execute('INSERT INTO schema_migrations (name) VALUES (?)',
                         (cleanup_accounting_gate,))
        unnamed_sponsor_gate = 'pattern_cleanup_unnamed_sponsor_kind'
        if not conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?",
                            (unnamed_sponsor_gate,)).fetchone():
            sql_row = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' "
                "AND name = 'pattern_cleanup_suggestions'").fetchone()
            if sql_row and "'unnamed_sponsor'" not in (sql_row['sql'] or ''):
                columns = ('id, run_id, pattern_id, kind, status, confidence, reasons, payload, '
                           'before, applied, created_at, reviewed_at, superseded_at, '
                           'pattern_scope, podcast_slug')
                conn.commit()
                conn.execute('PRAGMA foreign_keys = OFF')
                try:
                    conn.execute('BEGIN IMMEDIATE')
                    sequence_row = conn.execute(
                        "SELECT seq FROM sqlite_sequence "
                        "WHERE name = 'pattern_cleanup_suggestions'").fetchone()
                    previous_sequence = sequence_row['seq'] if sequence_row else 0
                    conn.execute(TABLE_DDL['pattern_cleanup_suggestions'].replace(
                        'IF NOT EXISTS pattern_cleanup_suggestions', 'pattern_cleanup_suggestions_new', 1))
                    conn.execute(
                        f'INSERT INTO pattern_cleanup_suggestions_new ({columns}) '  # noqa: S608
                        f'SELECT {columns} FROM pattern_cleanup_suggestions')
                    # The archive trigger names the old table; it is recreated below.
                    conn.execute('DROP TRIGGER IF EXISTS archive_cleanup_actions_on_pattern_delete')
                    conn.execute('DROP TABLE pattern_cleanup_suggestions')
                    conn.execute(
                        'ALTER TABLE pattern_cleanup_suggestions_new '
                        'RENAME TO pattern_cleanup_suggestions')
                    rebuilt_sequence = conn.execute(
                        "SELECT seq FROM sqlite_sequence "
                        "WHERE name = 'pattern_cleanup_suggestions'").fetchone()
                    if rebuilt_sequence:
                        conn.execute(
                            "UPDATE sqlite_sequence SET seq = ? "
                            "WHERE name = 'pattern_cleanup_suggestions'",
                            (max(previous_sequence, rebuilt_sequence['seq']),))
                    elif previous_sequence:
                        conn.execute(
                            "INSERT INTO sqlite_sequence (name, seq) "
                            "VALUES ('pattern_cleanup_suggestions', ?)",
                            (previous_sequence,))
                    for index_sql in (CLEANUP_PATTERN_INDEX, CLEANUP_STATUS_INDEX,
                                      CLEANUP_PENDING_ACTIVE_INDEX):
                        conn.execute(index_sql)
                    conn.execute('INSERT INTO schema_migrations (name) VALUES (?)',
                                 (unnamed_sponsor_gate,))
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
                finally:
                    conn.execute('PRAGMA foreign_keys = ON')
            else:
                conn.execute('INSERT INTO schema_migrations (name) VALUES (?)',
                             (unnamed_sponsor_gate,))
                conn.commit()
        conn.execute("""CREATE TRIGGER IF NOT EXISTS archive_cleanup_actions_on_pattern_delete
            BEFORE DELETE ON ad_patterns BEGIN
                INSERT INTO pattern_cleanup_deleted_actions
                    (suggestion_id, run_id, pattern_id, pattern_scope, podcast_slug, kind, status)
                SELECT id, run_id, pattern_id, pattern_scope, podcast_slug, kind, status
                FROM pattern_cleanup_suggestions WHERE pattern_id = OLD.id;
                DELETE FROM pattern_cleanup_suggestions WHERE pattern_id = OLD.id;
            END""")
        conn.execute('CREATE INDEX IF NOT EXISTS idx_llm_usage_cleanup_run '
                     'ON llm_call_usage(cleanup_run_id, cleanup_pattern_id)')

        # Refresh the default review prompt with the partial-span contract: a reviewer
        # that finds part of a span is not ad content must return adjusted boundaries,
        # not the originals with a prose-only trim. Idempotent via a marker phrase; only
        # a still-default prompt (is_default=1) is overwritten.
        try:
            from database import DEFAULT_REVIEW_PROMPT
            row = conn.execute(
                "SELECT value, is_default FROM settings WHERE key = 'review_prompt'"
            ).fetchone()
            if row and row['is_default'] and 'PARTIAL SPAN' not in (row['value'] or ''):
                conn.execute(
                    "UPDATE settings SET value = ? WHERE key = 'review_prompt'",
                    (DEFAULT_REVIEW_PROMPT,),
                )
                conn.commit()
                logger.info(
                    "Migration: Updated default review_prompt with PARTIAL SPAN contract"
                )
        except Exception as e:
            conn.rollback()
            logger.warning(f"Migration failed for review_prompt PARTIAL SPAN refresh: {e}")

        # One-time heal for network cue templates stranded on a stale
        # network id (2.98.0).
        try:
            self._run_retag_network_cue_templates(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"network cue template retag migration failed: {e}")

        # Fold the retired ad_chapters_enabled/ad_chapter_categories toggles
        # into the 'mark' segment action (2.98.0, spec 1.3).
        try:
            self._run_mark_action_from_ad_chapters_migration(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"mark action from ad chapters migration failed: {e}")

        # Fold the retired dai_differential_overrides_keep switch into the
        # Inserted ads row of segment_override_actions.
        try:
            self._run_segment_override_actions_from_differential_migration(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"segment override actions from differential migration failed: {e}")

        try:
            self._run_sponsorblock_terminal_clear_next_check(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"sponsorblock terminal next-check clear failed: {e}")

        try:
            self._run_sponsorblock_arm_done_rechecks(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"sponsorblock re-check arming failed: {e}")

        try:
            self._run_review_prompt_fingerprint_wording(conn)
        except Exception as e:
            conn.rollback()
            logger.error(f"review prompt fingerprint wording update failed: {e}")

        self._run_reviewer_systemone_reset(conn)

        self._run_enable_ad_review_default(conn)

        self._run_trim_pattern_network_ids(conn)

        self._run_clear_non_positive_pattern_durations(conn)

        self._register_deferred_upgrade_steps(conn, fresh=getattr(self, '_fresh_schema', False))

        self._run_fingerprint_matches_drop_vanished_episodes(conn)

        self._run_trim_podcast_network_id_overrides(conn)

        self._run_episode_passthrough_zero_to_null(conn)

        self._run_setup_completed_for_existing_installs(conn)

        self._run_first_profile(conn)

        self._run_listening_per_profile(conn)
        self._run_first_profile_follows(conn)
        totals_cols = self._get_table_columns(conn, 'listening_totals')
        for name in ('session_rows', 'counters_closed', 'stats_version'):
            self._add_column_if_missing(conn, 'listening_totals', name, 'INTEGER NOT NULL DEFAULT 0', totals_cols)
        progress_cols = self._get_table_columns(conn, 'listening_progress')
        for name in ('original_position_seconds', 'chapter_original_start'):
            self._add_column_if_missing(conn, 'listening_progress', name, 'REAL', progress_cols)
        self._add_column_if_missing(conn, 'listening_progress', 'audio', 'TEXT', progress_cols)

        self._run_ad_patterns_platform_scope(conn)

        self._run_ad_patterns_sponsorblock_source(conn)

        self._run_fetch_tracking_baseline(conn)
        self._run_adaptive_refresh_baseline(conn)

        self._run_community_activity_backfill(conn)

    def _run_community_activity_backfill(self, conn, gate=COMMUNITY_ACTIVITY_GATE):
        """One-shot: seed community_activity from sent votes and submissions on pattern rows; queued ones count when they send."""
        try:
            if _migration_done(conn, gate):
                return
            if self._table_exists(conn, 'ad_patterns') and 'community_vote' in self._get_table_columns(conn, 'ad_patterns'):
                conn.execute(
                    "INSERT INTO community_activity (kind, detail, recorded_at) "
                    "SELECT 'vote_' || community_vote, community_vote_reason, "
                    "COALESCE(community_vote_at, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) "
                    "FROM ad_patterns WHERE community_vote IN ('up', 'down') AND id NOT IN "
                    "(SELECT pattern_id FROM community_outbox WHERE kind = 'vote' "
                    "AND status IN ('pending', 'sending') AND pattern_id IS NOT NULL)")
                conn.execute(
                    "INSERT INTO community_activity (kind, recorded_at) "
                    "SELECT 'submit_' || CASE community_submit_result WHEN 'confirmed_existing' THEN 'duplicate' "
                    "ELSE community_submit_result END, "
                    "COALESCE(community_submitted_at, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) "
                    "FROM ad_patterns WHERE community_submit_result IN "
                    "('created', 'variant', 'duplicate', 'rejected', 'confirmed_existing') AND id NOT IN "
                    "(SELECT pattern_id FROM community_outbox WHERE kind = 'submit' "
                    "AND status IN ('pending', 'sending') AND pattern_id IS NOT NULL)")
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"AdSieve activity backfill failed, retrying on the next start: {e}")

    def _run_ad_patterns_sponsorblock_source(self, conn, gate=SPONSORBLOCK_SOURCE_GATE):
        """One-shot: rebuild ad_patterns so its source CHECK allows 'sponsorblock', then retag provable
        SponsorBlock-learned rows; never raises, rolls back and retries on the next start."""
        def retag(conn):
            try:
                ids, left = sponsorblock_backfill_candidates(conn)
            except sqlite3.Error as e:
                ids, left = [], 0
                logger.warning(f"SponsorBlock pattern backfill skipped: {e}")
            for index in range(0, len(ids), 500):
                chunk = ids[index:index + 500]
                conn.execute(
                    f"UPDATE ad_patterns SET source = 'sponsorblock' WHERE source = 'local' "  # noqa: S608
                    f"AND id IN ({', '.join('?' * len(chunk))})", chunk)
            return f"{len(ids)} retagged, {left} learned YouTube-feed patterns left as they were"
        self._run_ad_patterns_rebuild(conn, gate, 'sponsorblock source', "'sponsorblock'", after=retag)

    def _run_ad_patterns_platform_scope(self, conn, gate=PLATFORM_SCOPE_GATE):
        """One-shot: rebuild ad_patterns so its scope CHECK allows 'platform'; never raises."""
        self._run_ad_patterns_rebuild(conn, gate, 'platform scope', "'platform'", record_if_present=True)

    def _run_ad_patterns_rebuild(self, conn, gate, label, marker, after=None, record_if_present=False):
        """Gated ad_patterns rebuild for a CHECK change; after(conn) runs in the same transaction. Never raises."""
        try:
            if _migration_done(conn, gate):
                return
            table_sql = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'ad_patterns'").fetchone()
            if table_sql is None:
                return
            present = marker in (table_sql['sql'] or '')
            if present and record_if_present:
                conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
                conn.commit()
                return
        except Exception as e:
            conn.rollback()
            logger.error(f"ad_patterns {label} check failed, retrying on the next start: {e}")
            return
        conn.commit()
        conn.execute('PRAGMA foreign_keys = OFF')
        try:
            conn.execute('BEGIN IMMEDIATE')
            started = time.monotonic()
            copied = 0 if present else self._rebuild_ad_patterns(conn)
            detail = after(conn) if after else None
            conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
            logger.info(f"Migration: ad_patterns {label} ({copied} rows rebuilt"
                        f"{', ' + detail if detail else ''}, {time.monotonic() - started:.2f}s)")
        except Exception as e:
            conn.rollback()
            if getattr(e, 'sqlite_errorcode', None) == sqlite3.SQLITE_FULL or 'disk is full' in str(e).lower():
                logger.error(
                    "The ad_patterns upgrade ran out of free disk space and was rolled back; no data "
                    "changed. Free enough disk space for a second copy of the patterns table and restart. "
                    f"The {label} stays unavailable until then: {e}")
            else:
                logger.error(f"ad_patterns {label} rebuild failed and was rolled back, "
                             f"retrying on the next start: {e}")
        finally:
            conn.execute('PRAGMA foreign_keys = ON')

    @staticmethod
    def _copy_table_rows(conn, source: str, target: str, columns: list[str]) -> None:
        names = ', '.join(columns)
        conn.execute(f"INSERT INTO {target} ({names}) SELECT {names} FROM {source}")  # noqa: S608

    def _rebuild_ad_patterns(self, conn) -> int:
        """Recreate ad_patterns from TABLE_DDL on the open transaction; returns the row count copied."""
        conn.execute("DROP TABLE IF EXISTS ad_patterns_new")
        live = [r['name'] for r in conn.execute("PRAGMA table_info(ad_patterns)")]
        conn.execute(TABLE_DDL['ad_patterns'].replace(
            'CREATE TABLE IF NOT EXISTS ad_patterns', 'CREATE TABLE ad_patterns_new', 1))
        defined = {r['name'] for r in conn.execute("PRAGMA table_info(ad_patterns_new)")}
        dropped = [c for c in live if c not in defined]
        if dropped:
            raise RuntimeError(f"ad_patterns has columns the new definition lacks: {dropped}")
        # Triggers and views that name the table must go before the rename and return after it.
        dependents = conn.execute(
            "SELECT type, name, sql FROM sqlite_master WHERE sql IS NOT NULL AND name != 'ad_patterns' "
            "AND ((type = 'index' AND tbl_name = 'ad_patterns') "
            "OR (type IN ('trigger', 'view') AND (tbl_name = 'ad_patterns' OR sql LIKE '%ad_patterns%'))) "
            "ORDER BY CASE type WHEN 'index' THEN 0 WHEN 'view' THEN 1 ELSE 2 END, name").fetchall()
        for row in dependents:
            if row['type'] != 'index':
                conn.execute(f"DROP {row['type'].upper()} IF EXISTS \"{row['name']}\"")
        sequence = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'ad_patterns'").fetchone()
        existing_violations = len(conn.execute("PRAGMA foreign_key_check").fetchall())
        before = conn.execute("SELECT COUNT(*) FROM ad_patterns").fetchone()[0]
        self._copy_table_rows(conn, 'ad_patterns', 'ad_patterns_new', live)
        copied = conn.execute("SELECT COUNT(*) FROM ad_patterns_new").fetchone()[0]
        if copied != before:
            raise RuntimeError(f"ad_patterns copy kept {copied} of {before} rows")
        conn.execute("DROP TABLE ad_patterns")
        conn.execute("ALTER TABLE ad_patterns_new RENAME TO ad_patterns")
        if sequence:
            updated = conn.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'ad_patterns'",
                                   (sequence['seq'],)).rowcount
            if not updated:
                conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('ad_patterns', ?)",
                             (sequence['seq'],))
        for row in dependents:
            conn.execute(row['sql'])
        violations = len(conn.execute("PRAGMA foreign_key_check").fetchall())
        if violations > existing_violations:
            raise RuntimeError(f"foreign_key_check found {violations - existing_violations} new violations")
        return copied

    def _run_reviewer_systemone_reset(self, conn, gate='reviewer_systemone_reset_v1'):
        """One-shot: reset review-stage settings that name System One to their defaults; never raises."""
        try:
            if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone():
                return
            from config import SYSTEMONE_PROVIDERS, coerce_bool_setting
            from llm_capabilities import is_systemone_route

            def stored(key):
                row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
                return row['value'] if row else None

            primary = (stored('llm_provider') or os.environ.get('LLM_PROVIDER') or 'anthropic').lower()
            secondary = stored('secondary_provider')
            secondary_on = bool(secondary) and coerce_bool_setting(stored('secondary_provider_enabled'))
            review_provider = stored('review_provider')
            resets = []
            if review_provider in SYSTEMONE_PROVIDERS:
                resets.append(('review_provider', 'same_as_pass'))
            elif review_provider in ('primary', 'secondary'):
                provider = secondary if review_provider == 'secondary' and secondary_on else primary
                if is_systemone_route(provider, None):
                    resets.append(('review_provider', 'same_as_pass'))
            if is_systemone_route('', stored('review_model')):
                resets.append(('review_model', 'same_as_pass'))
            if is_systemone_route('', stored('failover_llm_review_model')):
                resets.append(('failover_llm_review_model', ''))
            for key, default in resets:
                conn.execute("UPDATE settings SET value = ?, is_default = 1 WHERE key = ?", (default, key))
                logger.info(f"Migration: reset {key} to its default; System One cannot be used for the reviewer")
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"Reviewer System One reset failed, retrying on the next start: {e}")

    def _run_enable_ad_review_default(self, conn, gate=ENABLE_AD_REVIEW_GATE):
        """One-shot: new installs get the reviewer on; an existing install keeps its effective value, written as a stored one; never raises."""
        try:
            if _migration_done(conn, gate):
                return
            if getattr(self, '_fresh_schema', False):
                conn.execute(
                    "INSERT INTO settings (key, value, is_default) VALUES ('enable_ad_review', ?, 1) "
                    "ON CONFLICT(key) DO NOTHING", (registry_default('enable_ad_review'),))
            else:
                conn.execute(
                    "INSERT INTO settings (key, value, is_default) VALUES ('enable_ad_review', 'false', 0) "
                    "ON CONFLICT(key) DO UPDATE SET is_default = 0")
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"Ad reviewer default step failed, retrying on the next start: {e}")

    def _run_feed_auth_default(self, conn, gate=FEED_AUTH_DEFAULT_GATE):
        """One-shot: Authenticated feeds default on for a new install; an existing install keeps its stored value, pinned as a chosen one; never raises."""
        try:
            if _migration_done(conn, gate):
                return
            if not getattr(self, '_fresh_schema', False) and not env_backed_value_set('feed_auth_enabled'):
                # Without this the env resync would move a default row to the new default.
                conn.execute(
                    "INSERT INTO settings (key, value, is_default) VALUES ('feed_auth_enabled', 'false', 0) "
                    "ON CONFLICT(key) DO UPDATE SET is_default = 0")
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"Feed auth default step failed, retrying on the next start: {e}")

    def _run_fetch_tracking_baseline(self, conn, gate='fetch_tracking_baseline_v1'):
        """One-shot: stamp existing feeds as requested now and mark already-downloaded episodes fetched; never raises."""
        try:
            if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone():
                return
            # A NULL feed stamp would count from created_at and make old feeds dormant on upgrade
            conn.execute(
                "UPDATE podcasts SET last_feed_request_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') "
                "WHERE last_feed_request_at IS NULL")
            conn.execute(
                """UPDATE episodes SET first_fetched_at = (
                       SELECT MIN(d.first_seen_at) FROM episode_downloads d
                       WHERE d.podcast_id = episodes.podcast_id
                         AND d.episode_id = episodes.episode_id)
                   WHERE status = 'processed' AND first_fetched_at IS NULL""")
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"Fetch tracking baseline failed, retrying on the next start: {e}")

    def _run_adaptive_refresh_baseline(self, conn, gate='adaptive_refresh_baseline_v1'):
        """One-shot: give existing feeds a next_refresh_at one interval after their last attempt (never-attempted: due now); never raises."""
        try:
            if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone():
                return
            row = conn.execute(
                "SELECT value FROM settings WHERE key = 'rss_refresh_interval_minutes'").fetchone()
            try:
                minutes = int(row[0])
            except (TypeError, ValueError):
                minutes = RSS_REFRESH_MINUTES_DEFAULT
            seconds = min(max(minutes, RSS_REFRESH_MINUTES_MIN), RSS_REFRESH_MINUTES_MAX) * 60
            conn.execute(
                """UPDATE podcasts SET next_refresh_at = COALESCE(
                       strftime('%Y-%m-%dT%H:%M:%SZ', last_refresh_attempt_at, ?),
                       '1970-01-01T00:00:00Z')
                   WHERE next_refresh_at IS NULL""", (f'+{seconds} seconds',))
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"Adaptive refresh baseline failed, retrying on the next start: {e}")

    def _run_episode_passthrough_zero_to_null(self, conn, gate='episode_passthrough_zero_to_null_v1'):
        """One-shot: episodes.passthrough_enabled 0 now means "force processing"; every old 0 was an unflag (inherit)."""
        try:
            if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone():
                return
            conn.execute("UPDATE episodes SET passthrough_enabled = NULL WHERE passthrough_enabled = 0")
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"Episode pass-through flag migration failed, retrying on the next start: {e}")

    def _run_setup_completed_for_existing_installs(self, conn, gate='setup_completed_existing_installs_v1'):
        """One-shot: an install with a password or any feed reads as set up; never raises."""
        try:
            if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone():
                return
            password = conn.execute("SELECT value FROM settings WHERE key = 'app_password'").fetchone()
            if (password is not None and password['value']) or conn.execute(
                    "SELECT 1 FROM podcasts LIMIT 1").fetchone():
                conn.execute(
                    """INSERT OR IGNORE INTO settings (key, value, is_default, updated_at)
                       VALUES ('setup_completed', 'true', 0, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))""")
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"Setup-completed migration failed, retrying on the next start: {e}")

    def _run_first_profile(self, conn):
        """Create the owner profile whenever there are none, gate or not (a demo export carries the gate and no rows); never raises."""
        try:
            if conn.execute("SELECT 1 FROM profiles LIMIT 1").fetchone() is None:
                conn.execute(
                    "INSERT INTO profiles (username, display_name, created_at) VALUES ('owner', 'Owner', ?)",
                    (utc_now_iso(),))
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES ('first_profile_v1')")
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"First profile migration failed, retrying on the next start: {e}")

    def _run_first_profile_follows(self, conn, gate='first_profile_follows_v1'):
        """One-shot: the first profile (the one the listening data went to) follows every existing feed via MinusPod; never raises."""
        try:
            if _migration_done(conn, gate):
                return
            conn.execute(
                """INSERT OR IGNORE INTO profile_follows (profile_id, podcast_id, route, created_at)
                   SELECT (SELECT MIN(id) FROM profiles), id, 'minuspod', ? FROM podcasts
                   WHERE (SELECT MIN(id) FROM profiles) IS NOT NULL""", (utc_now_iso(),))
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"First profile follows migration failed, retrying on the next start: {e}")

    def _listening_is_old_shape(self, conn) -> bool:
        """True when listening_progress exists without the profile_id column (a 2.x database)."""
        return (self._table_exists(conn, 'listening_progress')
                and 'profile_id' not in self._get_table_columns(conn, 'listening_progress'))

    def _copy_listening_table(self, conn, table: str, profile_id: int) -> None:
        """Copy one old listening table into <table>_new under profile_id and check the row count."""
        columns = _LISTENING_COPY_COLUMNS[table]
        conn.execute(f"DROP TABLE IF EXISTS {table}_new")
        conn.execute(TABLE_DDL[table].replace(f"IF NOT EXISTS {table} ", f"{table}_new ", 1))
        conn.execute(
            f"INSERT INTO {table}_new (profile_id, {columns}) SELECT ?, {columns} FROM {table}",  # noqa: S608
            (profile_id,))
        old = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608
        new = conn.execute(f"SELECT COUNT(*) FROM {table}_new").fetchone()[0]  # noqa: S608
        if old != new:
            raise RuntimeError(f"{table}: copied {new} of {old} rows")
        conn.execute(f"DROP TABLE {table}")
        conn.execute(f"ALTER TABLE {table}_new RENAME TO {table}")

    def _listening_per_profile_steps(self, conn) -> None:
        """The rebuild itself, run inside one open transaction; any exception leaves the caller to roll back."""
        profile_id = conn.execute("SELECT MIN(id) FROM profiles").fetchone()[0]
        old_totals = conn.execute(
            "SELECT live_items, live_bytes, total_items, stats_rows FROM listening_totals WHERE id = 1").fetchone()
        library = conn.execute("SELECT value FROM settings WHERE key = 'listening_library_id'").fetchone()
        for name in LISTENING_TOTALS_TRIGGERS:
            conn.execute(f"DROP TRIGGER IF EXISTS {name}")
        for table in _LISTENING_COPY_COLUMNS:
            self._copy_listening_table(conn, table, profile_id)
        conn.execute("DROP TABLE IF EXISTS listening_totals_new")
        conn.execute(TABLE_DDL['listening_totals'].replace("IF NOT EXISTS listening_totals ", "listening_totals_new ", 1))
        conn.execute(
            "INSERT INTO listening_totals_new (profile_id, live_items, live_bytes, total_items, stats_rows) "
            "SELECT ?, COUNT(value), COALESCE(SUM(length(CAST(value AS BLOB))), 0), COUNT(*), "
            "(SELECT COUNT(*) FROM listening_statistics) FROM listening_items", (profile_id,))
        new_totals = conn.execute(
            "SELECT live_items, live_bytes, total_items, stats_rows FROM listening_totals_new").fetchone()
        if old_totals is not None and tuple(old_totals) != tuple(new_totals):
            logger.warning(f"Migration: listening totals were {tuple(old_totals)}, recomputed as {tuple(new_totals)}")
        conn.execute("DROP TABLE listening_totals")
        conn.execute("ALTER TABLE listening_totals_new RENAME TO listening_totals")
        for name in ('idx_listening_progress_seq', 'idx_listening_statistics_seq', 'idx_listening_items_seq'):
            conn.execute(f"DROP INDEX IF EXISTS {name}")
        for statement in LISTENING_INDEX_SQL + tuple(LISTENING_TOTALS_TRIGGERS.values()):
            conn.execute(statement)
        if library is not None:
            conn.execute("UPDATE profiles SET listening_library_id = ? WHERE id = ? AND listening_library_id IS NULL",
                         (library['value'], profile_id))
            conn.execute("DELETE FROM settings WHERE key = 'listening_library_id'")

    def _run_listening_per_profile(self, conn, gate='listening_per_profile_v1'):
        """One-shot: move the listening tables to one set of rows per profile, all under the first profile, after a backup."""
        if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone():
            return
        if not self._listening_is_old_shape(conn):
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
            return
        if conn.execute("SELECT MIN(id) FROM profiles").fetchone()[0] is None:
            raise RuntimeError("Listening migration needs a profile to own the existing rows, and there is none")
        conn.commit()
        stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
        backup = Path(self.data_dir) / "backups" / f"pre-3.0-migration-{stamp}-{os.getpid()}-{uuid.uuid4().hex[:6]}.db"
        try:
            snapshot_database(self, backup)
        except OSError as e:
            logger.error(f"Listening migration stopped before changing anything: backup failed: {e}")
            raise
        logger.info(f"Migration: listening tables per profile, database backed up to {backup}")
        # Foreign-key enforcement can only change outside a transaction.
        conn.execute("PRAGMA foreign_keys = OFF")
        try:
            conn.execute("BEGIN IMMEDIATE")
            self._listening_per_profile_steps(conn)
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"Listening migration failed and was rolled back, the old tables are unchanged. "
                         f"The pre-migration backup is {backup}: {e}")
            raise
        finally:
            conn.execute("PRAGMA foreign_keys = ON")
        for table in _LISTENING_COPY_COLUMNS:
            bad = conn.execute(f"PRAGMA foreign_key_check({table})").fetchall()
            if bad:
                logger.warning(f"Migration: {len(bad)} row(s) in {table} reference a missing feed or profile")

    def _run_trim_podcast_network_id_overrides(self, conn, gate='trim_podcast_network_id_overrides'):
        """One-shot: trim padded podcasts.network_id_override values and null blank ones; never raises."""
        try:
            if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone():
                return
            # Same rule as the write path (normalize_network_id): str.strip, not SQL TRIM
            changes = [(normalize_network_id(row['network_id_override']), row['id']) for row in conn.execute(
                "SELECT id, network_id_override FROM podcasts WHERE network_id_override IS NOT NULL").fetchall()
                if normalize_network_id(row['network_id_override']) != row['network_id_override']]
            conn.executemany("UPDATE podcasts SET network_id_override = ? WHERE id = ?", changes)
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"Feed network override trim failed, retrying on the next start: {e}")

    def _run_fingerprint_matches_drop_vanished_episodes(
            self, conn, gate='fingerprint_matches_drop_vanished_episodes'):
        """One-shot: delete match rows whose episode no longer exists; never raises."""
        try:
            if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone():
                return
            removed = delete_matches_for_missing_episodes(conn)
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
            logger.info(f"Migration: removed {removed} fingerprint match row(s) of deleted episodes")
        except Exception as e:
            conn.rollback()
            logger.error(f"Dropping match history of deleted episodes failed, retrying on the next start: {e}")

    def _run_trim_pattern_network_ids(self, conn, gate='trim_pattern_network_ids'):
        """One-shot: trim padded ad_patterns.network_id values and null blank ones; never raises."""
        try:
            if _migration_done(conn, gate):
                return
            # str.strip, not SQL TRIM, so it matches the API's trim (no-break and other Unicode spaces)
            changes = [(stripped or None, row['id']) for row in conn.execute(
                "SELECT id, network_id FROM ad_patterns WHERE network_id IS NOT NULL").fetchall()
                if (stripped := row['network_id'].strip()) != row['network_id']]
            conn.executemany("UPDATE ad_patterns SET network_id = ? WHERE id = ?", changes)
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"Pattern network id trim failed, retrying on the next start: {e}")

    def _run_clear_non_positive_pattern_durations(self, conn,
                                                  gate='clear_non_positive_pattern_durations'):
        """One-shot: a zero, negative or infinite avg_duration, or samples with no average, reset to NULL and 0; never raises."""
        try:
            if _migration_done(conn, gate):
                return
            # 9e999 is +Infinity in SQLite; NaN is already stored as NULL.
            where = "avg_duration <= 0 OR avg_duration = 9e999 OR (avg_duration IS NULL AND duration_samples > 0)"
            ids = [r['id'] for r in conn.execute(
                f"SELECT id FROM ad_patterns WHERE {where}").fetchall()]  # noqa: S608
            conn.execute(
                f"UPDATE ad_patterns SET avg_duration = NULL, duration_samples = 0 WHERE {where}")  # noqa: S608
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
            if ids:
                logger.info(f"Cleared a non-positive avg_duration on {len(ids)} ad_patterns rows (first ids {ids[:20]})")
        except Exception as e:
            conn.rollback()
            logger.error(f"Pattern duration clear failed, retrying on the next start: {e}")

    def _run_sponsorblock_terminal_clear_next_check(self, conn):
        """One-shot: terminal SponsorBlock rows left armed by older builds stop being polled."""
        gate = 'sponsorblock_terminal_clear_next_check'
        if _migration_done(conn, gate):
            return
        if not self._table_exists(conn, 'episodes'):
            return
        conn.execute("UPDATE episodes SET sb_next_check_at = NULL "
                     "WHERE sb_state IN ('done', 'llm', 'exhausted') AND sb_next_check_at IS NOT NULL")
        conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (gate,))
        conn.commit()

    def _run_sponsorblock_arm_done_rechecks(self, conn):
        """One-shot: seed the seen set of cut episodes, then start their re-checks inside the watch window.

        The watch interval and ceiling are global only (no per-feed override exists), so one settings read covers every feed.
        """
        gate = 'sponsorblock_arm_done_rechecks'
        if _migration_done(conn, gate):
            return
        if not self._table_exists(conn, 'episodes'):
            return

        conn.execute("UPDATE episodes SET sb_seen_uuids = sb_segment_uuids "
                     "WHERE sb_state = 'done' AND sb_seen_uuids IS NULL AND sb_segment_uuids IS NOT NULL")

        def setting(key, default):
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return row['value'] if row and row['value'] is not None else default

        if str(setting('youtube_sb_recheck_enabled', 'true')).strip().lower() in ('true', '1', 'yes', 'on'):
            try:
                interval, max_days = (int(setting('youtube_sb_watch_interval_hours', 6)),
                                      int(setting('youtube_sb_watch_max_days', 7)))
            except ValueError:
                interval, max_days = 6, 7
            armed = arm_done_rechecks(conn, utc_now(), interval, max_days)
            if armed:
                logger.info(f"Armed a SponsorBlock re-check on {armed} cut episode(s) inside the watch window")
        conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (gate,))
        conn.commit()

    def _run_review_prompt_fingerprint_wording(self, conn):
        """One-shot: swap the stale "projected lengths" sentence in a stored review prompt."""
        gate = 'review_prompt_fingerprint_measured'
        if _migration_done(conn, gate):
            return
        row = conn.execute("SELECT value FROM settings WHERE key = 'review_prompt'").fetchone()
        if row and _OLD_FINGERPRINT_SENTENCE in (row['value'] or ''):
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = 'review_prompt'",
                (row['value'].replace(_OLD_FINGERPRINT_SENTENCE, _NEW_FINGERPRINT_SENTENCE),))
        conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (gate,))
        conn.commit()

    def _run_retag_network_cue_templates(self, conn):
        """Re-tag network-scope cue templates to their owning feed's current
        effective network; an empty effective network demotes to podcast scope."""
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'retag_network_cue_templates_2980'"
        ).fetchone()
        if gate is not None:
            return

        rows = conn.execute(
            """SELECT t.id, t.network_id,
                      COALESCE(NULLIF(p.network_id_override, ''), p.network_id) AS effective
               FROM audio_cue_templates t
               JOIN podcasts p ON p.id = t.podcast_id
               WHERE t.scope = 'network'"""
        ).fetchall()
        moved = demoted = 0
        for row in rows:
            effective = row['effective']
            if effective == row['network_id']:
                continue
            if effective:
                conn.execute(
                    "UPDATE audio_cue_templates SET network_id = ? WHERE id = ?",
                    (effective, row['id']))
                moved += 1
            else:
                conn.execute(
                    "UPDATE audio_cue_templates SET scope = 'podcast', network_id = NULL "
                    "WHERE id = ?", (row['id'],))
                demoted += 1
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name) VALUES "
            "('retag_network_cue_templates_2980')")
        conn.commit()
        if moved or demoted:
            logger.info(
                "Migration: re-tagged %d and demoted %d network cue template(s) "
                "to match their owning feed's current network", moved, demoted)

    @staticmethod
    def _legacy_resolve_ad_chapter_categories(raw_json, baseline):
        """Frozen copy of the retired resolve_ad_chapter_categories_map;
        keeps this migration correct regardless of later cleanup."""
        merged = dict(baseline)
        if not raw_json:
            return merged
        try:
            parsed = json.loads(raw_json)
        except (TypeError, ValueError):
            return merged
        if not isinstance(parsed, dict):
            return merged
        for cat, flag in parsed.items():
            if cat in merged and isinstance(flag, bool):
                merged[cat] = flag
        return merged

    def _run_mark_action_from_ad_chapters_migration(self, conn):
        """One-shot: folds the retired ad chapter enable/category toggles
        into the 'mark' segment action (spec 1.3); writes only when needed."""
        gate = 'mark_action_from_ad_chapters_v1'
        if conn.execute(
                "SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone():
            return
        if not (self._table_exists(conn, 'settings') and self._table_exists(conn, 'podcasts')):
            return

        global_enabled_pre = self.get_setting_bool('ad_chapters_enabled', False)
        legacy_default_categories = {
            cat: cat in ('sponsor', 'cross_promo') for cat in SEGMENT_CATEGORIES}
        global_categories_pre = self._legacy_resolve_ad_chapter_categories(
            self.get_setting('ad_chapter_categories'), legacy_default_categories)
        global_actions_pre = resolve_segment_category_actions_map(
            self.get_setting('segment_category_actions'))

        global_actions_post = dict(global_actions_pre)
        promoted = [
            cat for cat in SEGMENT_CATEGORIES
            if global_enabled_pre and global_actions_pre.get(cat) == 'keep'
            and global_categories_pre.get(cat)
        ]
        for cat in promoted:
            global_actions_post[cat] = 'mark'

        if promoted:
            conn.execute(
                """INSERT INTO settings (key, value, is_default, updated_at)
                   VALUES ('segment_category_actions', ?, 0,
                           strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                   ON CONFLICT(key) DO UPDATE SET value = excluded.value,
                     is_default = 0, updated_at = excluded.updated_at""",
                (json.dumps(global_actions_post),))

        rows = conn.execute(
            "SELECT slug, ad_chapters_enabled_override, "
            "ad_chapter_categories_override, segment_category_actions "
            "FROM podcasts"
        ).fetchall()

        feeds_marked = feeds_kept = 0
        for row in rows:
            podcast_row = dict(row)
            own_actions_raw = podcast_row['segment_category_actions']
            malformed = False
            try:
                own_actions = json.loads(own_actions_raw) if own_actions_raw else {}
                if not isinstance(own_actions, dict):
                    malformed = True
                    own_actions = {}
            except (TypeError, ValueError):
                malformed = True
                own_actions = {}

            enabled_override = podcast_row.get('ad_chapters_enabled_override')
            effective_enabled = (enabled_override == 'on' if enabled_override in ('on', 'off')
                                 else global_enabled_pre)
            effective_categories = self._legacy_resolve_ad_chapter_categories(
                podcast_row.get('ad_chapter_categories_override'), global_categories_pre)
            effective_actions = resolve_segment_category_actions_map(
                podcast_row.get('segment_category_actions'), baseline=global_actions_pre)

            new_overrides = {}
            for cat in SEGMENT_CATEGORIES:
                has_own_action = cat in own_actions and own_actions[cat] in SEGMENT_ACTIONS
                chaptered_pre = (effective_enabled
                                 and effective_actions.get(cat) == 'keep'
                                 and effective_categories.get(cat))
                if chaptered_pre:
                    if has_own_action or global_actions_post.get(cat) != 'mark':
                        new_overrides[cat] = 'mark'
                elif global_actions_post.get(cat) == 'mark' and not has_own_action:
                    new_overrides[cat] = 'keep'

            if new_overrides:
                merged = dict(own_actions)
                merged.update(new_overrides)
                if malformed:
                    logger.warning(
                        "Migration: feed %r had unparseable segment_category_actions "
                        "(%r); replacing with %r",
                        podcast_row['slug'], own_actions_raw, merged)
                self.update_podcast(podcast_row['slug'], conn=conn,
                                    segment_category_actions=json.dumps(merged))
                if 'mark' in new_overrides.values():
                    feeds_marked += 1
                if 'keep' in new_overrides.values():
                    feeds_kept += 1

        conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (gate,))
        conn.commit()
        if promoted or feeds_marked or feeds_kept:
            logger.info(
                "Migration: promoted %d global categor%s to mark, added an "
                "explicit mark override on %d feed(s) and an explicit keep "
                "override on %d feed(s)",
                len(promoted), 'y' if len(promoted) == 1 else 'ies',
                feeds_marked, feeds_kept)

    def _run_segment_override_actions_from_differential_migration(self, conn):
        """One-shot: a stored dai_differential_overrides_keep of false becomes the Inserted ads row
        'category' in the global segment_override_actions; writes only when needed.

        The switch had no per-feed form, so feeds are left alone. On or unset matches the row's
        default, remove.
        """
        gate = 'segment_override_actions_from_differential_v1'
        if conn.execute(
                "SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone():
            return
        if not self._table_exists(conn, 'settings'):
            return
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'dai_differential_overrides_keep'").fetchone()
        switched_off = row is not None and not coerce_bool_setting(row['value'])
        if switched_off:
            current = conn.execute(
                "SELECT value FROM settings WHERE key = 'segment_override_actions'").fetchone()
            overrides = resolve_segment_override_actions_map(current['value'] if current else None)
            overrides['inserted_ad'] = inserted_ad_row_for_legacy_switch(False)
            conn.execute(
                """INSERT INTO settings (key, value, is_default, updated_at)
                   VALUES ('segment_override_actions', ?, 0,
                           strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
                   ON CONFLICT(key) DO UPDATE SET value = excluded.value,
                     is_default = 0, updated_at = excluded.updated_at""",
                (json.dumps(overrides),))
        conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (gate,))
        conn.commit()
        if switched_off:
            logger.info(
                "Migration: dai_differential_overrides_keep was off; set the Inserted ads "
                "segment action override to 'category'")

    def _run_correct_opus48_token_cost(self, conn):
        """One-time correction of recorded Opus 4.8 (`claudeopus48`) token cost.

        Before the missing-default fix, Opus 4.8 calls prefix-matched `claudeopus4`
        (Opus 4.0) at 15/75 USD per Mtok instead of 5/25, over-booking
        `token_usage.total_cost` and the global `stats.total_llm_cost` ~3x.

        Gated by `schema_migrations`, once per database. Writes are absolute: the
        per-model row is set to the recomputed cost and, if a row was corrected, the
        global counter is reset to the sum of per-model rows (equal by construction),
        so a re-run (e.g. concurrent workers) gives the same result. A database that
        never used Opus 4.8 is untouched. No rows are deleted.
        """
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'correct_opus48_token_cost'"
        ).fetchone()
        if gate is not None:
            return

        from database.settings import DEFAULT_MODEL_PRICING

        info = DEFAULT_MODEL_PRICING['claude-opus-4-8']
        in_per_mtok = info['input']
        out_per_mtok = info['output']

        # Ensure the corrected pricing row exists regardless of whether a live
        # fetch has run; harmless if the live source already populated it.
        conn.execute(
            """INSERT INTO model_pricing
                   (model_id, match_key, raw_model_id, display_name,
                    input_cost_per_mtok, output_cost_per_mtok, source)
               VALUES ('claude-opus-4-8', 'claudeopus48', 'claude-opus-4-8', ?, ?, ?, 'default')
               ON CONFLICT(match_key) DO NOTHING""",
            (info['name'], in_per_mtok, out_per_mtok),
        )

        row = conn.execute(
            """SELECT total_input_tokens, total_output_tokens, total_cost
               FROM token_usage WHERE match_key = 'claudeopus48'"""
        ).fetchone()

        if row is not None:
            new_cost = (
                (row['total_input_tokens'] / 1_000_000) * in_per_mtok
                + (row['total_output_tokens'] / 1_000_000) * out_per_mtok
            )
            conn.execute(
                "UPDATE token_usage SET total_cost = ? WHERE match_key = 'claudeopus48'",
                (new_cost,),
            )
            # Reset the global counter to the sum of per-model rows (absolute, so re-runs
            # match). Only when an Opus 4.8 row was corrected; other databases keep their global.
            conn.execute(
                """UPDATE stats
                   SET value = (SELECT COALESCE(SUM(total_cost), 0) FROM token_usage)
                   WHERE key = 'total_llm_cost'"""
            )
            logger.info(
                "opus48-cost-fix: claudeopus48 total_cost %.6f -> %.6f "
                "(in=%s out=%s @ %s/%s per Mtok)",
                row['total_cost'], new_cost,
                row['total_input_tokens'], row['total_output_tokens'],
                in_per_mtok, out_per_mtok,
            )

        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name) VALUES "
            "('correct_opus48_token_cost')"
        )
        conn.commit()
        logger.info("opus48-cost-fix: complete")

    def _run_ad_chapter_title_defaults(self, conn):
        """2.96.9: move untouched ad chapter title defaults from the machine form
        to the readable {label} form. Customised rows (is_default = 0) are kept."""
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'ad_chapter_title_defaults_2969'"
        ).fetchone()
        if gate is not None:
            return
        for key, old, new in (
                ('ad_chapter_title_format', '[mp:{category}]', 'Ad: {label}'),
                ('ad_chapter_held_title_format', '[mp:{category}?]', 'Possible ad: {label}')):
            conn.execute(
                "UPDATE settings SET value = ? WHERE key = ? AND is_default = 1 AND value = ?",
                (new, key, old))
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name) VALUES "
            "('ad_chapter_title_defaults_2969')")
        conn.commit()

    def _run_redownload_stale_artwork(self, conn):
        """One-time artwork_cached clear so every cover re-downloads once (#596).

        The skipped changed-URL download left the new URL stored against the old
        image, so change detection cannot repair those feeds (the URL already matches).
        """
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'redownload_stale_artwork'"
        ).fetchone()
        if gate is not None:
            return

        cur = conn.execute(
            "UPDATE podcasts SET artwork_cached = 0 WHERE artwork_cached")
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name) VALUES "
            "('redownload_stale_artwork')"
        )
        conn.commit()
        logger.info(
            "Migration: queued %d feed(s) for one artwork re-download (#596)",
            cur.rowcount,
        )

    def _run_clear_seeded_model_defaults(self, conn):
        """One-time clear of unusable system-seeded model settings (2.86.4).

        Only clears a shipped Anthropic id left on a non-Anthropic provider,
        which can never resolve. A working default is left alone.
        """
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'clear_seeded_model_defaults'"
        ).fetchone()
        if gate is not None:
            return

        from config import PROVIDER_ANTHROPIC
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'llm_provider'"
        ).fetchone()
        provider = (row['value'] if row else None) or os.environ.get(
            'LLM_PROVIDER', PROVIDER_ANTHROPIC)

        cleared = []
        if provider != PROVIDER_ANTHROPIC:
            for key in ('claude_model', 'verification_model', 'chapters_model'):
                cur = conn.execute(
                    "DELETE FROM settings WHERE key = ? AND is_default = 1 "
                    "AND value LIKE 'claude-%'", (key,)
                )
                if cur.rowcount:
                    cleared.append(key)

        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name) VALUES "
            "('clear_seeded_model_defaults')"
        )
        conn.commit()
        logger.info(
            "Migration: cleared seeded model defaults for %s",
            ", ".join(cleared) if cleared else "none (nothing to clear)",
        )

    def _run_reindex_search_all_episode_statuses(self, conn, already_rebuilt: bool = False):
        """One-shot reindex of search_index to cover every episode status; skips the
        rebuild if this boot's auto-populate already did it."""
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'reindex_search_all_episode_statuses'"
        ).fetchone()
        if gate is not None:
            return

        count = 0 if already_rebuilt else self.rebuild_search_index()
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name) VALUES "
            "('reindex_search_all_episode_statuses')"
        )
        conn.commit()
        if already_rebuilt:
            logger.info("search-index-reindex: skipped, auto-populate already rebuilt it this boot")
        else:
            logger.info(f"search-index-reindex: complete, {count} row(s) indexed")

    def _run_youtube_drop_private_placeholders(self, conn, name='youtube_drop_private_placeholders',
                                               statuses=('discovered',)):
        """One-shot delete of YouTube rows in the given statuses titled with their bare video id."""
        if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (name,)).fetchone():
            return
        rows = conn.execute(
            "SELECT e.id, e.episode_id, p.slug FROM episodes e JOIN podcasts p ON p.id = e.podcast_id "  # noqa: S608
            f"WHERE e.status IN ({','.join('?' * len(statuses))}) AND e.title = e.youtube_video_id "
            "AND (e.description IS NULL OR e.description = '') AND p.feed_type = 'youtube' "
            "AND e.processed_at IS NULL",
            statuses
        ).fetchall()
        if rows:
            conn.executemany("DELETE FROM episodes WHERE id = ?", [(r['id'],) for r in rows])
            if self._table_exists(conn, 'search_index'):
                pairs = [(r['episode_id'], r['slug']) for r in rows]
                for start in range(0, len(pairs), _COLLAPSE_BATCH_ROWS):
                    self._delete_indexed_episodes(conn, pairs[start:start + _COLLAPSE_BATCH_ROWS])
            logger.info(f"youtube-private-placeholders: removed {len(rows)} placeholder episode(s)")
        conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (name,))
        conn.commit()

    def _run_oneoffs_artwork_backfill(self, conn, name='oneoffs_artwork_backfill'):
        """One-shot: give One-offs episodes that lost their thumbnail URL the video's standard one."""
        if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (name,)).fetchone():
            return
        rows = conn.execute(
            "SELECT e.id, e.youtube_video_id FROM episodes e JOIN podcasts p ON p.id = e.podcast_id "
            "WHERE p.feed_type = 'youtube' AND p.youtube_source_kind = 'oneoff' "
            "AND COALESCE(e.artwork_url, '') = '' AND COALESCE(e.youtube_video_id, '') != ''"
        ).fetchall()
        conn.executemany("UPDATE episodes SET artwork_url = ? WHERE id = ? AND COALESCE(artwork_url, '') = ''",
                         [(thumbnail_url(r['youtube_video_id']), r['id']) for r in rows])
        conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (name,))
        conn.commit()

    def _run_split_piece_bounds_repair(self, conn, name='split_piece_original_bounds_967'):
        """One-shot: rewrite split first-piece rows that recorded the whole pre-split span (#967)."""
        if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (name,)).fetchone():
            return
        stale = conn.execute(
            "SELECT id, podcast_id, episode_id, original_bounds, corrected_bounds, created_at "
            "FROM pattern_corrections WHERE correction_type = 'boundary_adjustment' "
            "AND podcast_id IS NOT NULL "
            "AND original_bounds IS NOT NULL AND corrected_bounds IS NOT NULL "
            "AND original_bounds != corrected_bounds").fetchall()
        fixed, skipped, episodes = 0, 0, set()
        for r in stale:
            orig, new = _parse_bounds(r['original_bounds']), _parse_bounds(r['corrected_bounds'])
            if not orig or not new:
                continue
            if (abs(new['start'] - orig['start']) > EDGE_TOLERANCE
                    or new['end'] >= orig['end'] - EDGE_TOLERANCE):
                continue
            running = new['end']
            later = conn.execute(
                "SELECT correction_type, corrected_bounds, created_at FROM pattern_corrections "
                "WHERE podcast_id = ? AND episode_id = ? AND id > ? ORDER BY id",
                (r['podcast_id'], r['episode_id'], r['id'])).fetchall()
            t0 = parse_iso_utc(r['created_at'])
            for piece in later:
                if piece['correction_type'] != 'create':
                    break
                t1 = parse_iso_utc(piece['created_at'])
                # A split writes its rows in one request; a later create is a separate action.
                if not t0 or not t1 or (t1 - t0).total_seconds() > _SPLIT_CHAIN_WINDOW_S:
                    break
                b = _parse_bounds(piece['corrected_bounds'])
                if not b or abs(b['start'] - running) > EDGE_TOLERANCE:
                    break
                running = b['end']
                if abs(running - orig['end']) <= EDGE_TOLERANCE:
                    break
            if abs(running - orig['end']) > EDGE_TOLERANCE:
                skipped += 1
                continue
            conn.execute("UPDATE pattern_corrections SET original_bounds = corrected_bounds WHERE id = ?",
                         (r['id'],))
            logger.info(f"split-piece-bounds-967: correction {r['id']} original "
                        f"{orig['start']:.1f}s-{orig['end']:.1f}s rewritten to "
                        f"{new['start']:.1f}s-{new['end']:.1f}s")
            fixed += 1
            episodes.add((r['podcast_id'], r['episode_id']))
        now = utc_now_iso()
        # mark_episode_pending_recut's stamp rule without its chapters-claim bump (this
        # startup migration runs while no chapters-only rebuild is running); keyed by
        # podcast_id here.
        for podcast_id, episode_id in episodes:
            conn.execute(
                "UPDATE episodes SET pending_recut_at = CASE WHEN status = 'processing' THEN ? "
                "ELSE COALESCE(pending_recut_at, ?) END WHERE episode_id = ? AND podcast_id = ?",
                (now, now, episode_id, podcast_id))
        conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (name,))
        conn.commit()
        logger.info(f"split-piece-bounds-967: repaired {fixed} correction row(s), left {skipped} "
                    f"narrowed row(s) unchanged (plain trims or no piece chain)")

    def _run_clear_pending_recut_without_audio(self, conn, name='clear_pending_recut_without_audio'):
        """One-shot: drop pending-recut stamps left on episodes whose audio was deleted."""
        if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (name,)).fetchone():
            return
        cleared = conn.execute(
            "UPDATE episodes SET pending_recut_at = NULL WHERE pending_recut_at IS NOT NULL "
            "AND status = 'discovered' AND processed_file IS NULL").rowcount
        conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (name,))
        conn.commit()
        logger.info(f"clear-pending-recut-without-audio: cleared {cleared} stale stamp(s)")

    def _run_reindex_search_plain_text(self, conn, already_rebuilt: bool = False,
                                       name: str = 'search_index_plain_text_2_100_12') -> bool:
        """One-shot rebuild so existing rows hold plain-text descriptions; skipped
        if this boot already rebuilt. Returns True when it rebuilt."""
        if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (name,)).fetchone():
            return False
        count = 0 if already_rebuilt else self.rebuild_search_index()
        conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (name,))
        conn.commit()
        logger.info(f"search-index-plain-text: complete, {count} row(s) indexed")
        return not already_rebuilt

    def _seed_model_settings_from_env(self, conn):
        """Seed an absent model row from OPENAI_MODEL (2.86.4).

        Runs every boot since a row can go absent again via reset or provider prune.
        A present row, whatever is_default is, is never touched.
        """
        env_model = os.environ.get('OPENAI_MODEL')
        if not env_model:
            return

        seeded = []
        for key in ('claude_model', 'verification_model', 'chapters_model'):
            cur = conn.execute(
                """INSERT INTO settings (key, value, is_default) VALUES (?, ?, 1)
                   ON CONFLICT(key) DO NOTHING""",
                (key, env_model),
            )
            if cur.rowcount:
                seeded.append(key)

        if seeded:
            conn.commit()
            logger.info(
                "Seeded %s from OPENAI_MODEL (row was absent)", ", ".join(seeded)
            )

    def _run_reset_legacy_skip_second_pass(self, conn):
        """One-time reset of `podcasts.skip_second_pass` values from the old column.

        The column shipped in 0.1.165, was orphaned in 0.1.242 and is reused by #599. An
        install from that window with it switched on would otherwise silently lose its
        verification pass on upgrade. Gated by `schema_migrations`; the write is absolute.
        """
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'reset_legacy_skip_second_pass'"
        ).fetchone()
        if gate is not None:
            return

        cur = conn.execute(
            "UPDATE podcasts SET skip_second_pass = 0 "
            "WHERE skip_second_pass IS NOT NULL AND skip_second_pass != 0"
        )
        if cur.rowcount:
            logger.info(
                "Migration: reset legacy skip_second_pass on %d feed(s) (#599)",
                cur.rowcount,
            )

        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name) VALUES "
            "('reset_legacy_skip_second_pass')"
        )
        conn.commit()

    def _run_feed_processing_defaults_migration(self, conn):
        """Preserve legacy differential choices as per-feed modes (#763)."""
        marker = 'feed_processing_defaults_763'
        if conn.execute(
                "SELECT 1 FROM schema_migrations WHERE name = ?", (marker,)).fetchone():
            return
        # Preserve legacy NULL as explicit auto. New feeds retain NULL and inherit.
        conn.execute(
            """UPDATE podcasts
               SET differential_fetch_mode = CASE
                   WHEN differential_fetch_enabled = 0 THEN 'off'
                   WHEN differential_fetch_enabled = 1 THEN 'on'
                   ELSE 'auto'
               END
             WHERE differential_fetch_mode IS NULL"""
        )
        conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (marker,))
        conn.commit()

    def _run_hold_for_review_upgrade_migration(self, conn):
        """Existing installs keep holding for review as an explicit value; fresh ones take the default."""
        marker = HOLD_FOR_REVIEW_UPGRADE_MARKER
        if _migration_done(conn, marker):
            return
        if not getattr(self, '_fresh_schema', False):
            # A seeded default row is overwritten; a value the operator already set is not.
            conn.execute(
                """INSERT INTO settings (key, value, is_default) VALUES ('hold_for_review', 'true', 0)
                   ON CONFLICT(key) DO UPDATE SET value = 'true', is_default = 0
                   WHERE settings.is_default = 1""")
        conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (marker,))
        conn.commit()

    def _run_backfill_credited_time_saved(self, conn):
        """One-time backfill of `episodes.credited_time_saved` (#727).

        The column landed as NULL, so a later run for an already-credited episode
        computed `delta = saving - 0` and credited it twice. Resets `total_time_saved`
        to the row sum to correct the inflation.
        """
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'backfill_credited_time_saved'"
        ).fetchone()
        if gate is not None:
            return

        cur = conn.execute(
            """UPDATE episodes SET credited_time_saved = original_duration - new_duration
               WHERE original_duration > 0 AND new_duration > 0
                 AND new_duration < original_duration"""
        )
        total = conn.execute(
            """SELECT COALESCE(SUM(original_duration - new_duration), 0) AS total
               FROM episodes
               WHERE original_duration > 0 AND new_duration > 0
                 AND new_duration < original_duration"""
        ).fetchone()['total']

        conn.execute(
            """INSERT INTO stats (key, value, updated_at) VALUES
                   ('total_time_saved', ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
               ON CONFLICT(key) DO UPDATE SET
                 value = excluded.value, updated_at = excluded.updated_at""",
            (total,)
        )
        if cur.rowcount:
            logger.info(
                "Migration: backfilled credited_time_saved on %d episode(s), "
                "total_time_saved reset to %.1f (#727)",
                cur.rowcount, total,
            )

        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name) VALUES "
            "('backfill_credited_time_saved')"
        )
        conn.commit()

    @staticmethod
    def _normalize_queue_published_at(conn) -> int:
        """Rewrite queue published_at values that are not canonical ISO; unreadable ones stay as they are."""
        fixed = 0
        for row in conn.execute(
            "SELECT id, published_at FROM auto_process_queue "
            "WHERE published_at IS NOT NULL AND published_at != '' "
            "AND published_at NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]T"
            "[0-9][0-9]:[0-9][0-9]:[0-9][0-9]Z'"
        ).fetchall():
            normalized = normalize_published_at(row['published_at'])
            if normalized != row['published_at']:
                conn.execute("UPDATE auto_process_queue SET published_at = ? WHERE id = ?",
                             (normalized, row['id']))
                fixed += 1
        return fixed

    def _run_requeue_rate_limit_held_episodes(self, conn):
        """One-time requeue of episodes a pre-2.96.2 rate-limit hold parked.

        Those holds set status 'deferred' (deferred_service 'llm_rate_limit') and closed
        the queue row; the hold now leaves episodes pending in place. Reopen each row
        (keeping priority and created_at) and set the episode back to pending. Gated by
        `schema_migrations`.
        """
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'requeue_rate_limit_held_episodes'"
        ).fetchone()
        if gate is not None:
            return

        held = "e.status = 'deferred' AND e.deferred_service = 'llm_rate_limit'"
        conn.execute(
            f"""INSERT INTO auto_process_queue
                   (podcast_id, episode_id, original_url, title, published_at,
                    description, priority, status, attempts, error_message)
                SELECT e.podcast_id, e.episode_id, e.original_url, e.title,
                       e.published_at, e.description, 0, 'pending', 0, NULL
                FROM episodes e WHERE {held}
                ON CONFLICT(podcast_id, episode_id) DO UPDATE SET
                  status = 'pending',
                  error_message = NULL,
                  updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')"""  # noqa: S608
        )
        cur = conn.execute(
            f"""UPDATE episodes SET
                  status = 'pending',
                  deferred_at = NULL,
                  deferred_service = NULL,
                  updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
                WHERE id IN (SELECT e.id FROM episodes e WHERE {held})"""  # noqa: S608
        )
        if cur.rowcount:
            logger.info(
                "Migration: returned %d rate-limit held episode(s) to the queue (#696)",
                cur.rowcount,
            )

        self._normalize_queue_published_at(conn)
        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name) VALUES "
            "('requeue_rate_limit_held_episodes')"
        )
        conn.commit()

    def _run_recompute_sonnet5_fable5_token_cost(self, conn):
        """One-time recompute of Sonnet 5 / Fable 5 token cost recorded as $0.

        These models had no default pricing row and no live fetch on unknown
        openai-compatible domains, so the lookup fell to the $0 path (third
        incident of the pricing-frozen class; see opus48-cost-fix and 1.0.79).
        Recompute `token_usage.total_cost` from DEFAULT_MODEL_PRICING for
        `claudesonnet5`/`claudefable5` rows with cost 0 and positive tokens, then reset
        the global counter to the sum of per-model rows.

        Gated by `schema_migrations`, once per database. Writes are absolute, so
        re-runs match. No rows are deleted.
        """
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'recompute_sonnet5_fable5_token_cost'"
        ).fetchone()
        if gate is not None:
            return

        from database.settings import DEFAULT_MODEL_PRICING

        targets = {
            'claudesonnet5': DEFAULT_MODEL_PRICING['claude-sonnet-5'],
            'claudefable5': DEFAULT_MODEL_PRICING['claude-fable-5'],
        }

        corrected_any = False
        for match_key, info in targets.items():
            in_per_mtok = info['input']
            out_per_mtok = info['output']

            # Ensure the pricing row exists regardless of live fetch state.
            model_id = 'claude-sonnet-5' if match_key == 'claudesonnet5' else 'claude-fable-5'
            conn.execute(
                """INSERT INTO model_pricing
                       (model_id, match_key, raw_model_id, display_name,
                        input_cost_per_mtok, output_cost_per_mtok, source)
                   VALUES (?, ?, ?, ?, ?, ?, 'default')
                   ON CONFLICT(match_key) DO NOTHING""",
                (model_id, match_key, model_id, info['name'], in_per_mtok, out_per_mtok),
            )

            # Recompute per model_id (PK) so sibling rows sharing this match_key
            # but with nonzero cost are never clobbered. opus48-cost-fix had the
            # same latent flaw; corrected pattern starts here.
            rows = conn.execute(
                """SELECT model_id, total_input_tokens, total_output_tokens, total_cost
                   FROM token_usage
                   WHERE match_key = ? AND total_cost = 0
                     AND (total_input_tokens > 0 OR total_output_tokens > 0)""",
                (match_key,),
            ).fetchall()

            for row in rows:
                new_cost = (
                    (row['total_input_tokens'] / 1_000_000) * in_per_mtok
                    + (row['total_output_tokens'] / 1_000_000) * out_per_mtok
                )
                conn.execute(
                    "UPDATE token_usage SET total_cost = ? WHERE model_id = ?",
                    (new_cost, row['model_id']),
                )
                corrected_any = True
                logger.info(
                    "sonnet5/fable5-cost-fix: %s total_cost %.6f -> %.6f "
                    "(in=%s out=%s @ %s/%s per Mtok)",
                    row['model_id'], row['total_cost'], new_cost,
                    row['total_input_tokens'], row['total_output_tokens'],
                    in_per_mtok, out_per_mtok,
                )

        if corrected_any:
            # Reset the global counter to the sum of per-model rows (absolute).
            conn.execute(
                """UPDATE stats
                   SET value = (SELECT COALESCE(SUM(total_cost), 0) FROM token_usage)
                   WHERE key = 'total_llm_cost'"""
            )

        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name) VALUES "
            "('recompute_sonnet5_fable5_token_cost')"
        )
        conn.commit()
        logger.info("sonnet5/fable5-cost-fix: complete")

    def _run_price_opus56_sonnet56_models(self, conn):
        """One-time: insert Opus 5.6 / Sonnet 5.6 pricing rows and re-price their $0 calls; gated by `schema_migrations`."""
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'price_opus56_sonnet56_models'"
        ).fetchone()
        if gate is not None:
            return

        from config import normalize_model_key
        from database.settings import DEFAULT_MODEL_PRICING

        corrected_any = False
        for model_id in ('claude-opus-5-6', 'claude-sonnet-5-6'):
            info = DEFAULT_MODEL_PRICING[model_id]
            match_key = normalize_model_key(model_id)
            conn.execute(
                """INSERT INTO model_pricing
                       (model_id, match_key, raw_model_id, display_name,
                        input_cost_per_mtok, output_cost_per_mtok, source)
                   VALUES (?, ?, ?, ?, ?, ?, 'default')
                   ON CONFLICT(match_key) DO NOTHING""",
                (model_id, match_key, model_id, info['name'], info['input'], info['output']),
            )
            rate = conn.execute(
                "SELECT input_cost_per_mtok, output_cost_per_mtok FROM model_pricing "
                "WHERE match_key = ?", (match_key,),
            ).fetchone()
            rows = conn.execute(
                """SELECT model_id, total_input_tokens, total_output_tokens
                   FROM token_usage
                   WHERE match_key = ? AND total_cost = 0
                     AND (total_input_tokens > 0 OR total_output_tokens > 0)""",
                (match_key,),
            ).fetchall()
            for row in rows:
                new_cost = (
                    (row['total_input_tokens'] / 1_000_000) * rate['input_cost_per_mtok']
                    + (row['total_output_tokens'] / 1_000_000) * rate['output_cost_per_mtok']
                )
                conn.execute(
                    "UPDATE token_usage SET total_cost = ? WHERE model_id = ?",
                    (new_cost, row['model_id']),
                )
                corrected_any = True
                logger.info("opus56/sonnet56 cost fix: %s total_cost 0 -> %.6f",
                            row['model_id'], new_cost)

        if corrected_any:
            conn.execute(
                """UPDATE stats
                   SET value = (SELECT COALESCE(SUM(total_cost), 0) FROM token_usage)
                   WHERE key = 'total_llm_cost'"""
            )

        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name) VALUES "
            "('price_opus56_sonnet56_models')"
        )
        conn.commit()

    def _run_backfill_history_ads_detected(self, conn):
        """One-shot correction of ``processing_history.ads_detected`` rows undercounted by the verification re-cut.

        Pre-2.5.28, ``_record_history_and_event`` recorded ``len(ads_to_remove)``
        (pass-1-after-reviewer only) and ignored ``verification_count``; the
        ``episodes`` table held the correct total via ``_persist_episode_state``.

        For each (podcast_id, episode_id), the latest history row is updated only when:
        - status='completed' (failed rows have ads_detected=0 by design)
        - a matching episode row exists
        - episode.ads_removed_secondpass > 0 (only verification re-cuts were undercounted)
        - history.ads_detected == episode.ads_removed_firstpass (the bug signature:
          history captured pass-1, the true total is firstpass + secondpass)
        - history.ads_detected != episode.ads_removed (skip rows already correct)

        Earlier history rows (prior reprocesses) are left alone since the episodes row
        keeps only the latest state. Gated by ``schema_migrations``; logs each update
        at INFO with before/after values.

        Race: two gunicorn workers can both pass the gate and run the idempotent UPDATE
        loop; ``INSERT OR IGNORE`` makes the second gate INSERT a no-op, so the only
        visible effect is duplicate log lines. Serializing with ``BEGIN IMMEDIATE``
        would conflict with Python's sqlite3 auto-begin under deferred isolation.
        """
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations "
            "WHERE name = 'backfill_history_ads_detected_for_verification'"
        ).fetchone()
        if gate is not None:
            return

        # Raw columns, no COALESCE: NULL comparisons are falsy in WHERE, so legacy rows
        # with NULL ads_removed/firstpass/secondpass are excluded, whereas COALESCE-to-0
        # would match them and overwrite ads_detected with 0.
        rows = conn.execute("""
            WITH ranked AS (
                SELECT h.id AS history_id,
                       h.podcast_id,
                       h.episode_id,
                       h.ads_detected AS old_ads_detected,
                       e.ads_removed AS true_total,
                       e.ads_removed_firstpass,
                       e.ads_removed_secondpass,
                       ROW_NUMBER() OVER (
                           PARTITION BY h.podcast_id, h.episode_id
                           ORDER BY h.processed_at DESC, h.id DESC
                       ) AS rn
                FROM processing_history h
                JOIN episodes e
                  ON e.podcast_id = h.podcast_id
                 AND e.episode_id = h.episode_id
                WHERE h.status = 'completed'
            )
            SELECT history_id, podcast_id, episode_id,
                   old_ads_detected, true_total,
                   ads_removed_firstpass, ads_removed_secondpass
            FROM ranked
            WHERE rn = 1
              AND ads_removed_secondpass > 0
              AND old_ads_detected = ads_removed_firstpass
              AND old_ads_detected != true_total
        """).fetchall()

        updated = 0
        for row in rows:
            conn.execute(
                "UPDATE processing_history SET ads_detected = ? WHERE id = ?",
                (row['true_total'], row['history_id']),
            )
            updated += 1
            logger.info(
                f"history-backfill: podcast_id={row['podcast_id']} "
                f"episode_id={row['episode_id']} "
                f"ads_detected {row['old_ads_detected']} -> {row['true_total']} "
                f"(firstpass={row['ads_removed_firstpass']} + "
                f"secondpass={row['ads_removed_secondpass']})"
            )

        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name) VALUES "
            "('backfill_history_ads_detected_for_verification')"
        )
        conn.commit()
        logger.info(f"history-backfill: complete, {updated} row(s) corrected")

    def _run_backfill_history_ads_detected_v2(self, conn):
        """v2 correction of ``processing_history.ads_detected``.

        v1 compared ``history.ads_detected`` to ``episodes.ads_removed_firstpass``, which
        is the pass-1 DETECTION count (pre-reviewer), not the post-reviewer CUTS the buggy
        2.5.27 writer captured. v1 therefore only matched episodes where the reviewer
        rejected zero ads; e.g. firstpass detection=10, reviewer kept 6, verification=2
        (total cuts=8) stayed at the wrong history value of 6.

        v2 derives pass-1 cuts as ``ads_removed - ads_removed_secondpass``, which equals
        the buggy writer's value however many ads the reviewer rejected or resurrected.

        Only the LATEST history row per episode is updated, and only when:
        - status='completed'
        - a matching episode row exists
        - ads_removed_secondpass > 0 (only verification re-cuts were undercounted)
        - history.ads_detected == ads_removed - ads_removed_secondpass
        - history.ads_detected != ads_removed (skips rows already correct or
          v1-corrected, which have ads_detected == ads_removed)

        Gated by the ``backfill_history_ads_detected_v2_postreviewer_cuts``
        ``schema_migrations`` row; v1's gate stays set, so v1 never re-runs.
        """
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations "
            "WHERE name = 'backfill_history_ads_detected_v2_postreviewer_cuts'"
        ).fetchone()
        if gate is not None:
            return

        # Raw columns, no COALESCE: NULL comparisons are falsy in WHERE, so legacy rows
        # with NULL ads_removed/firstpass/secondpass are excluded, whereas COALESCE-to-0
        # would match them and overwrite ads_detected with 0.
        rows = conn.execute("""
            WITH ranked AS (
                SELECT h.id AS history_id,
                       h.podcast_id,
                       h.episode_id,
                       h.ads_detected AS old_ads_detected,
                       e.ads_removed AS true_total,
                       e.ads_removed_firstpass,
                       e.ads_removed_secondpass,
                       (e.ads_removed - e.ads_removed_secondpass) AS pass1_cuts,
                       ROW_NUMBER() OVER (
                           PARTITION BY h.podcast_id, h.episode_id
                           ORDER BY h.processed_at DESC, h.id DESC
                       ) AS rn
                FROM processing_history h
                JOIN episodes e
                  ON e.podcast_id = h.podcast_id
                 AND e.episode_id = h.episode_id
                WHERE h.status = 'completed'
            )
            SELECT history_id, podcast_id, episode_id,
                   old_ads_detected, true_total,
                   ads_removed_firstpass, ads_removed_secondpass, pass1_cuts
            FROM ranked
            WHERE rn = 1
              AND ads_removed_secondpass > 0
              AND old_ads_detected = pass1_cuts
              AND old_ads_detected != true_total
        """).fetchall()

        updated = 0
        for row in rows:
            conn.execute(
                "UPDATE processing_history SET ads_detected = ? WHERE id = ?",
                (row['true_total'], row['history_id']),
            )
            updated += 1
            logger.info(
                f"history-backfill-v2: podcast_id={row['podcast_id']} "
                f"episode_id={row['episode_id']} "
                f"ads_detected {row['old_ads_detected']} -> {row['true_total']} "
                f"(pass1_cuts={row['pass1_cuts']} = "
                f"total {row['true_total']} - secondpass {row['ads_removed_secondpass']}; "
                f"firstpass_detection={row['ads_removed_firstpass']})"
            )

        conn.execute(
            "INSERT OR IGNORE INTO schema_migrations (name) VALUES "
            "('backfill_history_ads_detected_v2_postreviewer_cuts')"
        )
        conn.commit()
        logger.info(f"history-backfill-v2: complete, {updated} row(s) corrected")

    def _run_env_backed_settings_migration(self, conn):
        """One-shot corrective pass + per-boot resync for env-backed settings.

        Three steps, in order:

        1. Log every registered key's current state at INFO as a recoverable trail.
        2. If the ``env_backed_settings_correct_flags`` migration row is absent, run the
           corrective pass once: where a row exists with ``is_default=1`` and a stored
           value differing from the validated env value, flip ``is_default`` to 0 and
           keep the value. This pass never writes a value, so no data is lost.
        3. Per-boot resync: insert a missing row from env with ``is_default=1``; if a
           row has ``is_default=1`` and differs from env, update the value (env changed
           since last boot, so it is the canonical default).

        ``schema_migrations`` is created at the top of
        ``_run_schema_migrations`` before this helper runs.
        """
        from config import ENV_BACKED_SETTINGS, resolve_env_backed_default

        # Step 1: audit log.
        for db_key, _env_var, _fallback, _validator in ENV_BACKED_SETTINGS:
            env_value = resolve_env_backed_default(db_key)
            row = conn.execute(
                "SELECT value, is_default FROM settings WHERE key = ?",
                (db_key,),
            ).fetchone()
            if row is None:
                logger.info(
                    "env-backed-settings audit: key=%s row=absent env=%s",
                    db_key, env_value,
                )
            else:
                value = row['value'] if isinstance(row, sqlite3.Row) else row[0]
                is_default = row['is_default'] if isinstance(row, sqlite3.Row) else row[1]
                match = (value == env_value)
                logger.info(
                    "env-backed-settings audit: key=%s value=%s is_default=%s env=%s match=%s",
                    db_key, value, is_default, env_value, match,
                )

        fallback_by_key = {k: fb for k, _e, fb, _v in ENV_BACKED_SETTINGS}

        def _corrective_pass(keys, marker):
            """One-shot: an is_default=1 row diverging from both the env value and the registry
            fallback is a past customization from before flag discipline; flip the flag, keep the
            value.

            A row still holding the fallback is a schema-seeded default; leaving
            it is_default=1 lets an env var set at the upgrade boot apply via the
            resync. Never writes a value, so no data is lost."""
            gate = conn.execute(
                "SELECT 1 FROM schema_migrations WHERE name = ?", (marker,)
            ).fetchone()
            if gate is not None:
                return
            for db_key in keys:
                env_value = resolve_env_backed_default(db_key)
                row = conn.execute(
                    "SELECT value, is_default FROM settings WHERE key = ?",
                    (db_key,),
                ).fetchone()
                if row is None:
                    continue
                value = row['value'] if isinstance(row, sqlite3.Row) else row[0]
                is_default = row['is_default'] if isinstance(row, sqlite3.Row) else row[1]
                if is_default and value != env_value and value != fallback_by_key.get(db_key):
                    conn.execute(
                        "UPDATE settings SET is_default = 0 WHERE key = ?",
                        (db_key,),
                    )
                    logger.info(
                        "env-backed-settings corrective: key=%s value=%s flagged is_default=0 (was 1, env=%s)",
                        db_key, value, env_value,
                    )
            conn.execute(
                "INSERT INTO schema_migrations (name) VALUES (?)", (marker,)
            )

        # Step 2: one-shot corrective flag passes, tracked per key so a key added in any
        # future release gets exactly-once protection with no new group gate. The legacy
        # group markers (2.5.23 v1, #491-consolidation v2) cover their frozen key snapshots.
        _V1_KEYS = ('llm_provider', 'audio_bitrate', 'skip_flac_compression',
                    'ad_detection_parallel_windows', 'ad_reviewer_parallel_ads')
        _V2_KEYS = ('max_artwork_bytes', 'max_rss_bytes', 'max_audio_download_mb',
                    'auto_process_enabled', 'feed_auth_enabled',
                    'artwork_watermark_enabled')
        covered_v1 = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'env_backed_settings_correct_flags'"
        ).fetchone() is not None
        covered_v2 = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'env_backed_settings_correct_flags_v2'"
        ).fetchone() is not None
        for db_key, _env_var, _fallback, _validator in ENV_BACKED_SETTINGS:
            marker = f'env_backed_corrective:{db_key}'
            if conn.execute(
                "SELECT 1 FROM schema_migrations WHERE name = ?", (marker,)
            ).fetchone() is not None:
                continue
            already_covered = ((covered_v1 and db_key in _V1_KEYS)
                               or (covered_v2 and db_key in _V2_KEYS))
            if not already_covered:
                _corrective_pass((db_key,), marker)
            else:
                conn.execute(
                    "INSERT INTO schema_migrations (name) VALUES (?)", (marker,)
                )
        # Keep inserting the group markers on fresh DBs so a downgrade to an
        # older build does not re-run its group pass.
        for legacy_marker in ('env_backed_settings_correct_flags',
                              'env_backed_settings_correct_flags_v2'):
            if conn.execute(
                "SELECT 1 FROM schema_migrations WHERE name = ?", (legacy_marker,)
            ).fetchone() is None:
                conn.execute(
                    "INSERT INTO schema_migrations (name) VALUES (?)", (legacy_marker,)
                )

        # Step 3: per-boot resync (also inserts missing rows for new keys).
        for db_key, env_var, _fallback, validator in ENV_BACKED_SETTINGS:
            raw_env = os.environ.get(env_var)
            if raw_env is not None and validator is not None and not validator(raw_env):
                logger.warning(
                    "env-backed-settings: %s=%r is not a recognized value for "
                    "%s; falling back to the registry default",
                    env_var, raw_env, db_key,
                )
            env_value = resolve_env_backed_default(db_key)
            row = conn.execute(
                "SELECT value, is_default FROM settings WHERE key = ?",
                (db_key,),
            ).fetchone()
            if row is None:
                conn.execute(
                    """INSERT INTO settings (key, value, is_default)
                       VALUES (?, ?, 1)""",
                    (db_key, env_value),
                )
                logger.info(
                    "env-backed-settings seed: key=%s value=%s is_default=1",
                    db_key, env_value,
                )
                continue
            value = row['value'] if isinstance(row, sqlite3.Row) else row[0]
            is_default = row['is_default'] if isinstance(row, sqlite3.Row) else row[1]
            if is_default and value != env_value:
                conn.execute(
                    "UPDATE settings SET value = ? WHERE key = ?",
                    (env_value, db_key),
                )
                logger.info(
                    "env-backed-settings resync: key=%s %s -> %s (is_default=1)",
                    db_key, value, env_value,
                )

        # One-shot for the stage-tunable precedence flip (env-wins to DB-wins, #491): a row
        # an env var was masking would otherwise silently take effect at upgrade. Adopt
        # the winning env value so the effective tunable is unchanged; operators can edit
        # or reset it in Settings.
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'stage_tunables_adopt_env'"
        ).fetchone()
        if gate is None:
            from config import STAGE_TUNABLE_DEFAULTS, STAGE_TUNABLE_ENV_VARS, STAGE_TUNABLE_ENV_ALIASES
            for key in STAGE_TUNABLE_DEFAULTS:
                env_val = os.environ.get(STAGE_TUNABLE_ENV_VARS[key])
                if env_val is None:
                    alias = STAGE_TUNABLE_ENV_ALIASES.get(key)
                    if alias:
                        env_val = os.environ.get(alias)
                if env_val is None or env_val.strip() == "":
                    continue
                row = conn.execute(
                    "SELECT value FROM settings WHERE key = ?", (key,)
                ).fetchone()
                if row is None:
                    continue
                value = row['value'] if isinstance(row, sqlite3.Row) else row[0]
                if value is not None and str(value).strip() != "" and str(value) != env_val:
                    conn.execute(
                        "UPDATE settings SET value = ?, is_default = 0 WHERE key = ?",
                        (env_val, key),
                    )
                    logger.info(
                        "stage-tunable adopt-env: key=%s %s -> %s (env was winning pre-2.50.0)",
                        key, value, env_val,
                    )
            conn.execute(
                "INSERT INTO schema_migrations (name) VALUES ('stage_tunables_adopt_env')"
            )

        conn.commit()

    def _normalize_community_scope(self, conn):
        """Set scope='global' on every source=community pattern; clear
        podcast_id / network_id since they were stripped on export. Stamped
        via `community_scope_revision` so this runs once per database."""
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'community_scope_revision'"
        ).fetchone()
        if row and row['value'] == '1':
            return
        cursor = conn.execute(
            "UPDATE ad_patterns SET scope = 'global', podcast_id = NULL, "
            "network_id = NULL WHERE source = 'community' AND "
            "(scope != 'global' OR podcast_id IS NOT NULL OR network_id IS NOT NULL)"
        )
        repaired = cursor.rowcount
        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, updated_at) "
            "VALUES ('community_scope_revision', '1', strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))"
        )
        conn.commit()
        if repaired:
            logger.info(f"Normalized scope=global on {repaired} community pattern rows")

    def _reencode_double_encoded_variants(self, conn) -> list[int]:
        """Rewrite string-wrapped intro/outro_variants to plain JSON lists; returns the ids changed."""
        repaired = []
        for r in conn.execute(
                "SELECT id, intro_variants, outro_variants FROM ad_patterns").fetchall():
            updates = {}
            for col in ('intro_variants', 'outro_variants'):
                fixed = _unwrap_encoded_list(r[col])
                if fixed is not None:
                    updates[col] = fixed
            if updates:
                conn.execute(
                    f"UPDATE ad_patterns SET {', '.join(f'{k} = ?' for k in updates)} "  # noqa: S608
                    "WHERE id = ?", [*updates.values(), r['id']])
                repaired.append(r['id'])
        return repaired

    def _repair_double_encoded_variants(self, conn):
        """Unwrap string-encoded intro/outro_variants; reruns when `variant_reencode_revision` is not current."""
        row = conn.execute(
            "SELECT value FROM settings WHERE key = 'variant_reencode_revision'"
        ).fetchone()
        if row and row['value'] == _VARIANT_REENCODE_REVISION:
            return

        repaired = self._reencode_double_encoded_variants(conn)

        conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, updated_at) "
            "VALUES ('variant_reencode_revision', ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))",
            (_VARIANT_REENCODE_REVISION,)
        )
        conn.commit()
        if repaired:
            logger.info(f"Re-encoded intro/outro_variants on {len(repaired)} "
                        f"ad_patterns rows (first ids {repaired[:20]})")

    def _reseed_known_sponsors(self, conn):
        """One-shot v2.4.0 seed of known_sponsors from `src/seed_data/validator_known_sponsors.csv`.

        Updates on case-insensitive name match (preserving `id` for existing
        ad_patterns.sponsor_id FKs), inserts new rows and soft-deletes
        (is_active=0) sponsors absent from the CSV. Stamps `sponsor_seed_revision`
        so later boots at the same revision are a no-op.

        Afterwards the known_sponsors table is the classifier's source of truth; CSV edits reach only the
        readiness check (see `sponsor_seed()`). Bump SEED_REVISION only to replay the seed.
        """
        from utils.community_tags import sponsor_seed

        # Bump this when the seed CSV is replaced so the migration re-runs.
        SEED_REVISION = '2.4.0'
        try:
            current = conn.execute(
                "SELECT value FROM settings WHERE key = 'sponsor_seed_revision'"
            ).fetchone()
            if current and current['value'] == SEED_REVISION:
                return
        except Exception:
            # Settings table may not exist yet on a fresh-create path; carry on.
            pass

        seed = sponsor_seed()
        seed_names_lower = {row['name'].lower() for row in seed}

        # Build existing-name -> id map (case-insensitive)
        existing = conn.execute(
            "SELECT id, name FROM known_sponsors"
        ).fetchall()
        existing_by_lower = {row['name'].lower(): row['id'] for row in existing}

        updated = 0
        inserted = 0
        for row in seed:
            name = row['name']
            aliases_json = json.dumps(row['aliases'])
            existing_id = existing_by_lower.get(name.lower())
            if existing_id is not None:
                conn.execute(
                    "UPDATE known_sponsors SET aliases = ?, is_active = 1 "
                    "WHERE id = ?",
                    (aliases_json, existing_id),
                )
                updated += 1
            else:
                conn.execute(
                    "INSERT INTO known_sponsors (name, aliases, is_active) "
                    "VALUES (?, ?, 1)",
                    (name, aliases_json),
                )
                inserted += 1

        # Soft-delete orphans: existing sponsors not present in the seed.
        orphans = [
            row_id for lower, row_id in existing_by_lower.items()
            if lower not in seed_names_lower
        ]
        deactivated = 0
        for row_id in orphans:
            conn.execute(
                "UPDATE known_sponsors SET is_active = 0 WHERE id = ?",
                (row_id,),
            )
            deactivated += 1

        # Record the revision so this migration is a no-op next boot.
        conn.execute(
            "INSERT INTO settings (key, value, is_default) VALUES (?, ?, 0) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            ('sponsor_seed_revision', SEED_REVISION),
        )
        conn.commit()
        logger.info(
            f"Migration: sponsor seed v{SEED_REVISION} applied "
            f"({inserted} inserted, {updated} updated, {deactivated} deactivated)"
        )

    def _cleanup_zyn_cascade(self, conn):
        try:
            zyn_row = conn.execute(
                "SELECT id FROM known_sponsors WHERE LOWER(name) = 'zyn'"
            ).fetchone()
            if not zyn_row:
                return
            zyn_id = zyn_row['id']
            rows = conn.execute(
                "SELECT id, text_template FROM ad_patterns "
                "WHERE sponsor_id = ? AND text_template IS NOT NULL",
                (zyn_id,)
            ).fetchall()
            ids_to_clear = [
                row['id'] for row in rows
                if not re.search(r'\bZyn\b', row['text_template'] or '', re.IGNORECASE)
            ]
            if ids_to_clear:
                placeholders = ','.join('?' * len(ids_to_clear))
                conn.execute(
                    f"UPDATE ad_patterns SET sponsor_id = NULL WHERE id IN ({placeholders})",  # noqa: S608
                    ids_to_clear
                )
                conn.commit()
                logger.info(
                    f"Migration: cleared sponsor_id on {len(ids_to_clear)} "
                    f"patterns whose text does not contain 'Zyn'"
                )
        except Exception as e:
            logger.warning(f"Migration: Zyn cascade cleanup failed: {e}")

    def _cleanup_low_mention_patterns(self, conn):
        """Retire ad_patterns that are structurally false-positive-shaped.

        Two conservative retirement criteria:

        1. **Low-mention auto-created, never-matched**: sponsor in any variant appears
           <2 times in text_template AND created_by == 'auto' AND
           confirmation_count == 0 AND false_positive_count == 0. This is the Pattern
           #354 shape, a verification miss the LLM shouldn't have flagged. Patterns
           that matched real ads (`confirmation_count > 0`) are kept: a legitimate
           brand-once-mentioned ad is indistinguishable from a bad pattern that
           boosted its own confidence via the record_verification_misses path.

        2. **Structurally broken sponsor field**:
           - sponsor starts with a SPONSOR_REASONING_PREFIXES entry (e.g.
             "Inferred from ..." stored as the name); OR
           - sponsor ends with a known LLM-suffix tell (" brand", " pre-roll",
             " sponsor ad", " sponsor ad with URL", etc.); OR
           - sponsor stripped of whitespace differs from any known_sponsors row AND no
             variant appears in the template (the spaces-removed "acmebrand" shape).

        Reversible per row (`is_active=1`). Idempotent via the
        `low_mention_cleanup_revision` settings flag.
        """
        CLEANUP_REVISION = '2.5.13'
        try:
            current = conn.execute(
                "SELECT value FROM settings "
                "WHERE key = 'low_mention_cleanup_revision'"
            ).fetchone()
            if current and current['value'] == CLEANUP_REVISION:
                return
        except Exception:
            pass

        try:
            from brand_matchers import count_brand_occurrences
            from utils.constants import is_sponsor_reasoning_rationale
            SPONSOR_SUFFIX_TELLS = (
                ' brand',
                ' pre-roll',
                ' sponsor ad',
                ' sponsor ad with url',
                ' advertisement',
            )

            rows = conn.execute(
                "SELECT p.id, p.text_template, p.confirmation_count, "
                "p.false_positive_count, p.created_by, "
                "s.name, s.aliases "
                "FROM ad_patterns p "
                "JOIN known_sponsors s ON s.id = p.sponsor_id "
                "WHERE p.is_active = 1 "
                "AND p.text_template IS NOT NULL "
                "AND p.text_template != '' "
                "AND s.name IS NOT NULL"
            ).fetchall()

            # Build a set of canonical sponsor names (lowercased, with and
            # without whitespace) so the structural "whitespace-stripped
            # sponsor that no longer matches anything" rule can decide.
            known_canonicals = set()
            for s in conn.execute(
                "SELECT name FROM known_sponsors WHERE is_active = 1"
            ).fetchall():
                n = (s[0] or '').lower().strip()
                if not n:
                    continue
                known_canonicals.add(n)
                known_canonicals.add(n.replace(' ', ''))

            disabled = []
            for pid, text_template, conf_count, fp_count, created_by, sponsor_name, aliases in rows:
                sponsor_row = {'name': sponsor_name, 'aliases': aliases}
                occ = count_brand_occurrences(text_template, sponsor_row)
                sp_lower = (sponsor_name or '').lower().strip()

                reasons = []

                # Criterion 1: low-mention auto-created never-matched
                if (
                    occ < 2
                    and (created_by or '').lower() == 'auto'
                    and (conf_count or 0) == 0
                    and (fp_count or 0) == 0
                ):
                    reasons.append(
                        f"sponsor '{sponsor_name}' appears {occ}x in template, "
                        f"auto-created, never matched"
                    )

                # Criterion 2a: sponsor field looks like a reasoning sentence
                if is_sponsor_reasoning_rationale(sponsor_name):
                    reasons.append(
                        f"sponsor field looks like an LLM rationale: "
                        f"{sponsor_name[:60]!r}"
                    )

                # Criterion 2b: sponsor field has a known LLM suffix tell
                if any(sp_lower.endswith(suffix) for suffix in SPONSOR_SUFFIX_TELLS):
                    reasons.append(
                        f"sponsor field has an LLM-suffix tell: "
                        f"{sponsor_name!r}"
                    )

                # Criterion 2c: whitespace-stripped sponsor doesn't match any
                # known_sponsors row AND no variant appears in template
                # (the 'statefarm' shape).
                if (
                    sp_lower not in known_canonicals
                    and sp_lower.replace(' ', '') not in known_canonicals
                    and occ == 0
                ):
                    reasons.append(
                        f"sponsor '{sponsor_name}' is not canonical AND no "
                        f"variant appears in template"
                    )

                if reasons:
                    disabled.append((pid, sponsor_name, occ, '; '.join(reasons)))

            for pid, _sponsor_name, _occ, reason in disabled:
                conn.execute(
                    "UPDATE ad_patterns SET is_active = 0, "
                    "disabled_reason = ? WHERE id = ?",
                    (
                        f"2.5.13 cleanup: {reason}",
                        pid,
                    ),
                )
            conn.execute(
                "INSERT INTO settings (key, value, is_default) VALUES (?, ?, 0) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                ('low_mention_cleanup_revision', CLEANUP_REVISION),
            )
            conn.commit()
            if disabled:
                logger.info(
                    f"Migration: disabled {len(disabled)} ad_patterns "
                    f"(low-mention auto-created or structurally broken sponsor)"
                )
        except Exception as e:
            logger.warning(f"Migration: low-mention pattern cleanup failed: {e}")

    def _cleanup_multi_sponsor_patterns(self, conn):
        """Disable active ad_patterns whose text_template names two or more
        sponsors outside the pattern's declared sponsor row.

        A "kitchen-sink" template naming a half-dozen unrelated brands yields
        high-weight TF-IDF tokens for each and over-matches episodes mentioning a few.
        The 2.5.7 merge guard prevents new ones; this pass retires existing rows and is
        stamped via a settings flag so later boots skip the patterns x sponsors scan.
        """
        CLEANUP_REVISION = '2.5.7'
        try:
            current = conn.execute(
                "SELECT value FROM settings "
                "WHERE key = 'multi_sponsor_cleanup_revision'"
            ).fetchone()
            if current and current['value'] == CLEANUP_REVISION:
                return
        except Exception:
            pass
        try:
            rows = conn.execute(
                "SELECT id, name, aliases, is_active FROM known_sponsors "
                "WHERE is_active = 1"
            ).fetchall()
            sponsors = [
                {"id": r[0], "name": r[1], "aliases": r[2], "is_active": r[3]}
                for r in rows
            ]
            sponsor_by_id = {s["id"]: s for s in sponsors}

            patterns = conn.execute(
                "SELECT id, text_template, sponsor_id FROM ad_patterns "
                "WHERE is_active = 1 "
                "AND text_template IS NOT NULL AND text_template != ''"
            ).fetchall()

            disabled = []
            for pid, text_template, sponsor_id in patterns:
                row = sponsor_by_id.get(sponsor_id) if sponsor_id else None
                declared_lower = declared_sponsor_names_lower(row)
                foreign = find_foreign_sponsors(
                    text_template, declared_lower, sponsors, require_active=True
                )
                if len(foreign) >= 2:
                    disabled.append((pid, foreign[:5]))

            for pid, names in disabled:
                conn.execute(
                    "UPDATE ad_patterns SET is_active = 0, "
                    "disabled_reason = ? WHERE id = ?",
                    (
                        f"Multi-sponsor garbage (2.5.7 cleanup): "
                        f"foreign sponsors {names}",
                        pid,
                    ),
                )
            conn.execute(
                "INSERT INTO settings (key, value, is_default) VALUES (?, ?, 0) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                ('multi_sponsor_cleanup_revision', CLEANUP_REVISION),
            )
            conn.commit()
            if disabled:
                logger.info(
                    f"Migration: disabled {len(disabled)} multi-sponsor "
                    f"ad_patterns (threshold: 2+ foreign brands)"
                )
        except Exception as e:
            logger.warning(f"Migration: multi-sponsor pattern cleanup failed: {e}")

    def _migrate_ad_detection_max_tokens(self, conn):
        """Rename ad_detection_max_tokens -> detection_max_tokens.

        Idempotent: if the new key exists the old value is dropped, not overwritten
        onto it; if only the old exists its value is copied first. The old key is removed either way.
        """
        cursor = conn.execute(
            "SELECT value, is_default FROM settings WHERE key = ?",
            ('ad_detection_max_tokens',),
        )
        row = cursor.fetchone()
        if row is None:
            return
        old_value, old_is_default = row[0], row[1]
        inserted = conn.execute(
            "INSERT INTO settings (key, value, is_default) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO NOTHING",
            ('detection_max_tokens', old_value, old_is_default),
        )
        conn.execute(
            "DELETE FROM settings WHERE key = ?",
            ('ad_detection_max_tokens',),
        )
        conn.commit()
        if inserted.rowcount:
            logger.info(
                "Migrated settings key ad_detection_max_tokens -> detection_max_tokens"
            )
        else:
            logger.info(
                "Dropped legacy settings key ad_detection_max_tokens "
                "(detection_max_tokens already present)"
            )

    def _cleanup_zyn_ad_markers(self, conn):
        gate = 'cleanup_zyn_ad_markers_once'
        transaction_started = False
        try:
            if conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)
            ).fetchone() is not None:
                return
            conn.execute("BEGIN IMMEDIATE")
            transaction_started = True
            if conn.execute(
                    "SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)
            ).fetchone() is not None:
                conn.rollback()
                return
            rows = conn.execute(
                "SELECT episode_id, ad_markers_json, original_transcript_text "
                "FROM episode_details "
                "WHERE ad_markers_json IS NOT NULL AND ad_markers_json LIKE '%Zyn%'"
            ).fetchall()
            markers_cleared = 0
            episodes_touched = 0
            for row in rows:
                try:
                    markers = json.loads(row['ad_markers_json'])
                except (json.JSONDecodeError, TypeError):
                    continue
                if not isinstance(markers, list):
                    continue
                transcript = row['original_transcript_text'] or ''
                changed = False
                for marker in markers:
                    if not isinstance(marker, dict):
                        continue
                    sponsor = (marker.get('sponsor') or '').strip()
                    if sponsor.lower() != 'zyn':
                        continue
                    start = marker.get('start')
                    end = marker.get('end')
                    if not (isinstance(start, (int, float)) and isinstance(end, (int, float))):
                        continue
                    window_text = extract_text_in_range(transcript, float(start), float(end))
                    if re.search(r'\bZyn\b', window_text, re.IGNORECASE):
                        continue
                    marker['sponsor'] = None
                    reason = marker.get('reason') or ''
                    if 'Zyn' in reason:
                        marker['reason'] = (
                            re.sub(r'^\s*Zyn[:\s]*', '', reason).strip() or None
                        )
                    markers_cleared += 1
                    changed = True
                if changed:
                    conn.execute(
                        "UPDATE episode_details SET ad_markers_json = ? WHERE episode_id = ?",
                        (json.dumps(markers), row['episode_id'])
                    )
                    episodes_touched += 1
            conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
            if markers_cleared:
                logger.info(
                    f"Migration: cleared sponsor='Zyn' on {markers_cleared} ad markers "
                    f"across {episodes_touched} episodes whose detected text does not contain 'Zyn'"
                )
        except Exception as e:
            if transaction_started:
                conn.rollback()
            logger.warning(f"Migration: ad-marker Zyn cleanup failed: {e}")

    def _collapse_duplicate_ad_markers(self, conn):
        """One-shot: fold a second stored marker into the first when both are uncut and
        within BOUNDS_TOLERANCE_S, merging fields into the survivor. Gated by schema_migrations."""
        gate = conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = 'collapse_duplicate_ad_markers'"
        ).fetchone()
        if gate is not None:
            return
        try:
            markers_folded = 0
            episodes_touched = 0
            last_id = 0
            while True:
                # Paged by key, not a cursor, so interleaved writes never skip a row.
                # json_valid guards json_array_length, which raises on bad JSON.
                batch = conn.execute(
                    "SELECT episode_id, ad_markers_json FROM episode_details "
                    "WHERE episode_id > ? AND ad_markers_json IS NOT NULL "
                    "AND (CASE WHEN json_valid(ad_markers_json) "
                    "THEN json_array_length(ad_markers_json) ELSE 0 END) > 1 "
                    "ORDER BY episode_id LIMIT ?",
                    (last_id, _COLLAPSE_BATCH_ROWS)
                ).fetchall()
                if not batch:
                    break
                last_id = batch[-1]['episode_id']
                for row in batch:
                    # Contained per row: one malformed marker must not block the
                    # cleanup for every other episode on every boot.
                    try:
                        markers = json.loads(row['ad_markers_json'])
                        collapsed, folded = (
                            collapse_duplicate_markers(markers)
                            if isinstance(markers, list) else (markers, 0))
                    except Exception as e:
                        logger.warning(
                            f"Migration: duplicate ad-marker collapse skipped "
                            f"episode_id={row['episode_id']}: {e}")
                        continue
                    if not folded:
                        continue
                    conn.execute(
                        "UPDATE episode_details SET ad_markers_json = ? WHERE episode_id = ?",
                        (json.dumps(collapsed), row['episode_id'])
                    )
                    conn.execute(
                        "UPDATE episodes SET pending_review_count = ? WHERE id = ?",
                        (count_pending_review(collapsed), row['episode_id'])
                    )
                    markers_folded += folded
                    episodes_touched += 1
            conn.execute(
                "INSERT OR IGNORE INTO schema_migrations (name) VALUES "
                "('collapse_duplicate_ad_markers')"
            )
            conn.commit()
            logger.info(
                f"duplicate-ad-marker collapse: complete, {markers_folded} marker(s) "
                f"folded across {episodes_touched} episode(s)"
            )
        except Exception as e:
            # Discard the run's partial writes so the next migration's commit
            # cannot flush them. The gate stays unset, so this retries on the
            # next boot.
            conn.rollback()
            logger.warning(f"Migration: duplicate ad-marker collapse failed: {e}")

    def _backfill_correction_audio_duration(self, conn):
        """One-shot: stamp corrections with their episode's current original duration where unknown."""
        gate = 'pattern_corrections_audio_duration_backfill_once'
        if (not self._table_exists(conn, 'episodes')
                or conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone()):
            return
        conn.execute(
            "UPDATE pattern_corrections SET audio_duration = ("
            "SELECT e.original_duration FROM episodes e "
            "WHERE e.podcast_id = pattern_corrections.podcast_id "
            "AND e.episode_id = pattern_corrections.episode_id "
            "AND e.original_duration > 0) "
            "WHERE audio_duration IS NULL AND podcast_id IS NOT NULL AND episode_id IS NOT NULL"
        )
        conn.execute("INSERT INTO schema_migrations (name) VALUES (?)", (gate,))
        conn.commit()

    def _backfill_correction_origin(self, conn):
        """One-shot: set origin and source_hold_reason on confirms filed with the pass-2 snippet."""
        gate = 'backfill_correction_origin_once'
        if conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)
        ).fetchone():
            return
        try:
            rows = conn.execute(
                "SELECT id, text_snippet FROM pattern_corrections "
                "WHERE correction_type = 'confirm' AND origin = ? "
                "AND text_snippet LIKE ?",
                (CORRECTION_ORIGIN_USER, PASS2_AUTOAPPROVE_SNIPPET_PREFIX + '%')
            ).fetchall()
            tagged = 0
            for row in rows:
                snippet = row['text_snippet']
                # LIKE is case-insensitive; the writer's prefix is exact.
                if not snippet.startswith(PASS2_AUTOAPPROVE_SNIPPET_PREFIX):
                    continue
                reason = _AUTO_FILED_REASON_RE.match(
                    snippet[len(PASS2_AUTOAPPROVE_SNIPPET_PREFIX):])
                reason = reason and _LEGACY_SNIPPET_REASONS.get(reason.group(1), reason.group(1))
                conn.execute(
                    "UPDATE pattern_corrections SET origin = ?, "
                    "source_hold_reason = COALESCE(source_hold_reason, ?) WHERE id = ?",
                    (CORRECTION_ORIGIN_AUTO_PASS2, reason, row['id'])
                )
                tagged += 1
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
            if tagged:
                logger.info(f"Migration: tagged {tagged} auto-filed confirm correction(s) with origin")
        except Exception as e:
            # Gate stays unset, so this retries on the next boot.
            conn.rollback()
            logger.warning(f"Migration: correction origin backfill failed: {e}")

    def _repair_differential_source_hold_reason(self, conn):
        """One-shot: fix the short 'differential' reason the first origin backfill stored."""
        gate = 'repair_differential_source_hold_reason_once'
        if conn.execute(
            "SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)
        ).fetchone():
            return
        try:
            repaired = conn.execute(
                "UPDATE pattern_corrections SET source_hold_reason = ? "
                "WHERE source_hold_reason = 'differential'",
                (HOLD_REASON_DIFFERENTIAL_UNCORROBORATED,)
            ).rowcount
            conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
            conn.commit()
            if repaired:
                logger.info(f"Migration: repaired {repaired} correction hold reason(s)")
        except Exception as e:
            # Gate stays unset, so this retries on the next boot.
            conn.rollback()
            logger.warning(f"Migration: correction hold reason repair failed: {e}")

    def _migrate_fingerprint_cascade(self, conn):
        """2.88.2: give audio_fingerprints.pattern_id an FK with ON DELETE CASCADE.

        Two callers forgot to delete fingerprints by hand, so orphans kept matching
        audio with no pattern row left to disable. Orphans would fail the new
        constraint, so they are archived to `_orphaned_audio_fingerprints`, not
        dropped. The rebuild aborts and retries next startup if the copy loses a row.
        """
        # Databases from v0.1.107 already carry this constraint; v0.1.108 dropped
        # it from the DDL, which never rebuilds a table that already exists.
        if any(fk['table'] == 'ad_patterns' and fk['on_delete'] == 'CASCADE' for fk in
               conn.execute("PRAGMA foreign_key_list(audio_fingerprints)").fetchall()):
            return

        have = {r['name'] for r in conn.execute("PRAGMA table_info(audio_fingerprints)")}
        extra = [c for c in ('enabled', 'source_podcast_slug', 'source_episode_id',
                             'source_start', 'source_end') if c in have]
        select_cols = ', '.join(f"af.{c}" for c in
                                ['id', 'pattern_id', 'fingerprint', 'duration', 'created_at', *extra])
        orphans = conn.execute(
            f"""SELECT {select_cols}
               FROM audio_fingerprints af
               LEFT JOIN ad_patterns ap ON af.pattern_id = ap.id
               WHERE af.pattern_id IS NOT NULL AND ap.id IS NULL"""  # noqa: S608
        ).fetchall()
        if orphans:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS _orphaned_audio_fingerprints (
                       id INTEGER, pattern_id INTEGER, fingerprint BLOB, duration REAL,
                       created_at TEXT,
                       archived_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')))"""
            )
            archived = {r['name'] for r in
                        conn.execute("PRAGMA table_info(_orphaned_audio_fingerprints)")}
            types = {'enabled': 'INTEGER', 'source_podcast_slug': 'TEXT',
                     'source_episode_id': 'TEXT', 'source_start': 'REAL', 'source_end': 'REAL'}
            for col in extra:
                self._add_column_if_missing(conn, '_orphaned_audio_fingerprints', col,
                                            types[col], archived)
            cols = ['id', 'pattern_id', 'fingerprint', 'duration', 'created_at', *extra]
            conn.executemany(
                f"INSERT INTO _orphaned_audio_fingerprints ({', '.join(cols)}) "  # noqa: S608
                f"VALUES ({', '.join('?' * len(cols))})",
                [tuple(r[c] for c in cols) for r in orphans]
            )
            conn.execute(
                "DELETE FROM audio_fingerprints WHERE id IN "  # noqa: S608
                f"({','.join('?' * len(orphans))})", [r['id'] for r in orphans]
            )
        # Commit before touching the pragma: it is a no-op inside a transaction.
        conn.commit()

        expected = conn.execute("SELECT COUNT(*) FROM audio_fingerprints").fetchone()[0]
        try:
            conn.execute("PRAGMA foreign_keys = OFF")
            old_cols = [r['name'] for r in
                        conn.execute("PRAGMA table_info(audio_fingerprints)").fetchall()]
            conn.execute("DROP TABLE IF EXISTS audio_fingerprints_new")
            conn.execute("""
                CREATE TABLE audio_fingerprints_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pattern_id INTEGER UNIQUE REFERENCES ad_patterns(id) ON DELETE CASCADE,
                    fingerprint BLOB,
                    duration REAL,
                    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    enabled INTEGER NOT NULL DEFAULT 1,
                    source_podcast_slug TEXT,
                    source_episode_id TEXT,
                    source_start REAL,
                    source_end REAL
                )
            """)
            new_cols = [r['name'] for r in
                        conn.execute("PRAGMA table_info(audio_fingerprints_new)").fetchall()]
            cols_str = ', '.join(c for c in old_cols if c in new_cols)
            conn.execute(
                f"INSERT INTO audio_fingerprints_new ({cols_str}) "  # noqa: S608
                f"SELECT {cols_str} FROM audio_fingerprints"
            )
            copied = conn.execute(
                "SELECT COUNT(*) FROM audio_fingerprints_new").fetchone()[0]
            if copied != expected:
                conn.rollback()
                logger.error(
                    f"Fingerprint cascade migration: copy parity failed "
                    f"(expected {expected}, got {copied}); aborting. "
                    f"Re-run on next startup."
                )
                return

            conn.execute("DROP TABLE audio_fingerprints")
            conn.execute("ALTER TABLE audio_fingerprints_new RENAME TO audio_fingerprints")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_fingerprints_pattern "
                "ON audio_fingerprints(pattern_id)"
            )
            conn.commit()
            logger.info(
                f"Fingerprint cascade migration: completed ({expected} rows kept, "
                f"{len(orphans)} orphans archived to _orphaned_audio_fingerprints)"
            )
        except Exception:
            # Without this the rebuild stays open with the old table already
            # dropped, and the next migration's commit() finalises it.
            conn.rollback()
            raise
        finally:
            # Only lands outside a transaction, which every path above leaves.
            conn.execute("PRAGMA foreign_keys = ON")

    def _migrate_sponsor_fk(self, conn):
        """v2.2.0: Migrate ad_patterns.sponsor TEXT to sponsor_id FK.

        Steps, each idempotent:
          1. Add `ad_patterns.sponsor_id`, `ad_patterns.created_by`,
             `pattern_corrections.sponsor_id`.
          2. Dedup `known_sponsors` names differing only by case (keep lowest id).
          3. Snapshot `ad_patterns.sponsor` to a backup table.
          4. Backfill `ad_patterns.sponsor_id` via sponsor_normalize.
          5. Backfill `pattern_corrections.sponsor_id` from the joined ad_pattern.
          6. Verify: `PRAGMA foreign_key_check` empty and backfill count matches the snapshot.
          7. Drop `ad_patterns.sponsor` via table-recreation.
          8. Recreate `pattern_corrections` with the extended CHECK.
          9. Drop the backup table.

        If step 6 fails, destructive steps 7-9 are skipped; the new columns and backup
        table remain so the migration retries next startup with no data loss.
        """
        from sponsor_normalize import get_or_create_known_sponsor

        # 1. Add new columns (idempotent)
        ap_cols = self._get_table_columns(conn, 'ad_patterns')
        self._add_column_if_missing(
            conn, 'ad_patterns', 'sponsor_id',
            'INTEGER REFERENCES known_sponsors(id)', ap_cols
        )
        self._add_column_if_missing(
            conn, 'ad_patterns', 'created_by',
            "TEXT DEFAULT 'auto'", ap_cols
        )
        pc_cols = self._get_table_columns(conn, 'pattern_corrections')
        self._add_column_if_missing(
            conn, 'pattern_corrections', 'sponsor_id',
            'INTEGER REFERENCES known_sponsors(id)', pc_cols
        )

        # If the old text column is already gone, the destructive part of
        # the migration ran on a previous startup. Nothing to do.
        ap_cols = self._get_table_columns(conn, 'ad_patterns')
        if 'sponsor' not in ap_cols:
            return

        # 2. Dedup case-variant known_sponsors rows (lowest id wins)
        dupe_groups = conn.execute(
            """SELECT LOWER(name) AS lname, MIN(id) AS keep_id, COUNT(*) AS n
               FROM known_sponsors GROUP BY LOWER(name) HAVING n > 1"""
        ).fetchall()
        for row in dupe_groups:
            conn.execute(
                "DELETE FROM known_sponsors WHERE LOWER(name) = ? AND id <> ?",
                (row['lname'], row['keep_id'])
            )
        if dupe_groups:
            logger.info(
                f"Sponsor FK migration: deduped {len(dupe_groups)} "
                f"case-variant sponsor groups in known_sponsors"
            )

        # 3. Snapshot ad_patterns.sponsor before any destructive op
        backup_exists = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            ('_migration_backup_ad_patterns_sponsor',)
        ).fetchone() is not None
        current_nonnull = conn.execute(
            "SELECT COUNT(*) AS n FROM ad_patterns WHERE sponsor IS NOT NULL"
        ).fetchone()['n']
        if backup_exists:
            backup_n = conn.execute(
                "SELECT COUNT(*) AS n FROM _migration_backup_ad_patterns_sponsor"
            ).fetchone()['n']
            if backup_n != current_nonnull:
                logger.warning(
                    f"Sponsor FK migration: stale backup table "
                    f"(rows={backup_n}, live={current_nonnull}); recreating"
                )
                conn.execute("DROP TABLE _migration_backup_ad_patterns_sponsor")
                backup_exists = False
        if not backup_exists:
            conn.execute(
                """CREATE TABLE _migration_backup_ad_patterns_sponsor AS
                   SELECT id, sponsor FROM ad_patterns WHERE sponsor IS NOT NULL"""
            )
        snapshot_n = conn.execute(
            "SELECT COUNT(*) AS n FROM _migration_backup_ad_patterns_sponsor"
        ).fetchone()['n']

        # 4. Backfill ad_patterns.sponsor_id
        rows = conn.execute(
            """SELECT id, sponsor FROM ad_patterns
               WHERE sponsor IS NOT NULL AND sponsor_id IS NULL"""
        ).fetchall()
        for row in rows:
            sid = get_or_create_known_sponsor(self, row['sponsor'])
            if sid is None:
                logger.warning(
                    f"Sponsor FK migration: could not resolve sponsor "
                    f"{row['sponsor']!r} for ad_patterns.id={row['id']}; "
                    f"leaving sponsor_id NULL"
                )
                continue
            conn.execute(
                "UPDATE ad_patterns SET sponsor_id = ? WHERE id = ?",
                (sid, row['id'])
            )

        # 5. Backfill pattern_corrections.sponsor_id from the joined pattern row
        conn.execute(
            """UPDATE pattern_corrections SET sponsor_id = (
                   SELECT sponsor_id FROM ad_patterns
                   WHERE ad_patterns.id = pattern_corrections.pattern_id
               )
               WHERE pattern_id IS NOT NULL AND sponsor_id IS NULL"""
        )
        conn.commit()

        # 6. Verify
        fk_violations = conn.execute(
            "PRAGMA foreign_key_check(ad_patterns)"
        ).fetchall()
        fk_violations_pc = conn.execute(
            "PRAGMA foreign_key_check(pattern_corrections)"
        ).fetchall()
        if fk_violations or fk_violations_pc:
            logger.error(
                f"Sponsor FK migration: foreign_key_check failed; "
                f"ad_patterns violations={[dict(r) for r in fk_violations][:10]}, "
                f"pattern_corrections violations={[dict(r) for r in fk_violations_pc][:10]}; "
                f"aborting destructive steps. Re-run on next startup."
            )
            return
        backfilled_n = conn.execute(
            "SELECT COUNT(*) AS n FROM ad_patterns WHERE sponsor_id IS NOT NULL"
        ).fetchone()['n']
        if backfilled_n != snapshot_n:
            unresolved = conn.execute(
                """SELECT b.id, b.sponsor FROM _migration_backup_ad_patterns_sponsor b
                   LEFT JOIN ad_patterns ap ON ap.id = b.id
                   WHERE ap.sponsor_id IS NULL LIMIT 10"""
            ).fetchall()
            logger.error(
                f"Sponsor FK migration: backfill parity failed "
                f"(expected {snapshot_n}, got {backfilled_n}); "
                f"first unresolved rows: {[dict(r) for r in unresolved]}; "
                f"aborting destructive steps. Re-run on next startup."
            )
            return

        # 7-9. Destructive: recreate both tables, drop backup
        try:
            conn.execute("PRAGMA foreign_keys = OFF")

            self._drop_search_change_triggers(conn)

            # Drop the now-stale text-sponsor index before rebuilding the table
            conn.execute("DROP INDEX IF EXISTS idx_patterns_sponsor")

            # 7. Recreate ad_patterns without `sponsor` text column
            old_ap_cols = [
                r['name'] for r in conn.execute("PRAGMA table_info(ad_patterns)").fetchall()
            ]
            conn.execute("DROP TABLE IF EXISTS ad_patterns_new")
            conn.execute("""
                CREATE TABLE ad_patterns_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL CHECK(scope IN ('global', 'network', 'podcast')),
                    network_id TEXT,
                    podcast_id TEXT,
                    dai_platform TEXT,
                    text_template TEXT,
                    intro_variants TEXT DEFAULT '[]',
                    outro_variants TEXT DEFAULT '[]',
                    sponsor_id INTEGER REFERENCES known_sponsors(id),
                    confirmation_count INTEGER DEFAULT 0,
                    false_positive_count INTEGER DEFAULT 0,
                    last_matched_at TEXT,
                    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    created_from_episode_id TEXT,
                    is_active INTEGER DEFAULT 1,
                    disabled_at TEXT,
                    disabled_reason TEXT,
                    avg_duration REAL,
                    duration_samples INTEGER DEFAULT 0,
                    created_by TEXT DEFAULT 'auto'
                )
            """)
            new_ap_cols = [
                r['name'] for r in conn.execute("PRAGMA table_info(ad_patterns_new)").fetchall()
            ]
            common_ap = [c for c in old_ap_cols if c in new_ap_cols]
            cols_str = ', '.join(common_ap)
            conn.execute(
                f"INSERT INTO ad_patterns_new ({cols_str}) SELECT {cols_str} FROM ad_patterns"  # noqa: S608
            )
            conn.execute("DROP TABLE ad_patterns")
            conn.execute("ALTER TABLE ad_patterns_new RENAME TO ad_patterns")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_patterns_sponsor_id "
                "ON ad_patterns(sponsor_id) WHERE is_active = 1"
            )

            # 8. Recreate pattern_corrections with extended CHECK + sponsor_id FK
            old_pc_cols = [
                r['name'] for r in conn.execute("PRAGMA table_info(pattern_corrections)").fetchall()
            ]
            conn.execute("DROP TABLE IF EXISTS pattern_corrections_new")
            conn.execute("""
                CREATE TABLE pattern_corrections_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    pattern_id INTEGER,
                    episode_id TEXT,
                    podcast_id INTEGER REFERENCES podcasts(id) ON DELETE SET NULL,
                    podcast_title TEXT,
                    episode_title TEXT,
                    correction_type TEXT NOT NULL CHECK(correction_type IN (
                        'false_positive', 'boundary_adjustment', 'confirm',
                        'promotion', 'auto_promotion', 'create'
                    )),
                    original_bounds TEXT,
                    corrected_bounds TEXT,
                    text_snippet TEXT,
                    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
                    sponsor_id INTEGER REFERENCES known_sponsors(id),
                    source_hold_reason TEXT,
                    fp_suppressed INTEGER DEFAULT 0,
                    origin TEXT NOT NULL DEFAULT 'user',
                    hold_id TEXT,
                    addressing_mode TEXT,
                    audio_duration REAL
                )
            """)
            new_pc_cols = [
                r['name'] for r in conn.execute("PRAGMA table_info(pattern_corrections_new)").fetchall()
            ]
            common_pc = [c for c in old_pc_cols if c in new_pc_cols]
            cols_str = ', '.join(common_pc)
            conn.execute(
                f"INSERT INTO pattern_corrections_new ({cols_str}) "  # noqa: S608
                f"SELECT {cols_str} FROM pattern_corrections"
            )
            conn.execute("DROP TABLE pattern_corrections")
            conn.execute("ALTER TABLE pattern_corrections_new RENAME TO pattern_corrections")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_corrections_type "
                "ON pattern_corrections(correction_type)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_corrections_podcast_episode "
                "ON pattern_corrections(podcast_id, episode_id)"
            )

            # 9. Drop the backup table; we're done
            conn.execute("DROP TABLE _migration_backup_ad_patterns_sponsor")

            self._execute_search_change_trigger_ddl(conn, replace=False)
            conn.commit()
            logger.info(
                f"Sponsor FK migration: completed (migrated {snapshot_n} rows; "
                f"dropped ad_patterns.sponsor; extended pattern_corrections CHECK)"
            )
        except Exception:
            # Without this the rebuild stays open with the old tables already
            # dropped, and the next migration's commit() finalises it.
            conn.rollback()
            raise
        finally:
            # Only lands outside a transaction, which every path above leaves.
            conn.execute("PRAGMA foreign_keys = ON")

    def _cleanup_contaminated_patterns(self):
        """Delete patterns with text_template > 3500 chars (contaminated).

        These came from merged multi-ad spans (adjacent ads within 3 seconds); they are
        too long to ever match the TF-IDF window and pollute the pattern database.
        """
        conn = self.get_connection()
        MAX_PATTERN_CHARS = 3500

        try:
            # Get count first
            cursor = conn.execute(
                "SELECT COUNT(*) FROM ad_patterns WHERE length(text_template) > ?",
                (MAX_PATTERN_CHARS,)
            )
            count = cursor.fetchone()[0]

            if count > 0:
                logger.info(
                    f"Migration: Cleaning up {count} contaminated patterns "
                    f"(>{MAX_PATTERN_CHARS} chars)"
                )
                conn.execute(
                    "DELETE FROM ad_patterns WHERE length(text_template) > ?",
                    (MAX_PATTERN_CHARS,)
                )
                conn.commit()
                logger.info(f"Migration: Deleted {count} contaminated patterns")

        except Exception as e:
            logger.error(f"Migration failed for contaminated pattern cleanup: {e}")

    def _migrate_pattern_podcast_ids(self):
        """Convert numeric podcast_ids to slugs in ad_patterns table for consistency.

        Auto-created patterns stored numeric podcast IDs, but matching compares slug strings.
        """
        conn = self.get_connection()

        try:
            # Get mapping of numeric IDs to slugs
            podcasts = conn.execute("SELECT id, slug FROM podcasts").fetchall()
            id_to_slug = {str(p['id']): p['slug'] for p in podcasts}

            if not id_to_slug:
                return  # No podcasts yet

            # Find patterns with numeric podcast_ids that need migration
            patterns = conn.execute(
                "SELECT id, podcast_id FROM ad_patterns WHERE podcast_id IS NOT NULL"
            ).fetchall()

            migrated_count = 0
            for pattern in patterns:
                pid = pattern['podcast_id']
                # Check if this looks like a numeric ID (and we have a mapping for it)
                if pid in id_to_slug:
                    conn.execute(
                        "UPDATE ad_patterns SET podcast_id = ? WHERE id = ?",
                        (id_to_slug[pid], pattern['id'])
                    )
                    migrated_count += 1

            if migrated_count > 0:
                conn.commit()
                logger.info(f"Migration: Converted {migrated_count} pattern podcast_ids from numeric to slug")

        except Exception as e:
            logger.error(f"Migration failed for pattern podcast_ids: {e}")

    def _migrate_from_json(self):
        """Migrate data from JSON files to SQLite."""
        conn = self.get_connection()

        # Check if migration already done
        cursor = conn.execute("SELECT COUNT(*) FROM podcasts")
        if cursor.fetchone()[0] > 0:
            logger.debug("Database already contains data, skipping migration")
            return

        # Check for settings - if empty, seed defaults
        cursor = conn.execute("SELECT COUNT(*) FROM settings")
        if cursor.fetchone()[0] == 0:
            self._seed_default_settings(conn)

        # Migrate feeds.json
        feeds_path = Path("./config/feeds.json")
        if not feeds_path.exists():
            feeds_path = self.data_dir.parent / "config" / "feeds.json"

        if feeds_path.exists():
            try:
                with open(feeds_path) as f:
                    feeds = json.load(f)

                for feed in feeds:
                    slug = feed['out'].strip('/').replace('/', '-')
                    source_url = feed['in']

                    conn.execute(
                        """INSERT INTO podcasts (slug, source_url) VALUES (?, ?)
                           ON CONFLICT(slug) DO NOTHING""",
                        (slug, source_url)
                    )

                logger.info(f"Migrated {len(feeds)} feeds from feeds.json")
            except Exception as e:
                logger.error(f"Failed to migrate feeds.json: {e}")

        # Migrate per-podcast data.json files
        for podcast_dir in self.data_dir.iterdir():
            if not podcast_dir.is_dir():
                continue

            data_file = podcast_dir / "data.json"
            if not data_file.exists():
                continue

            slug = podcast_dir.name

            try:
                # Ensure podcast exists
                cursor = conn.execute(
                    "SELECT id FROM podcasts WHERE slug = ?", (slug,)
                )
                row = cursor.fetchone()

                if not row:
                    # Create podcast entry with empty source URL
                    conn.execute(
                        "INSERT INTO podcasts (slug, source_url) VALUES (?, ?)",
                        (slug, "")
                    )
                    cursor = conn.execute(
                        "SELECT id FROM podcasts WHERE slug = ?", (slug,)
                    )
                    row = cursor.fetchone()

                podcast_id = row['id']

                # Load and migrate episodes
                with open(data_file) as f:
                    data = json.load(f)

                # Update last_checked
                if data.get('last_checked'):
                    conn.execute(
                        "UPDATE podcasts SET last_checked_at = ? WHERE id = ?",
                        (data['last_checked'], podcast_id)
                    )

                # Migrate episodes
                for episode_id, ep_data in data.get('episodes', {}).items():
                    conn.execute(
                        """INSERT INTO episodes
                           (podcast_id, episode_id, original_url, title, status,
                            processed_file, processed_at, original_duration,
                            new_duration, ads_removed, error_message)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                           ON CONFLICT(podcast_id, episode_id) DO NOTHING""",
                        (
                            podcast_id,
                            episode_id,
                            ep_data.get('original_url', ''),
                            ep_data.get('title'),
                            ep_data.get('status', 'pending'),
                            ep_data.get('processed_file'),
                            ep_data.get('processed_at') or ep_data.get('failed_at'),
                            ep_data.get('original_duration'),
                            ep_data.get('new_duration'),
                            ep_data.get('ads_removed', 0),
                            ep_data.get('error')
                        )
                    )

                logger.info(f"Migrated data for podcast: {slug}")

            except Exception as e:
                logger.error(f"Failed to migrate data for {slug}: {e}")

        conn.commit()
        logger.info("JSON to SQLite migration completed")

    def _refresh_shipped_prompt_defaults(self, conn: 'sqlite3.Connection'):
        """Re-point untouched rows at the default this version ships.

        Seeding only inserted, so installs kept their original prompt and missed
        later improvements. A user-edited row (is_default = 0) is left alone.
        """
        from database.settings import iter_refreshable_defaults

        for key, value in iter_refreshable_defaults():
            cursor = conn.execute(
                "UPDATE settings SET value = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE key = ? AND is_default = 1 AND value != ?",
                (value, key, value)
            )
            if cursor.rowcount:
                logger.info("Refreshed %s to the shipped default", key)
        conn.commit()

    def _adopt_capped_chapter_prompt(self, conn: 'sqlite3.Connection'):
        """One-shot: replace a saved copy of the old chapter prompt with the shipped default."""
        gate = 'chapter_prompt_cap_wording_once'
        if conn.execute("SELECT 1 FROM schema_migrations WHERE name = ?", (gate,)).fetchone():
            return
        adopted = conn.execute(
            "UPDATE settings SET value = ?, is_default = 1, updated_at = CURRENT_TIMESTAMP "
            "WHERE key = 'chapter_prompt' AND value = ?",
            (registry_default('chapter_prompt'), _CHAPTER_PROMPT_THROUGH_2_103_3)
        ).rowcount
        conn.execute("INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)", (gate,))
        conn.commit()
        if adopted:
            logger.info("Migration: replaced a saved copy of the old chapter prompt with the shipped default")

    def _seed_default_settings(self, conn: 'sqlite3.Connection'):
        """Seed default settings from SETTINGS_REGISTRY.

        Every seeded key/value comes from SETTINGS_REGISTRY entries flagged
        ``seeded=True``, including env-var overrides (RETENTION_PERIOD, WHISPER_MODEL, ...).
        """
        from database.settings import iter_seed_defaults

        for key, value in iter_seed_defaults():
            conn.execute(
                """INSERT INTO settings (key, value, is_default) VALUES (?, ?, 1)
                   ON CONFLICT(key) DO NOTHING""",
                (key, value)
            )

        # Migrate old second_pass settings to verification settings
        try:
            old_prompt = None
            old_model = None
            cursor = conn.execute("SELECT key, value FROM settings WHERE key IN ('second_pass_prompt', 'second_pass_model')")
            for row in cursor:
                if row[0] == 'second_pass_prompt':
                    old_prompt = row[1]
                elif row[0] == 'second_pass_model':
                    old_model = row[1]

            if old_prompt:
                conn.execute(
                    "INSERT INTO settings (key, value, is_default) VALUES (?, ?, 0) ON CONFLICT(key) DO NOTHING",
                    ('verification_prompt', old_prompt)
                )
            if old_model:
                conn.execute(
                    "INSERT INTO settings (key, value, is_default) VALUES (?, ?, 0) ON CONFLICT(key) DO NOTHING",
                    ('verification_model', old_model)
                )
        except Exception as e:
            logger.warning(f"Settings migration (second_pass -> verification): {e}")

        conn.commit()
        logger.info("Default settings seeded")

        self._migrate_user_prompts_to_placeholders(conn)

    def _migrate_user_prompts_to_placeholders(self, conn: 'sqlite3.Connection'):
        """One-time backfill: append ``{sponsor_database}`` to user-customized
        system / verification prompts.

        ad_detector.py used to append a sponsor block to every prompt at runtime; since
        the placeholder switch, prompts without ``{sponsor_database}`` get no sponsor
        content, which would silently strip the sponsor list from older customized
        prompts. This adds the placeholder to preserve behavior.

        Idempotent via _review_prompt_migrated. Touches only is_default=0 prompts, since
        defaults are reseeded on every startup.
        """
        try:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?",
                ('_review_prompt_migrated',)
            ).fetchone()
            if row is not None:
                return
        except Exception:
            return

        for key in ('system_prompt', 'verification_prompt'):
            try:
                row = conn.execute(
                    "SELECT value, is_default FROM settings WHERE key = ?",
                    (key,)
                ).fetchone()
                if not row:
                    continue
                value = row[0] if not isinstance(row, dict) else row['value']
                is_default = row[1] if not isinstance(row, dict) else row['is_default']
                if is_default:
                    continue
                if not value or '{sponsor_database}' in value:
                    continue
                conn.execute(
                    "UPDATE settings SET value = ? WHERE key = ?",
                    (value + '{sponsor_database}', key)
                )
                logger.info(
                    f"Migration: appended {{sponsor_database}} placeholder to "
                    f"customized {key}"
                )
            except Exception as e:
                logger.warning(f"Migration: failed to backfill {key}: {e}")

        conn.execute(
            """INSERT INTO settings (key, value, is_default) VALUES (?, ?, 1)
               ON CONFLICT(key) DO NOTHING""",
            ('_review_prompt_migrated', 'true')
        )
        conn.commit()
