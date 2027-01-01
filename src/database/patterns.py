"""Ad patterns and corrections mixin for MinusPod database."""
import json
import logging
import threading

from config import (
    CORRECTION_ORIGIN_AUTO_PASS2, CORRECTION_ORIGIN_USER, SEGMENT_CATEGORIES,
    SNIPPET_EXCLUDED_SQL, SNIPPET_EXCLUDED_SQL_PARAMS,
)
from database.fingerprint_cleanup import delete_pattern_dependents, delete_pattern_dependents_in
from database.podcasts import effective_platform_sql, normalize_network_id
from utils.community_tags import PATTERN_SOURCE_COMMUNITY, own_source_sql
from utils.markers import normalize_sponsor_key, parse_ad_markers, positive_duration
from utils.pattern_catalog import invalidate_pattern_catalog_scope

logger = logging.getLogger(__name__)

COMMUNITY_MATCHING_SETTING = 'community_patterns_matching_enabled'
_SWITCH_ON_VALUES = ('true', '1', 'yes', 'on')
_SWITCH_ON_SQL = "(" + ", ".join(f"'{v}'" for v in _SWITCH_ON_VALUES) + ")"
_SQL_TRIM_CHARS = ' \t\n\v\f\r'


# Triggers bump one counter on every write that can change what the text matcher
# loads, so a worker can skip rereading an unchanged catalog.
_BUMP_CATALOG = 'BEGIN UPDATE pattern_catalog_version SET version = version + 1 WHERE id = 1; END'
PATTERN_CATALOG_VERSION_SQL = (
    'CREATE TABLE IF NOT EXISTS pattern_catalog_version ('
    'id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL)',
    'INSERT OR IGNORE INTO pattern_catalog_version (id, version) VALUES (1, 0)',
    f'CREATE TRIGGER IF NOT EXISTS pattern_catalog_patterns_insert AFTER INSERT ON ad_patterns {_BUMP_CATALOG}',
    f'CREATE TRIGGER IF NOT EXISTS pattern_catalog_patterns_delete AFTER DELETE ON ad_patterns {_BUMP_CATALOG}',
    # Recreated on every start so a database made before the ranking columns were added picks them up.
    'DROP TRIGGER IF EXISTS pattern_catalog_patterns_update',
    'CREATE TRIGGER pattern_catalog_patterns_update AFTER UPDATE OF '
    'id, scope, network_id, podcast_id, dai_platform, text_template, intro_variants, outro_variants, sponsor_id, '
    'created_at, is_active, avg_duration, created_by, source, source_language, category, '
    'community_last_confirmed_at, protected_from_sync, cleanup_queued '
    f'ON ad_patterns {_BUMP_CATALOG}',
    f'CREATE TRIGGER IF NOT EXISTS pattern_catalog_sponsors_insert AFTER INSERT ON known_sponsors {_BUMP_CATALOG}',
    f'CREATE TRIGGER IF NOT EXISTS pattern_catalog_sponsors_delete AFTER DELETE ON known_sponsors {_BUMP_CATALOG}',
    'CREATE TRIGGER IF NOT EXISTS pattern_catalog_sponsors_update AFTER UPDATE OF '
    f'id, name, segment_category, tags, is_active ON known_sponsors {_BUMP_CATALOG}',
)


# Connection-scoped TEMP triggers (see Database.community_sync_guard): they exist only on the connection
# that created them and vanish with it. source is NOT NULL, so no NULL-as-local case arises.

# Content columns of a protected row; a sync may still switch a protected row on or off for the
# category filter, and these are not the operator-use columns a rollback preserves (OPERATOR_COLUMNS).
_GUARD_PROTECTED_COLUMNS = (
    'text_template, intro_variants, outro_variants, sponsor_id, content_hash, version, community_id, '
    'scope, podcast_id, network_id, dai_platform, category, protected_from_sync')
SYNC_GUARD_TRIGGER_NAMES = (
    'sync_guard_local_update', 'sync_guard_local_delete', 'sync_guard_local_insert',
    'sync_guard_source_change', 'sync_guard_protected_update',
)


def _guard_trigger(name: str, event: str, when: str, message: str) -> str:
    return (f"CREATE TEMP TRIGGER {name} BEFORE {event} ON main.ad_patterns "
            f"WHEN {when} BEGIN SELECT RAISE(ABORT, '{message}'); END")


SYNC_GUARD_SQL = (
    _guard_trigger('sync_guard_local_update', 'UPDATE', own_source_sql('OLD'),
                   'local pattern modified during community sync'),
    _guard_trigger('sync_guard_local_delete', 'DELETE', own_source_sql('OLD'),
                   'local pattern modified during community sync'),
    _guard_trigger('sync_guard_local_insert', 'INSERT', own_source_sql('NEW'),
                   'local pattern inserted during community sync'),
    _guard_trigger('sync_guard_source_change', 'UPDATE OF source', 'NEW.source IS NOT OLD.source',
                   'pattern source changed during community sync'),
    _guard_trigger('sync_guard_protected_update', f'UPDATE OF {_GUARD_PROTECTED_COLUMNS}',
                   'OLD.protected_from_sync = 1', 'protected pattern modified during community sync'),
)
SYNC_GUARD_DROP_SQL = tuple(f'DROP TRIGGER IF EXISTS temp.{name}' for name in SYNC_GUARD_TRIGGER_NAMES)


def _parse_bounds(raw: str | None) -> dict | None:
    """Parse a bounds JSON string to {'start': float, 'end': float}, or None."""
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return {'start': float(parsed['start']), 'end': float(parsed['end'])}
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None


def _row_with_category(row: dict) -> dict:
    """Drop a NULL or unrecognized `category` so an unclassified pattern is
    unset the same way an unclassified marker is: key absent, never
    present-and-None, which silently defeats a .get('category', default)."""
    if row.get('category') not in SEGMENT_CATEGORIES:
        row.pop('category', None)
    return row


CORRECTION_EPISODES_SQL = """SELECT p.slug, e.episode_id FROM pattern_corrections c
               JOIN episodes e ON e.episode_id = c.episode_id
                 AND (c.podcast_id IS NULL OR e.podcast_id = c.podcast_id)
               JOIN podcasts p ON p.id = e.podcast_id
               WHERE c.pattern_id = ? AND c.correction_type != 'false_positive'
                 AND e.original_file IS NOT NULL
                 AND NOT EXISTS (SELECT 1 FROM pattern_corrections f WHERE f.pattern_id = c.pattern_id
                                 AND f.episode_id = c.episode_id AND f.correction_type = 'false_positive')
               GROUP BY e.id ORDER BY MAX(e.processed_at) DESC, e.id DESC LIMIT ?"""


_NETWORK_SQL = "COALESCE(NULLIF(p.network_id_override, ''), p.network_id) = ?"
_PLATFORM_SQL = effective_platform_sql('p')


def _pattern_scope_sql(pattern: dict) -> tuple[str, list]:
    """AND clause and params limiting episodes (e, podcasts p) to the feeds a pattern's scope covers."""
    if pattern.get('scope') == 'podcast':
        return " AND p.slug = ?", [pattern.get('podcast_id')]
    if pattern.get('scope') == 'network':
        return f" AND {_NETWORK_SQL}", [pattern.get('network_id')]
    if pattern.get('scope') == 'platform':
        if not pattern.get('dai_platform'):
            return " AND 0", []
        return f" AND {_PLATFORM_SQL} = ?", [pattern.get('dai_platform')]
    return "", []


# Columns a rating changes for every ad; the promotion checks read none of them (confirmation_count is read fresh).
_COUNTER_COLUMNS = frozenset({
    'confirmation_count', 'false_positive_count', 'last_matched_at', 'avg_duration', 'duration_samples'})


_GENERATION_LOCK = threading.Lock()


class PatternMixin:
    """Ad pattern and correction management methods."""

    def bump_pattern_generation(self) -> None:
        """Mark a write that can change what the promotion checks read from ad_patterns or its sponsor join."""
        with _GENERATION_LOCK:
            self._pattern_generation += 1

    def community_matching_enabled(self) -> bool:
        """Whether synced patterns take part in matching (the kill switch)."""
        value = self.get_setting(COMMUNITY_MATCHING_SETTING)
        # Same rule as _matching_exclusion_sql: ASCII-whitespace trim, case-folded, missing means on.
        return value is None or str(value).strip(_SQL_TRIM_CHARS).lower() in _SWITCH_ON_VALUES

    def set_community_matching_enabled(self, enabled: bool) -> None:
        """Store the switch and bump the catalog counter so every worker reloads on its next episode."""
        invalidate_pattern_catalog_scope()
        with self.transaction() as conn:
            self._upsert_setting(conn, COMMUNITY_MATCHING_SETTING, 'true' if enabled else 'false', False)
            conn.execute('UPDATE pattern_catalog_version SET version = version + 1 WHERE id = 1')

    @staticmethod
    def _matching_exclusion_sql(alias: str, *, community: bool = True) -> str:
        """AND clause dropping patterns waiting for their automatic review and, with `community`, unprotected
        community rows while the switch is off (read in the same statement); a protected row is the operator's copy."""
        sql = f" AND {alias}.cleanup_queued IS NULL"
        if community:
            sql += (f" AND NOT ({alias}.source = '{PATTERN_SOURCE_COMMUNITY}' AND {alias}.protected_from_sync = 0 "  # noqa: S608
                    f"AND COALESCE((SELECT lower(trim(value, char(32, 9, 10, 11, 12, 13))) FROM settings "
                    f"WHERE key = '{COMMUNITY_MATCHING_SETTING}'), 'true') NOT IN {_SWITCH_ON_SQL})")
        return sql

    def get_ad_patterns(self, scope: str = None, podcast_id: str = None,
                        network_id: str = None, active_only: bool = True,
                        source: str = None, for_matching: bool = False,
                        own_only: bool = False, settled: bool = False) -> list[dict]:
        """Get ad patterns with optional filtering. Includes podcast_name when available.

        for_matching drops what must not match (queued for review, community rows the kill switch turned off);
        settled drops only the queued ones, for promotion; own_only keeps the operator's own rows."""
        conn = self.get_connection()

        # Join with podcasts for podcast name + known_sponsors for sponsor name
        # (podcast_id stores slugs since v0.1.194; sponsor moved to FK in v2.2.0)
        query = """
            SELECT ap.*, ks.name AS sponsor, ks.origin AS sponsor_origin,
                   ks.segment_category AS sponsor_segment_category,
                   ks.is_active AS sponsor_active,
                   p.title as podcast_name, p.slug as podcast_slug
            FROM ad_patterns ap
            LEFT JOIN podcasts p ON ap.podcast_id = p.slug
            LEFT JOIN known_sponsors ks ON ap.sponsor_id = ks.id
            WHERE 1=1
        """
        params = []

        if active_only:
            query += " AND ap.is_active = 1"
        if scope and scope != 'all':
            query += " AND ap.scope = ?"
            params.append(scope)
        if podcast_id:
            query += " AND ap.podcast_id = ?"
            params.append(podcast_id)
        if network_id:
            query += " AND ap.network_id = ?"
            params.append(network_id)
        if source:
            query += " AND ap.source = ?"
            params.append(source)
        if own_only:
            query += f" AND {own_source_sql('ap')}"
        if for_matching or settled:
            query += self._matching_exclusion_sql('ap', community=for_matching)

        query += " ORDER BY ap.created_at DESC, ap.id DESC"

        cursor = conn.execute(query, params)
        return [_row_with_category(dict(row)) for row in cursor.fetchall()]

    def find_patterns_by_community_ids(self, community_ids: list[str]) -> dict[str, dict]:
        """Batch lookup of {community_id: pattern_row}, avoiding N+1 when applying a manifest."""
        if not community_ids:
            return {}
        conn = self.get_connection()
        placeholders = ','.join('?' * len(community_ids))
        cursor = conn.execute(
            f"SELECT * FROM ad_patterns WHERE community_id IN ({placeholders})",  # noqa: S608
            community_ids,
        )
        return {row['community_id']: _row_with_category(dict(row)) for row in cursor.fetchall()}

    def get_active_pattern_sponsors(self) -> set:
        """Lowercase set of sponsor names with active patterns, preloaded once per detection pass for Gate B."""
        conn = self.get_connection()
        cursor = conn.execute(
            """SELECT DISTINCT LOWER(ks.name) AS s
               FROM ad_patterns ap
               JOIN known_sponsors ks ON ap.sponsor_id = ks.id
               WHERE ap.is_active = 1"""
        )
        return {row['s'] for row in cursor.fetchall() if row['s']}

    def get_ad_pattern_by_id(self, pattern_id: int) -> dict | None:
        """Get a single ad pattern by ID with podcast info."""
        conn = self.get_connection()
        cursor = conn.execute(
            """SELECT ap.*, ks.name AS sponsor, ks.origin AS sponsor_origin,
                      ks.segment_category AS sponsor_segment_category,
                      p.title as podcast_name, p.slug as podcast_slug
               FROM ad_patterns ap
               LEFT JOIN podcasts p ON ap.podcast_id = p.slug
               LEFT JOIN known_sponsors ks ON ap.sponsor_id = ks.id
               WHERE ap.id = ?""",
            (pattern_id,)
        )
        row = cursor.fetchone()
        return _row_with_category(dict(row)) if row else None

    def get_ad_patterns_by_ids(self, pattern_ids: list[int]) -> dict[int, dict]:
        """Batch-load ad patterns by id; returns ``{id: row}`` for every id that exists."""
        if not pattern_ids:
            return {}
        placeholders = ','.join('?' * len(pattern_ids))
        conn = self.get_connection()
        cursor = conn.execute(
            f"""SELECT ap.*, ks.name AS sponsor, ks.segment_category AS sponsor_segment_category,
                      p.title as podcast_name, p.slug as podcast_slug
               FROM ad_patterns ap
               LEFT JOIN podcasts p ON ap.podcast_id = p.slug
               LEFT JOIN known_sponsors ks ON ap.sponsor_id = ks.id
               WHERE ap.id IN ({placeholders})""",  # noqa: S608
            tuple(pattern_ids),
        )
        return {row['id']: _row_with_category(dict(row)) for row in cursor.fetchall()}

    def find_pattern_by_text(self, text_template: str, podcast_id: str = None) -> dict | None:
        """Find an existing own (local, imported or sponsorblock) pattern with the same text_template (for deduplication)."""
        conn = self.get_connection()
        if podcast_id:
            cursor = conn.execute(
                f"""SELECT ap.*, ks.name AS sponsor, ks.segment_category AS sponsor_segment_category
                   FROM ad_patterns ap
                   LEFT JOIN known_sponsors ks ON ap.sponsor_id = ks.id
                   WHERE ap.text_template = ? AND ap.podcast_id = ? AND {own_source_sql("ap")}""",  # noqa: S608
                (text_template, podcast_id)
            )
        else:
            cursor = conn.execute(
                f"""SELECT ap.*, ks.name AS sponsor, ks.segment_category AS sponsor_segment_category
                   FROM ad_patterns ap
                   LEFT JOIN known_sponsors ks ON ap.sponsor_id = ks.id
                   WHERE ap.text_template = ? AND ap.podcast_id IS NULL AND {own_source_sql("ap")}""",  # noqa: S608
                (text_template,)
            )
        row = cursor.fetchone()
        return _row_with_category(dict(row)) if row else None

    def _create_ad_pattern_conn(self, conn, scope: str, text_template: str = None,
                          sponsor_id: int = None, podcast_id: str = None,
                          network_id: str = None, dai_platform: str = None,
                          intro_variants: list[str] = None,
                          outro_variants: list[str] = None,
                          created_from_episode_id: str = None,
                          duration: float = None,
                          created_by: str = 'auto',
                          source: str = 'local',
                          community_id: str = None,
                          version: int = 1,
                          submitted_app_version: str = None,
                          protected_from_sync: int = 0,
                          source_language: str = None,
                          content_hash: str = None,
                          category: str = None,
                          community_last_confirmed_at: str = None,
                          cleanup_queued: int = None,
                          cleanup_hard_times: str = None) -> int:
        """Insert an ad pattern on the caller's connection without committing, so a multi-statement
        caller (e.g. replace-mode import) owns the transaction. Returns pattern ID.

        category is stored as given (None -> NULL, i.e. uncategorized)."""
        network_id = normalize_network_id(network_id)
        duration = positive_duration(duration)
        if source == PATTERN_SOURCE_COMMUNITY:
            self._before_community_write(conn)
        cursor = conn.execute(
            """INSERT INTO ad_patterns
               (scope, text_template, sponsor_id, podcast_id, network_id, dai_platform,
                intro_variants, outro_variants, created_from_episode_id,
                avg_duration, duration_samples, created_by,
                source, community_id, version, submitted_app_version, protected_from_sync,
                source_language, content_hash, category, community_last_confirmed_at,
                cleanup_queued, cleanup_hard_times)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (scope, text_template, sponsor_id, podcast_id, network_id, dai_platform,
             json.dumps(intro_variants or []), json.dumps(outro_variants or []),
             created_from_episode_id,
             duration, 1 if duration is not None else 0,
             created_by,
             source, community_id, version, submitted_app_version, protected_from_sync,
             source_language, content_hash, category, community_last_confirmed_at,
             cleanup_queued, cleanup_hard_times)
        )
        self.bump_pattern_generation()
        return cursor.lastrowid

    def create_ad_pattern(self, *args, **kwargs) -> int:
        """Create a new ad pattern in its own transaction. Returns pattern ID."""
        invalidate_pattern_catalog_scope()
        with self.transaction() as conn:
            return self._create_ad_pattern_conn(conn, *args, **kwargs)

    @staticmethod
    def _pattern_update_assignments(kwargs: dict) -> tuple[list[str], list]:
        """SET fragments and values for the updatable ad_patterns columns in kwargs."""
        fields = []
        values = []
        if 'avg_duration' in kwargs:
            # No average means no samples behind it.
            kwargs = dict(kwargs, avg_duration=positive_duration(kwargs['avg_duration']))
            if kwargs['avg_duration'] is None:
                kwargs['duration_samples'] = 0
        for key, value in kwargs.items():
            if key in ('scope', 'text_template', 'sponsor_id', 'podcast_id', 'network_id',
                       'dai_platform', 'confirmation_count', 'false_positive_count',
                       'last_matched_at', 'is_active', 'disabled_at', 'disabled_reason',
                       'avg_duration', 'duration_samples', 'created_by',
                       'source', 'community_id', 'version', 'submitted_app_version',
                       'protected_from_sync', 'source_language', 'content_hash',
                       'category', 'community_last_confirmed_at',
                       'community_vote', 'community_vote_reason', 'community_vote_at',
                       'community_removal_reason', 'community_submitted_at', 'community_submit_result',
                       'community_synced_hash', 'community_synced_sponsor', 'community_synced_language',
                       'community_synced_text',
                       'community_variant_id'):
                fields.append(f"{key} = ?")
                values.append(normalize_network_id(value) if key == 'network_id' else value)
            elif key in ('intro_variants', 'outro_variants'):
                fields.append(f"{key} = ?")
                values.append(json.dumps(value) if isinstance(value, list) else value)

        # SET reads the pre-update row, so re-disabling keeps the original stamp.
        if 'is_active' in kwargs and 'disabled_at' not in kwargs:
            if kwargs['is_active']:
                fields.append("disabled_at = NULL")
                if 'disabled_reason' not in kwargs:
                    fields.append("disabled_reason = NULL")
            else:
                fields.append(
                    "disabled_at = CASE WHEN is_active = 1 "
                    "THEN strftime('%Y-%m-%dT%H:%M:%SZ', 'now') "
                    "ELSE COALESCE(disabled_at, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')) END")

        return fields, values

    def _update_ad_pattern_conn(self, conn, pattern_id: int, **kwargs) -> bool:
        """Update an ad pattern on the caller's connection without committing."""
        fields, values = self._pattern_update_assignments(kwargs)
        if not fields:
            return False
        values.append(pattern_id)
        conn.execute(
            f"UPDATE ad_patterns SET {', '.join(fields)} WHERE id = ?",  # noqa: S608
            values
        )
        if not kwargs.keys() <= _COUNTER_COLUMNS:
            self.bump_pattern_generation()
        return True

    def update_community_pattern(self, pattern_id: int, **kwargs) -> bool:
        """Sync's update path: changes the row only while it is source = 'community'."""
        fields, values = self._pattern_update_assignments(kwargs)
        if not fields:
            return False
        invalidate_pattern_catalog_scope()
        values.append(pattern_id)
        with self.transaction() as conn:
            self._before_community_write(conn)
            changed = conn.execute(
                f"UPDATE ad_patterns SET {', '.join(fields)} WHERE id = ? AND source = 'community'",  # noqa: S608
                values).rowcount > 0
        if changed:
            self.bump_pattern_generation()
        return changed

    def update_ad_pattern(self, pattern_id: int, **kwargs) -> bool:
        """Update an ad pattern in its own transaction."""
        invalidate_pattern_catalog_scope()
        with self.transaction() as conn:
            return self._update_ad_pattern_conn(conn, pattern_id, **kwargs)

    def find_pattern_by_community_id(self, community_id: str) -> dict | None:
        """Find a pattern by its community_id. Returns dict or None."""
        conn = self.get_connection()
        cursor = conn.execute(
            "SELECT * FROM ad_patterns WHERE community_id = ?",
            (community_id,)
        )
        row = cursor.fetchone()
        return _row_with_category(dict(row)) if row else None

    def list_dedupe_candidates(self, sponsor_folded: str, language: str) -> list[dict]:
        """Live AdSieve rows with the server's sponsor and language; text is the server's version when known."""
        rows = self.get_connection().execute(
            "SELECT community_id, COALESCE(community_synced_text, text_template) AS text FROM ad_patterns "
            "WHERE source = 'community' AND community_id IS NOT NULL AND community_removal_reason IS NULL "
            "AND LOWER(COALESCE(community_synced_sponsor, '')) = ? AND LOWER(COALESCE(community_synced_language, '')) = ?",
            (sponsor_folded, language))
        return [dict(r) for r in rows]

    def get_patterns_by_source(self, source: str, active_only: bool = True) -> list[dict]:
        """List ad patterns filtered by source ('local'|'community'|'imported'|'sponsorblock')."""
        conn = self.get_connection()
        query = "SELECT * FROM ad_patterns WHERE source = ?"
        params: list = [source]
        if active_only:
            query += " AND is_active = 1"
        query += " ORDER BY id"
        cursor = conn.execute(query, params)
        return [_row_with_category(dict(row)) for row in cursor.fetchall()]

    def set_pattern_protected(self, pattern_id: int, protected: bool) -> bool:
        """Toggle the protected_from_sync flag on a pattern."""
        conn = self.get_connection()
        cursor = conn.execute(
            "UPDATE ad_patterns SET protected_from_sync = ? WHERE id = ?",
            (1 if protected else 0, pattern_id),
        )
        conn.commit()
        return cursor.rowcount > 0

    def _bulk_delete_patterns_conn(self, conn, ids: list[int]) -> int:
        """Hard-delete patterns by id on the caller's connection (no commit)."""
        if not ids:
            return 0
        delete_pattern_dependents(conn, ids)
        cursor = conn.execute(
            f"DELETE FROM ad_patterns WHERE id IN ({','.join('?' * len(ids))})",  # noqa: S608
            ids,
        )
        self.bump_pattern_generation()
        return cursor.rowcount

    def bulk_delete_patterns(self, ids: list[int]) -> int:
        """Hard-delete patterns by id in its own transaction. Returns rows deleted."""
        invalidate_pattern_catalog_scope()
        with self.transaction() as conn:
            return self._bulk_delete_patterns_conn(conn, ids)

    def bulk_disable_patterns(self, ids: list[int]) -> int:
        """Set is_active=0 on patterns by id. Returns rows changed."""
        invalidate_pattern_catalog_scope()
        if not ids:
            return 0
        conn = self.get_connection()
        placeholders = ','.join('?' * len(ids))
        cursor = conn.execute(
            f"UPDATE ad_patterns SET is_active = 0, "  # noqa: S608
            f"disabled_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), "
            f"disabled_reason = COALESCE(disabled_reason, 'bulk-disable') "
            f"WHERE id IN ({placeholders})",
            ids,
        )
        conn.commit()
        self.bump_pattern_generation()
        return cursor.rowcount

    def get_pattern_catalog_version(self) -> int | None:
        """Counter that changes whenever a write can change the active pattern catalog."""
        conn = self.get_connection()
        # Inside a transaction the count can include a write that later rolls back.
        if conn.in_transaction:
            return None
        row = conn.execute('SELECT version FROM pattern_catalog_version WHERE id = 1').fetchone()
        return row[0] if row else None

    def increment_pattern_match(self, pattern_id: int):
        """Increment pattern confirmation count and update last_matched_at."""
        conn = self.get_connection()
        conn.execute(
            """UPDATE ad_patterns SET
               confirmation_count = confirmation_count + 1,
               last_matched_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
               WHERE id = ?""",
            (pattern_id,)
        )
        conn.commit()

    def update_pattern_duration(self, pattern_id: int, observed_duration: float) -> bool:
        """Update pattern avg_duration as a running average; a non-positive observation is ignored."""
        observed_duration = positive_duration(observed_duration)
        if observed_duration is None:
            return False
        invalidate_pattern_catalog_scope()
        conn = self.get_connection()
        conn.execute(
            """UPDATE ad_patterns SET
               avg_duration = CASE
                   WHEN duration_samples = 0 OR avg_duration IS NULL THEN ?
                   ELSE ((avg_duration * duration_samples) + ?) / (duration_samples + 1)
               END,
               duration_samples = duration_samples + 1
               WHERE id = ?""",
            (observed_duration, observed_duration, pattern_id)
        )
        conn.commit()
        return True

    def _delete_ad_pattern_conn(self, conn, pattern_id: int) -> bool:
        """Delete an ad pattern on the caller's connection without committing."""
        delete_pattern_dependents(conn, [pattern_id])
        cursor = conn.execute(
            "DELETE FROM ad_patterns WHERE id = ?", (pattern_id,)
        )
        self.bump_pattern_generation()
        return cursor.rowcount > 0

    def delete_ad_pattern(self, pattern_id: int) -> bool:
        """Delete an ad pattern in its own transaction. Returns True if deleted."""
        invalidate_pattern_catalog_scope()
        with self.transaction() as conn:
            return self._delete_ad_pattern_conn(conn, pattern_id)

    def delete_community_pattern(self, pattern_id: int) -> bool:
        """Sync's delete path: removes the row and its fingerprints only while it is source = 'community'."""
        invalidate_pattern_catalog_scope()
        with self.transaction() as conn:
            self._before_community_write(conn)
            self.bump_pattern_generation()
            delete_pattern_dependents_in(
                conn, "(SELECT id FROM ad_patterns WHERE id = ? AND source = 'community')", (pattern_id,))
            return conn.execute(
                "DELETE FROM ad_patterns WHERE id = ? AND source = 'community'", (pattern_id,)).rowcount > 0

    def delete_all_community_patterns(self) -> int:
        """Hard-delete every pattern with source='community' and every community snapshot. Returns the rowcount.

        `protected_from_sync` is ignored: it guards sync reconciliation, not an
        operator purge. audio_fingerprints rows are deleted explicitly because the
        FK cascade only works on a connection with foreign_keys on.
        """
        invalidate_pattern_catalog_scope()
        conn = self.get_connection()
        with self.community_sync_guard():
            delete_pattern_dependents_in(conn, "(SELECT id FROM ad_patterns WHERE source = 'community')")
            cursor = conn.execute(
                "DELETE FROM ad_patterns WHERE source = 'community'"
            )
            conn.execute("DELETE FROM community_pattern_snapshots")
            conn.commit()
        self.bump_pattern_generation()
        return cursor.rowcount

    # ========== Pattern Corrections Methods ==========

    def create_pattern_correction(self, correction_type: str, pattern_id: int = None,
                                   episode_id: str = None, podcast_title: str = None,
                                   episode_title: str = None, original_bounds: dict = None,
                                   corrected_bounds: dict = None, text_snippet: str = None,
                                   sponsor_id: int = None,
                                   source_hold_reason: str = None,
                                   podcast_id: int = None,
                                   origin: str = CORRECTION_ORIGIN_USER,
                                   hold_id: str = None,
                                   addressing_mode: str = None) -> int:
        """Create a pattern correction record. Returns correction ID.

        source_hold_reason records which hold gate produced a false_positive
        (e.g. 'differential_uncorroborated') so its text can be excluded from
        cross-episode FP matching.
        """
        conn = self.get_connection()
        cursor = conn.execute(
            """INSERT INTO pattern_corrections
               (pattern_id, episode_id, podcast_title, episode_title, correction_type,
                original_bounds, corrected_bounds, text_snippet, sponsor_id, podcast_id,
                source_hold_reason, origin, hold_id, addressing_mode, audio_duration)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                       (SELECT original_duration FROM episodes
                        WHERE podcast_id = ? AND episode_id = ? AND original_duration > 0))""",
            (pattern_id, episode_id, podcast_title, episode_title, correction_type,
             json.dumps(original_bounds) if original_bounds else None,
             json.dumps(corrected_bounds) if corrected_bounds else None,
             text_snippet, sponsor_id, podcast_id, source_hold_reason, origin, hold_id,
             addressing_mode, podcast_id, episode_id)
        )
        conn.commit()
        return cursor.lastrowid

    def delete_conflicting_corrections(self, podcast_id: int, episode_id: str, correction_type: str,
                                        bounds_start: float, bounds_end: float) -> int:
        """Delete conflicting corrections; return how many."""
        return len(self.delete_conflicting_correction_rows(
            podcast_id, episode_id, correction_type, bounds_start, bounds_end))

    def delete_conflicting_correction_rows(self, podcast_id: int, episode_id: str, correction_type: str,
                                            bounds_start: float, bounds_end: float) -> list[dict]:
        """Delete corrections that conflict with a new correction being submitted.

        A confirm or adjustment deletes false_positive corrections for the same
        bounds; a rejection deletes confirm corrections. Returns the deleted rows
        as dicts with original_bounds and corrected_bounds (each a dict or None).
        """
        # Determine the conflicting type
        if correction_type in ('confirm', 'boundary_adjustment'):
            conflicting_type = 'false_positive'
        elif correction_type == 'false_positive':
            conflicting_type = 'confirm'
        else:
            return []

        conn = self.get_connection()
        cursor = conn.execute(
            """SELECT id, original_bounds, corrected_bounds FROM pattern_corrections
               WHERE podcast_id = ? AND episode_id = ? AND correction_type = ?""",
            (podcast_id, episode_id, conflicting_type)
        )

        deleted = []
        for row in cursor.fetchall():
            if row['original_bounds']:
                try:
                    parsed = json.loads(row['original_bounds'])
                    fp_start = float(parsed.get('start', 0))
                    fp_end = float(parsed.get('end', 0))
                    # Same-span check in both directions (50% threshold, as the
                    # validator): a rejection extending well past the span survives.
                    overlap_start = max(bounds_start, fp_start)
                    overlap_end = min(bounds_end, fp_end)
                    overlap = max(0, overlap_end - overlap_start)
                    segment_duration = bounds_end - bounds_start
                    row_duration = fp_end - fp_start
                    if (segment_duration > 0 and row_duration > 0
                            and overlap / segment_duration >= 0.5
                            and overlap / row_duration >= 0.5):
                        conn.execute("DELETE FROM pattern_corrections WHERE id = ?", (row['id'],))
                        deleted.append({
                            'original_bounds': parsed,
                            'corrected_bounds': (json.loads(row['corrected_bounds'])
                                                 if row['corrected_bounds'] else None),
                        })
                except (json.JSONDecodeError, KeyError, ValueError):
                    pass

        if deleted:
            conn.commit()
        return deleted

    def get_pattern_correction_episodes(self, pattern_id: int, limit: int) -> list[tuple[str, str]]:
        """(slug, episode_id) of the newest-processed episodes that keep their original and hold a correction of the pattern but no false positive."""
        # A legacy correction has no podcast_id, so its episode is found by episode_id alone
        rows = self.get_connection().execute(CORRECTION_EPISODES_SQL,
                                            (pattern_id, limit)).fetchall()
        return [(r['slug'], r['episode_id']) for r in rows]

    def get_pattern_origin_episodes(self, pattern: dict, limit: int) -> list[tuple[str, str]]:
        """In-scope (slug, episode_id) pairs for the origin episode id, which can repeat across feeds."""
        scope_sql, params = _pattern_scope_sql(pattern)
        rows = self.get_connection().execute(
            "SELECT p.slug, e.episode_id FROM episodes e JOIN podcasts p ON p.id = e.podcast_id "  # noqa: S608
            f"WHERE e.episode_id = ?{scope_sql} "
            "ORDER BY e.processed_at DESC, e.id DESC LIMIT ?",
            (pattern['created_from_episode_id'], *params, limit)).fetchall()
        return [(r['slug'], r['episode_id']) for r in rows]

    def _scoped_retained_episodes(self, pattern: dict, limit: int, ref: tuple[str, list[str]] | None = None,
                                  need_segments: bool = False) -> list[tuple[str, str]]:
        """Newest in-scope retained episodes minus false-positive ones; ref is (ref_type, values) to require
        a marker reference, need_segments to skip episodes without original segments."""
        scope_sql, scope_params = _pattern_scope_sql(pattern)
        params = []
        source = "episodes e"
        if ref:
            ref_type, values = ref
            source = ("(SELECT DISTINCT episode_pk FROM episode_marker_refs WHERE ref_type = ? "  # noqa: S608
                      f"AND ref_value IN ({','.join('?' * len(values))})) c "
                      # Without stats the planner reads whole episode rows instead of this covering index
                      "JOIN episodes e INDEXED BY idx_episodes_retained_by_id ON e.id = c.episode_pk")
            params += [ref_type, *values]
        conn = self.get_connection()
        rows = conn.execute(
            f"SELECT p.slug, e.episode_id, e.id FROM {source} "  # noqa: S608
            "JOIN podcasts p ON p.id = e.podcast_id "
            f"WHERE e.original_file IS NOT NULL{scope_sql} "
            "AND NOT EXISTS (SELECT 1 FROM pattern_corrections f WHERE f.pattern_id = ? "
            "AND f.episode_id = e.episode_id AND f.correction_type = 'false_positive' "
            "AND (f.podcast_id IS NULL OR f.podcast_id = e.podcast_id)) "
            "ORDER BY e.processed_at DESC, e.id DESC",
            (*params, *scope_params, pattern['id']))
        found = []
        for row in rows:
            # Checked per surviving row: as an EXISTS it runs for every candidate before the sort (5 s cold at 17k)
            if need_segments and not (conn.execute(
                    "SELECT typeof(original_segments_json) != 'null' FROM episode_details WHERE episode_id = ?",
                    (row['id'],)).fetchone() or (0,))[0]:
                continue
            found.append((row['slug'], row['episode_id']))
            if len(found) >= limit:
                break
        rows.close()
        return found

    def get_pattern_marker_episodes(self, pattern: dict, limit: int) -> list[tuple[str, str]]:
        """Newest in-scope retained episodes whose markers name the pattern, minus false-positive ones."""
        return self._scoped_retained_episodes(pattern, limit, ('pattern', [str(pattern['id'])]))

    def get_pattern_sponsor_episodes(self, pattern: dict, names: list[str], limit: int) -> list[tuple[str, str]]:
        """Newest in-scope retained episodes with a transcript whose markers name one of the sponsor names."""
        values = list(dict.fromkeys(normalize_sponsor_key(n) for n in names if n and n.strip()))
        if not values:
            return []
        return self._scoped_retained_episodes(pattern, limit, ('sponsor', values), need_segments=True)

    def get_pattern_transcript_episodes(self, pattern: dict, limit: int) -> list[tuple[str, str]]:
        """Newest in-scope retained episodes that keep their original transcript, minus false-positive ones."""
        return self._scoped_retained_episodes(pattern, limit, need_segments=True)

    def get_pattern_corrections(self, pattern_id: int = None, limit: int = 100) -> list[dict]:
        """Get pattern corrections, optionally filtered by pattern_id."""
        conn = self.get_connection()

        if pattern_id:
            cursor = conn.execute(
                """SELECT * FROM pattern_corrections
                   WHERE pattern_id = ?
                   ORDER BY created_at DESC LIMIT ?""",
                (pattern_id, limit)
            )
        else:
            cursor = conn.execute(
                "SELECT * FROM pattern_corrections ORDER BY created_at DESC LIMIT ?",
                (limit,)
            )

        return [dict(row) for row in cursor.fetchall()]

    def get_unresolved_corrections(self, limit: int = 200) -> dict:
        """List legacy corrections whose podcast cannot be inferred safely."""
        conn = self.get_connection()
        count = conn.execute(
            "SELECT COUNT(*) FROM pattern_corrections WHERE podcast_id IS NULL "
            "AND episode_id IS NOT NULL"
        ).fetchone()[0]
        rows = conn.execute(
            "SELECT id, episode_id, podcast_title, episode_title, correction_type, "
            "original_bounds, corrected_bounds, created_at FROM pattern_corrections "
            "WHERE podcast_id IS NULL AND episode_id IS NOT NULL "
            "ORDER BY id LIMIT ?", (limit,),
        ).fetchall()
        corrections = []
        for row in rows:
            item = dict(row)
            for field in ('original_bounds', 'corrected_bounds'):
                if item[field]:
                    try:
                        item[field] = json.loads(item[field])
                    except (TypeError, ValueError):
                        pass
            candidates = conn.execute(
                """SELECT p.slug, p.title AS podcast_title, e.title AS episode_title,
                          1 AS episode_available, 'current' AS source,
                          NULL AS history_run_count, NULL AS history_latest_processed_at
                   FROM episodes e JOIN podcasts p ON p.id = e.podcast_id
                   WHERE e.episode_id = ?
                   UNION ALL
                   SELECT p.slug, p.title AS podcast_title, h.episode_title,
                          0 AS episode_available, 'history' AS source,
                          COUNT(*) AS history_run_count,
                          MAX(h.processed_at) AS history_latest_processed_at
                   FROM processing_history h JOIN podcasts p ON p.id = h.podcast_id
                   WHERE h.episode_id = ? AND NOT EXISTS (
                       SELECT 1 FROM episodes e
                       WHERE e.podcast_id = h.podcast_id AND e.episode_id = h.episode_id
                   )
                   GROUP BY p.id
                   ORDER BY podcast_title, slug""",
                (row['episode_id'], row['episode_id']),
            ).fetchall()
            item['candidates'] = [
                {**dict(candidate), 'episode_available': bool(candidate['episode_available'])}
                for candidate in candidates
            ]
            corrections.append(item)
        return {'count': count, 'corrections': corrections}

    def assign_unresolved_correction(self, correction_id: int, slug: str) -> str:
        """Assign one unresolved correction to a current or historical feed."""
        with self.transaction(immediate=True) as conn:
            correction = conn.execute(
                "SELECT episode_id, podcast_id FROM pattern_corrections WHERE id = ?",
                (correction_id,),
            ).fetchone()
            if not correction:
                return 'missing'
            if correction['podcast_id'] is not None:
                return 'assigned'
            candidate = conn.execute(
                """SELECT p.id FROM podcasts p WHERE p.slug = ? AND (
                       EXISTS (SELECT 1 FROM episodes e
                               WHERE e.podcast_id = p.id AND e.episode_id = ?)
                       OR EXISTS (SELECT 1 FROM processing_history h
                                  WHERE h.podcast_id = p.id AND h.episode_id = ?)
                   )""",
                (slug, correction['episode_id'], correction['episode_id']),
            ).fetchone()
            if not candidate:
                return 'invalid_feed'
            cursor = conn.execute(
                "UPDATE pattern_corrections SET podcast_id = ? "
                "WHERE id = ? AND podcast_id IS NULL",
                (candidate['id'], correction_id),
            )
            return 'updated' if cursor.rowcount == 1 else 'assigned'

    def delete_unresolved_correction(self, correction_id: int) -> str:
        """Delete one correction only when it is still unassigned."""
        with self.transaction(immediate=True) as conn:
            row = conn.execute(
                "SELECT podcast_id FROM pattern_corrections WHERE id = ?",
                (correction_id,),
            ).fetchone()
            if not row:
                return 'missing'
            if row['podcast_id'] is not None:
                return 'assigned'
            conn.execute(
                "DELETE FROM pattern_corrections WHERE id = ? AND podcast_id IS NULL",
                (correction_id,),
            )
            return 'deleted'

    def delete_episode_correction(self, podcast_id: int, episode_id: str, correction_id: int) -> bool:
        """Delete one correction row scoped to its feed and episode; False when none matched."""
        with self.transaction(immediate=True) as conn:
            cursor = conn.execute(
                "DELETE FROM pattern_corrections WHERE id = ? AND podcast_id = ? AND episode_id = ?",
                (correction_id, podcast_id, episode_id),
            )
            return cursor.rowcount == 1

    def delete_episode_corrections(self, podcast_id: int, episode_id: str) -> int:
        """Delete an episode's user correction rows, keeping promotion rows; returns rows deleted."""
        with self.transaction(immediate=True) as conn:
            cursor = conn.execute(
                "DELETE FROM pattern_corrections "
                "WHERE podcast_id = ? AND episode_id = ? "
                "AND correction_type IN ('confirm', 'boundary_adjustment', 'false_positive', 'create')",
                (podcast_id, episode_id),
            )
            return cursor.rowcount

    def bulk_assign_unresolved_corrections(self, correction_ids: list[int], slug: str) -> str:
        """Assign unresolved corrections only when one feed proves every episode."""
        placeholders = ','.join('?' for _ in correction_ids)
        with self.transaction(immediate=True) as conn:
            feed = conn.execute("SELECT id FROM podcasts WHERE slug = ?", (slug,)).fetchone()
            if not feed:
                return 'invalid_feed'
            rows = conn.execute(
                f"SELECT id, episode_id, podcast_id FROM pattern_corrections WHERE id IN ({placeholders})",  # noqa: S608
                correction_ids,
            ).fetchall()
            if len(rows) != len(correction_ids) or any(row['podcast_id'] is not None for row in rows):
                return 'stale'
            invalid = conn.execute(
                f"""SELECT 1 FROM pattern_corrections c WHERE c.id IN ({placeholders}) AND NOT (
                    EXISTS (SELECT 1 FROM episodes e WHERE e.podcast_id = ? AND e.episode_id = c.episode_id)
                    OR EXISTS (SELECT 1 FROM processing_history h WHERE h.podcast_id = ? AND h.episode_id = c.episode_id)
                ) LIMIT 1""",  # noqa: S608
                [*correction_ids, feed['id'], feed['id']],
            ).fetchone()
            if invalid:
                return 'invalid_feed'
            updated = conn.execute(
                f"UPDATE pattern_corrections SET podcast_id = ? WHERE podcast_id IS NULL AND id IN ({placeholders})",  # noqa: S608
                [feed['id'], *correction_ids],
            )
            if updated.rowcount != len(correction_ids):
                conn.rollback()
                return 'stale'
            return 'updated'

    def bulk_delete_unresolved_corrections(self, correction_ids: list[int]) -> str:
        """Delete unresolved corrections in one all-or-nothing transaction."""
        placeholders = ','.join('?' for _ in correction_ids)
        with self.transaction(immediate=True) as conn:
            rows = conn.execute(
                f"SELECT id, podcast_id FROM pattern_corrections WHERE id IN ({placeholders})",  # noqa: S608
                correction_ids,
            ).fetchall()
            if len(rows) != len(correction_ids) or any(row['podcast_id'] is not None for row in rows):
                return 'stale'
            deleted = conn.execute(
                f"DELETE FROM pattern_corrections WHERE podcast_id IS NULL AND id IN ({placeholders})",  # noqa: S608
                correction_ids,
            )
            if deleted.rowcount != len(correction_ids):
                conn.rollback()
                return 'stale'
            return 'deleted'

    def get_episode_corrections(self, podcast_id: int, episode_id: str) -> list[dict]:
        """Get all corrections for a specific episode, newest first."""
        conn = self.get_connection()
        cursor = conn.execute(
            """SELECT id, correction_type, original_bounds, corrected_bounds, created_at,
                      origin, audio_duration
               FROM pattern_corrections
               WHERE episode_id = ? AND podcast_id = ?
               ORDER BY id DESC""",
            (episode_id, podcast_id)
        )
        results = []
        for row in cursor.fetchall():
            item = dict(row)
            if item.get('original_bounds'):
                item['original_bounds'] = json.loads(item['original_bounds'])
            if item.get('corrected_bounds'):
                item['corrected_bounds'] = json.loads(item['corrected_bounds'])
            results.append(item)
        return results

    def get_review_corrections(self) -> list[dict]:
        """All corrections that resolve a detection (confirm, false_positive,
        boundary_adjustment) with parsed bounds, for resolution matching in
        the cross-episode ad review endpoint."""
        conn = self.get_connection()
        cursor = conn.execute('''
            SELECT episode_id, podcast_id, correction_type, original_bounds, audio_duration
            FROM pattern_corrections
            WHERE correction_type IN ('confirm', 'false_positive',
                                      'boundary_adjustment')
            ORDER BY id DESC
        ''')
        out = []
        for row in cursor.fetchall():
            try:
                bounds = json.loads(row['original_bounds'])
            except (TypeError, ValueError):
                continue
            if not isinstance(bounds, dict):
                continue
            start, end = bounds.get('start'), bounds.get('end')
            if start is None or end is None:
                continue
            item = {
                'episode_id': row['episode_id'],
                'podcast_id': row['podcast_id'],
                'correction_type': row['correction_type'],
                'start': start,
                'end': end,
            }
            if row['audio_duration'] is not None:
                item['audio_duration'] = row['audio_duration']
            out.append(item)
        return out

    def get_false_positive_corrections(self, podcast_id: int,
                                       episode_id: str) -> list[dict]:
        """Get false_positive corrections for an episode with parsed bounds.

        Returns dicts with 'start' and 'end' keys.
        """
        conn = self.get_connection()
        cursor = conn.execute(
            """SELECT id, original_bounds FROM pattern_corrections
               WHERE podcast_id = ? AND episode_id = ?
                 AND correction_type = 'false_positive'""",
            (podcast_id, episode_id)
        )
        results = []
        for row in cursor.fetchall():
            bounds = _parse_bounds(row['original_bounds'])
            if bounds:
                bounds['id'] = row['id']
                results.append(bounds)
        return results

    def get_confirmed_corrections(self, podcast_id: int,
                                  episode_id: str) -> list[dict]:
        """Get confirmed corrections for an episode with parsed bounds.

        Newest first so the latest decision wins on overlap. Confirm and
        boundary_adjustment both keep an ad; a trimmed one also carries the
        user-approved bounds in ``confirmed_span``.
        """
        conn = self.get_connection()
        cursor = conn.execute(
            """SELECT id, correction_type, original_bounds, corrected_bounds,
                      origin, source_hold_reason, hold_id, audio_duration
               FROM pattern_corrections
               WHERE podcast_id = ? AND episode_id = ?
                 AND correction_type IN ('confirm', 'boundary_adjustment')
               ORDER BY id DESC""",
            (podcast_id, episode_id)
        )
        results = []
        for row in cursor.fetchall():
            bounds = _parse_bounds(row['original_bounds'])
            if bounds:
                confirmed_span = _parse_bounds(row['corrected_bounds'])
                if (row['correction_type'] == 'boundary_adjustment'
                        and not confirmed_span):
                    continue
                if confirmed_span:
                    bounds['confirmed_span'] = confirmed_span
                bounds['id'] = row['id']
                bounds['correction_type'] = row['correction_type']
                if row['audio_duration'] is not None:
                    bounds['audio_duration'] = row['audio_duration']
                if row['origin'] == CORRECTION_ORIGIN_AUTO_PASS2:
                    bounds['auto_filed'] = True
                    if row['source_hold_reason']:
                        bounds['hold_reason'] = row['source_hold_reason']
                    if row['hold_id']:
                        bounds['hold_id'] = row['hold_id']
                results.append(bounds)
        return results

    def get_podcast_corrections_for_prior(self, podcast_slug: str,
                                          episode_ids: list[str]) -> list[dict]:
        """Get correction bounds for positional prior learning.

        Returns dicts with episode_id, correction_type, start, end. create,
        boundary_adjustment and trimmed-confirm use corrected_bounds;
        false_positive and plain confirm use original_bounds. boundary_adjustment
        also carries orig_start/orig_end so the learner can match it to its marker.
        Rows without valid bounds are skipped, and the query is limited to
        episode_ids. Pass-2 auto-filed confirms are excluded so the prior never
        learns its own output.
        """
        if not episode_ids:
            return []
        conn = self.get_connection()
        placeholders = ','.join('?' for _ in episode_ids)
        cursor = conn.execute(f'''
            SELECT pc.episode_id, pc.correction_type,
                   pc.original_bounds, pc.corrected_bounds
            FROM pattern_corrections pc
            JOIN episodes e ON pc.podcast_id = e.podcast_id
                           AND pc.episode_id = e.episode_id
            JOIN podcasts p ON e.podcast_id = p.id
            WHERE p.slug = ?
            AND pc.correction_type IN
                ('false_positive', 'confirm', 'boundary_adjustment', 'create')
            AND NOT (pc.correction_type = 'confirm' AND pc.origin = ?)
            AND pc.episode_id IN ({placeholders})
        ''', [podcast_slug, CORRECTION_ORIGIN_AUTO_PASS2] + list(episode_ids))  # noqa: S608

        results = []
        for row in cursor.fetchall():
            if row['correction_type'] in ('create', 'boundary_adjustment', 'confirm'):
                # confirm rows carry corrected_bounds only for trimmed
                # approvals, where the trimmed span is the actual ad evidence.
                raw = row['corrected_bounds'] or row['original_bounds']
            else:
                raw = row['original_bounds']
            bounds = _parse_bounds(raw)
            if not bounds:
                continue
            result = {
                'episode_id': row['episode_id'],
                'correction_type': row['correction_type'],
                **bounds,
            }
            if row['correction_type'] == 'boundary_adjustment':
                orig = _parse_bounds(row['original_bounds'])
                if orig:
                    result['orig_start'] = orig['start']
                    result['orig_end'] = orig['end']
            results.append(result)
        return results

    def get_podcast_false_positive_texts(self, podcast_slug: str, limit: int = 100) -> list[dict]:
        """False positive texts for a podcast, for cross-episode matching.

        Dicts carry text (rejected segment), episode_id and original start/end.
        """
        conn = self.get_connection()
        cursor = conn.execute(f'''
            SELECT pc.text_snippet, pc.episode_id, pc.original_bounds, pc.created_at
            FROM pattern_corrections pc
            JOIN episodes e ON pc.podcast_id = e.podcast_id
                           AND pc.episode_id = e.episode_id
            JOIN podcasts p ON e.podcast_id = p.id
            WHERE p.slug = ?
            AND pc.correction_type = 'false_positive'
            AND pc.text_snippet IS NOT NULL
            AND length(pc.text_snippet) >= 50
            AND COALESCE(pc.fp_suppressed, 0) = 0
            AND {SNIPPET_EXCLUDED_SQL}
            ORDER BY pc.created_at DESC
            LIMIT ?
        ''', (podcast_slug, *SNIPPET_EXCLUDED_SQL_PARAMS, limit))  # noqa: S608 (SNIPPET_EXCLUDED_SQL is a fixed placeholder fragment)

        results = []
        for row in cursor.fetchall():
            bounds = {}
            if row['original_bounds']:
                try:
                    bounds = json.loads(row['original_bounds'])
                except (json.JSONDecodeError, ValueError):
                    pass
            results.append({
                'text': row['text_snippet'],
                'episode_id': row['episode_id'],
                'start': bounds.get('start'),
                'end': bounds.get('end'),
                'created_at': row['created_at']
            })
        return results


def suppress_differential_fp_texts(db) -> int:
    """One-shot backfill (2.76.0): suppress false-positive correction text from a rejected dai_differential hold.

    A rejected differential-hold marker stays in episode_details.ad_markers_json
    with detection_stage=='dai_differential' even after hold_reason is popped, so
    its text_snippet was feeding cross-episode FP matching and poisoning other
    episodes with text that was only ever a hold candidate.

    Sets fp_suppressed=1 on every false_positive correction whose original_bounds
    match (0.5s tolerance on both edges) such a marker. Never deletes rows.
    Returns the count suppressed.
    """
    conn = db.get_connection()
    rows = conn.execute(
        """SELECT id, podcast_id, episode_id, original_bounds FROM pattern_corrections
           WHERE correction_type = 'false_positive'
             AND text_snippet IS NOT NULL
             AND COALESCE(fp_suppressed, 0) = 0"""
    ).fetchall()

    suppressed = 0
    for row in rows:
        bounds = _parse_bounds(row['original_bounds'])
        if not bounds or not row['episode_id']:
            continue

        episode_matches = conn.execute(
            "SELECT id FROM episodes WHERE podcast_id = ? AND episode_id = ?",
            (row['podcast_id'], row['episode_id'])
        ).fetchall()
        if not episode_matches:
            continue

        episode_row = conn.execute(
            "SELECT ad_markers_json FROM episode_details WHERE episode_id = ?",
            (episode_matches[0]['id'],)
        ).fetchone()
        markers = parse_ad_markers(episode_row['ad_markers_json']) if episode_row else None
        if markers is None:
            continue

        matched = False
        for m in markers:
            if not isinstance(m, dict) or m.get('detection_stage') != 'dai_differential':
                continue
            try:
                m_start = float(m.get('start'))
                m_end = float(m.get('end'))
            except (TypeError, ValueError):
                continue
            if abs(m_start - bounds['start']) <= 0.5 and abs(m_end - bounds['end']) <= 0.5:
                matched = True
                break
        if matched:
            conn.execute(
                "UPDATE pattern_corrections SET fp_suppressed = 1 WHERE id = ?",
                (row['id'],)
            )
            suppressed += 1

    if suppressed:
        conn.commit()
    return suppressed
