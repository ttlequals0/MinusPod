"""Statistics and token usage mixin for MinusPod database."""
import json
import logging
import math
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import NamedTuple

from config import SYSTEMONE_PROVIDERS, normalize_model_key
from database.error_text import STATS_ERROR_FIELDS as _STATS_ERROR_FIELDS, redact_error, redact_json_fields
from database.podcasts import ONEOFF_KIND
from utils.app_version import APP_VERSION as __version__
from utils.sql import chunked
from utils.time import ISO_FORMAT, parse_iso_utc, resolve_display_timezone

logger = logging.getLogger(__name__)

_SNAP_WINDOW_DAYS = 90
_SNAP_MAX_EPISODES = 2000
_SNAP_FILL_BUSY_MS = 1000
_SNAP_FILL_CHUNK = 200
_ADDRESSING_MODES = ('timestamps', 'segment_ids')
_REVIEWER_VERDICT_KEYS = {
    'confirmed': 'confirmed', 'adjust': 'adjusted', 'reject': 'rejected',
    'resurrect': 'resurrected', 'inconclusive': 'inconclusive', 'failure': 'failed',
}


def _blank_by_mode(fields: dict) -> dict:
    """One fresh copy of `fields` per addressing mode."""
    return {mode: dict(fields) for mode in _ADDRESSING_MODES}


def _marker_snap_dist(marker) -> tuple[str, float] | None:
    """(addressing_mode, distance from the model's raw bounds) for a snappable marker."""
    if not isinstance(marker, dict) or marker.get('addressing_mode') not in _ADDRESSING_MODES:
        return None
    try:
        return marker['addressing_mode'], (abs(marker['start'] - marker['llm_start'])
                                           + abs(marker['end'] - marker['llm_end']))
    except (KeyError, TypeError):
        return None

# SQL fragment for one episode's saved seconds, NULL unless it actually got
# shorter. Shared between get_dashboard_stats and get_stats_by_podcast (#727)
# so both agree on what counts as "saved time".
_SAVED_SECONDS_CASE_SQL = (
    "CASE WHEN e.original_duration > 0 AND e.new_duration > 0 "
    "AND e.new_duration < e.original_duration "
    "THEN e.original_duration - e.new_duration END"
)

def _mode_not_in_sql(modes, alias=''):
    """SQL true for history rows whose processing_stats mode is none of ``modes``."""
    column = f"{alias}.processing_stats_json" if alias else "processing_stats_json"
    listed = ", ".join(f"'{mode}'" for mode in modes)
    return (f"COALESCE(CASE WHEN json_valid({column}) "
            f"THEN json_extract({column}, '$.mode') END, '') NOT IN ({listed})")


# Stream previews are not processing runs: totals skip them, the history list keeps them.
_NOT_STREAM_SQL = _mode_not_in_sql(('stream',))
_NOT_STREAM_H_SQL = _mode_not_in_sql(('stream',), 'h')
_NOT_CHAPTERS_OR_STREAM_SQL = _mode_not_in_sql(('chapters', 'stream'))
_NOT_CHAPTERS_OR_STREAM_H_SQL = _mode_not_in_sql(('chapters', 'stream'), 'h')

# An episode counts toward episode-scoped stats once it has at least one
# completed processing_history row. Shared for the same reason as above.
_PROCESSED_EPISODE_EXISTS_SQL = (
    "EXISTS (SELECT 1 FROM processing_history h "  # noqa: S608
    "WHERE h.episode_id = e.episode_id AND h.podcast_id = e.podcast_id "
    f"AND h.status = 'completed' AND {_NOT_STREAM_H_SQL})"
)


def _anthropic_cache_read_multiplier(model_id: str | None) -> Decimal:
    """Return the Anthropic cache-read multiplier for a normalized model ID."""
    model_name = (model_id or '').rsplit('/', 1)[-1].lower()
    if model_name.endswith('-latest'):
        model_name = model_name[:-7]
    model_key = normalize_model_key(model_name)
    if model_key in ('claudeopus55', 'claudesonnet55', 'claudeopus56', 'claudesonnet56'):
        return Decimal('0.05')
    if model_key in ('claudefable51', 'claudemythos51'):
        return Decimal('0.025')
    return Decimal('0.1')


_ERROR_CLASS_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,63}')


def _safe_error_class(value) -> str | None:
    """An exception class name or None; anything else (a message, a URL) is dropped."""
    return value if isinstance(value, str) and _ERROR_CLASS_RE.fullmatch(value) else None


def _ledger_row_is_billable(state: str, input_tokens, output_tokens, cost: float) -> bool:
    """Whether a finalized ledger row contributes to usage totals."""
    tokens_known = input_tokens is not None and output_tokens is not None
    if state == 'inconclusive':
        return (((input_tokens or 0) > 0 or (output_tokens or 0) > 0)
                or cost != 0)
    if not (state == 'success'
            or (state == 'failure' and (tokens_known or cost != 0))):
        return False
    return (state == 'success' and not tokens_known
            or (input_tokens or 0) > 0 or (output_tokens or 0) > 0 or cost != 0)


# SQL mirror of _ledger_row_is_billable, for GROUP BY aggregates that must
# filter in SQL rather than materialising every ledger row in Python.
_LEDGER_BILLABLE_SQL = (
    "((state = 'success' AND (input_tokens IS NULL OR output_tokens IS NULL)) "
    "OR ((state IN ('success', 'inconclusive') OR (state = 'failure' AND input_tokens IS NOT NULL "
    "AND output_tokens IS NOT NULL)) "
    "AND (COALESCE(input_tokens, 0) > 0 OR COALESCE(output_tokens, 0) > 0)) "
    "OR (state IN ('success', 'inconclusive', 'failure') AND cost_usd IS NOT NULL "
    "AND CAST(cost_usd AS REAL) != 0))"
)


# unary + on state keeps the state index out, so the created_at index serves the order and ends the scan
_LAST_LLM_CALL_SQL = (
    "SELECT finalized_at, state, provider_key, configured_model, error_class FROM llm_call_usage "
    "WHERE finalized_at IS NOT NULL AND +state IN ('success', 'failure') AND phase_key != 'probe' "
    "ORDER BY created_at DESC LIMIT 1"
)
_BARE_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def _day_window(value: str, zone=timezone.utc) -> tuple[str, str] | None:
    """(start, next_start) UTC ISO instants of the local day in `zone` that `value` names, or None.

    A bare date is that local day; a timestamp is mapped to its local day. DST days run 23 or 25 hours."""
    if not value:
        return None
    text = value.strip()
    if _BARE_DATE_RE.match(text):
        try:
            day = datetime.strptime(text, '%Y-%m-%d').date()
        except ValueError:
            return None
    else:
        dt = parse_iso_utc(text)
        if dt is None:
            try:
                day = datetime.strptime(text[:10], '%Y-%m-%d').date()
            except ValueError:
                return None
        else:
            day = dt.astimezone(zone).date()
    start = datetime(day.year, day.month, day.day, tzinfo=zone)
    following = day + timedelta(days=1)
    end = datetime(following.year, following.month, following.day, tzinfo=zone)
    return (start.astimezone(timezone.utc).strftime(ISO_FORMAT),
            end.astimezone(timezone.utc).strftime(ISO_FORMAT))


def _local_day_start(value: str, zone=timezone.utc) -> str | None:
    """Start of the local day in `zone` as a UTC ISO instant, or None if `value` cannot be parsed."""
    window = _day_window(value, zone)
    return window[0] if window else None


def _date_range_clauses(column, from_date, to_date, zone=timezone.utc) -> tuple[list, list]:
    """Half-open whole-local-day range clauses and params for a timestamp column."""
    clauses = []
    params: list = []
    if from_date:
        clauses.append(f'{column} >= ?')
        params.append(_local_day_start(from_date, zone) or from_date)
    if to_date:
        window = _day_window(to_date, zone)
        if window:
            clauses.append(f'{column} < ?')
            params.append(window[1])
        else:
            clauses.append(f'{column} <= ?')
            params.append(to_date)
    return clauses, params


def _build_ledger_filters(from_date=None, to_date=None, podcast_slug=None,
                          provider=None, model=None, zone=timezone.utc) -> tuple[str, list]:
    """WHERE fragment (leading ' AND ...') and params shared by the model-usage and episode-cost lists.

    Dates are whole local days of `zone` in a half-open range, so the day's final second
    is kept for any timestamp precision (a textual <= dropped 'T23:59:59Z' under 'T23:59:59.999Z')."""
    clauses, params = _date_range_clauses('created_at', from_date, to_date, zone)
    if podcast_slug:
        clauses.append("podcast_id IN (SELECT id FROM podcasts WHERE slug = ?)")
        params.append(podcast_slug)
    if provider:
        clauses.append("provider_key = ?")
        params.append(provider)
    if model:
        clauses.append("configured_model = ?")
        params.append(model)
    if not clauses:
        return "", params
    return " AND " + " AND ".join(clauses), params


class BillableTotals(NamedTuple):
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    cost: Decimal
    has_unknown_cost: bool


class ModelRate(NamedTuple):
    input_per_mtok: float
    output_per_mtok: float
    cache_read_per_mtok: float | None
    revision: str


def _sum_billable_rows(rows) -> BillableTotals:
    """Token and known-cost totals over the billable rows of a finalized-ledger result set."""
    total_input = 0
    total_output = 0
    total_cache_read = 0
    total_cache_write = 0
    total_cost = Decimal('0')
    has_unknown_cost = False
    for row in rows:
        cost = float(row['cost_usd']) if row['cost_usd'] is not None else 0.0
        if not _ledger_row_is_billable(
                row['state'], row['input_tokens'], row['output_tokens'], cost):
            continue
        total_input += row['input_tokens'] or 0
        total_output += row['output_tokens'] or 0
        total_cache_read += row['cache_read_tokens'] or 0
        total_cache_write += row['cache_write_tokens'] or 0
        if row['cost_usd'] is not None:
            total_cost += Decimal(row['cost_usd'])
        else:
            has_unknown_cost = True
    return BillableTotals(total_input, total_output, total_cache_read,
                          total_cache_write, total_cost, has_unknown_cost)


def _safe_systemone_diagnostics(value) -> str:
    """Serialize only bounded error categories and numeric evidence."""
    if not isinstance(value, dict):
        return '{}'
    safe = {}
    for key in ('provider', 'outcome', 'error_type'):
        item = value.get(key)
        if isinstance(item, str) and len(item) <= 64:
            safe[key] = item
    allowed = {'reason', 'stage', 'validation_rule', 'numeric_details'}
    nested_allowed = {
        'expected_count', 'actual_count', 'actual', 'expected_total', 'actual_total', 'tolerance',
    }
    def clean_details(details):
        clean = {}
        for key, item in details.items():
            if key not in allowed:
                continue
            if isinstance(item, str) and len(item) <= 64:
                clean[key] = item
            elif (isinstance(item, (int, float)) and not isinstance(item, bool)
                  and math.isfinite(item)):
                clean[key] = item
            elif key == 'numeric_details' and isinstance(item, dict):
                nested = {}
                for nested_key, nested_value in item.items():
                    if nested_key not in nested_allowed:
                        continue
                    if (isinstance(nested_value, (int, float))
                            and not isinstance(nested_value, bool)
                            and math.isfinite(nested_value)):
                        nested[nested_key] = nested_value
                if nested:
                    clean[key] = nested
        return clean

    error_details = value.get('error_details')
    if isinstance(error_details, dict):
        clean = clean_details(error_details)
        if clean:
            safe['error_details'] = clean
    return json.dumps(safe, separators=(',', ':'), sort_keys=True)


def _cleanup_usage_summary(rows):
    rows = [row for row in rows if row['dispatch_count'] is None or row['dispatch_count'] > 0]
    return {
        'requests': sum(row['dispatch_count'] or 1 for row in rows),
        'inputTokens': sum(row['input_tokens'] or 0 for row in rows),
        'outputTokens': sum(row['output_tokens'] or 0 for row in rows),
        'knownCostUsd': str(sum((Decimal(row['cost_usd']) for row in rows
                                 if row['cost_usd'] is not None), Decimal('0'))),
        'unknownUsageRequestCount': sum(row['input_tokens'] is None or row['output_tokens'] is None
                                        for row in rows),
        'unknownCostRequestCount': sum(row['cost_usd'] is None for row in rows),
    }


def _history_where(status_filter, podcast_slug) -> tuple[str, list]:
    """WHERE sql and params for the processing_history status/feed filters."""
    where_clauses = []
    params = []
    if status_filter and status_filter in ('completed', 'failed'):
        where_clauses.append("status = ?")
        params.append(status_filter)
    if podcast_slug:
        where_clauses.append("podcast_slug = ?")
        params.append(podcast_slug)
    return (" AND ".join(where_clauses) if where_clauses else "1=1"), params


class StatsMixin:
    """Statistics, token usage, and processing history methods."""

    def get_stats(self) -> dict:
        """Get database statistics."""
        conn = self.get_connection()

        # Podcast count
        cursor = conn.execute("SELECT COUNT(*) FROM podcasts")
        podcast_count = cursor.fetchone()[0]

        # Episode counts by status
        cursor = conn.execute("""
            SELECT status, COUNT(*) as count
            FROM episodes
            GROUP BY status
        """)
        status_counts = {row['status']: row['count'] for row in cursor}

        # Total episodes
        total_episodes = sum(status_counts.values())

        return {
            'podcast_count': podcast_count,
            'episode_count': total_episodes,
            'episodes_by_status': status_counts,
        }

    def get_feeds_config(self) -> list[dict]:
        """Get feed configuration in feeds.json format for compatibility."""
        conn = self.get_connection()
        cursor = conn.execute(
            "SELECT slug, source_url FROM podcasts WHERE source_url != ''"
        )
        return [
            {'in': row['source_url'], 'out': f"/{row['slug']}"}
            for row in cursor
        ]

    # ========== Cumulative Stats Methods ==========

    def _bump_stat(self, conn, key: str, delta: float, clamp_zero: bool = False) -> None:
        """Upsert a delta into the stats key/value table.

        clamp_zero=True floors the value at 0; caller still commits.
        """
        # excluded.value is the (possibly floored) insert value, not the raw
        # delta, so the UPDATE branch needs delta passed again separately or
        # a negative delta on an existing row would add 0 instead of delta.
        insert_value = max(0.0, delta) if clamp_zero else delta
        value_expr = "MAX(0, value + ?)" if clamp_zero else "value + ?"
        conn.execute(
            f"""INSERT INTO stats (key, value, updated_at)
               VALUES (?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
               ON CONFLICT(key) DO UPDATE SET
                 value = {value_expr},
                 updated_at = excluded.updated_at""",  # noqa: S608
            (key, insert_value, delta)
        )

    def _bump_stats(self, conn, deltas: list[tuple[str, float]]) -> None:
        """Upsert several non-clamped stat deltas in one statement.

        Every LLM call bumps the same three global rows; one statement avoids
        tripling the writes held under the write lock. No clamp_zero: use
        _bump_stat for a stat that must not go negative.
        """
        if not deltas:
            return
        values_sql = ", ".join(
            ["(?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))"] * len(deltas))
        params: list = []
        for key, delta in deltas:
            params.extend((key, delta))
        conn.execute(
            f"""INSERT INTO stats (key, value, updated_at)
               VALUES {values_sql}
               ON CONFLICT(key) DO UPDATE SET
                 value = value + excluded.value,
                 updated_at = excluded.updated_at""",  # noqa: S608
            params
        )

    def credit_time_saved(self, slug: str, episode_id: str, saving: float) -> float:
        """Credit the lifetime total_time_saved stat with only this episode's
        unaccredited delta. Returns the delta applied, or 0.0 when the
        episode is unknown."""
        conn = self.get_connection()
        row = conn.execute(
            """SELECT e.id, e.credited_time_saved FROM episodes e
               JOIN podcasts p ON p.id = e.podcast_id
               WHERE p.slug = ? AND e.episode_id = ?""",
            (slug, episode_id)
        ).fetchone()
        if row is None:
            return 0.0

        delta = saving - (row['credited_time_saved'] or 0.0)
        if delta == 0:
            return 0.0

        self._bump_stat(conn, 'total_time_saved', delta, clamp_zero=True)
        conn.execute(
            "UPDATE episodes SET credited_time_saved = ? WHERE id = ?",
            (saving, row['id'])
        )
        conn.commit()
        logger.debug(f"Credited time saved for {slug}/{episode_id}: delta={delta:.1f}s")
        return delta

    def get_total_time_saved(self) -> float:
        """Get the cumulative total time saved across all processed episodes."""
        conn = self.get_connection()
        cursor = conn.execute(
            "SELECT value FROM stats WHERE key = 'total_time_saved'"
        )
        row = cursor.fetchone()
        return row['value'] if row else 0.0

    def get_stat(self, key: str) -> float:
        """Get a single cumulative stat value by key."""
        conn = self.get_connection()
        cursor = conn.execute("SELECT value FROM stats WHERE key = ?", (key,))
        row = cursor.fetchone()
        return row['value'] if row else 0.0

    # ========== Token Usage Methods ==========

    def _resolve_model_rate(self, conn, model_id: str, match_key: str = '') -> ModelRate | None:
        """Resolve current per-mtok rates for a model.

        Returns a ModelRate, or None when nothing resolves. Order: operator
        override, exact match_key, prefix match. `revision` records provenance
        ('override' or '<source>:<updated_at>') so callers can snapshot what priced a call.
        """
        if not match_key:
            match_key = normalize_model_key(model_id)

        override = self.get_model_pricing_override(model_id)
        if override is not None:
            return ModelRate(override['inputCostPerMtok'], override['outputCostPerMtok'],
                             override.get('cacheReadCostPerMtok'), 'override')

        # Exact match on match_key
        cursor = conn.execute(
            "SELECT input_cost_per_mtok, output_cost_per_mtok, cache_read_cost_per_mtok, "
            "source, updated_at "
            "FROM model_pricing WHERE match_key = ?",
            (match_key,)
        )
        row = cursor.fetchone()

        # Prefix match fallback: match_key must cover >= 80% of the lookup key length so
        # short keys don't match distinct longer models ('gpt4o' vs 'gpt4omini').
        # Version-crossing guard: refuse when the first unmatched lookup character is a
        # digit ('claudeopus48' must not match 'claudeopus4', distinct pricing
        # generations); 'claude37sonnetthinking' still matches 'claude37sonnet'.
        if not row:
            cursor = conn.execute(
                """SELECT match_key, input_cost_per_mtok, output_cost_per_mtok,
                          cache_read_cost_per_mtok, source, updated_at
                   FROM model_pricing
                   WHERE ? LIKE match_key || '%'
                     AND length(match_key) >= length(?) * 0.8
                   ORDER BY length(match_key) DESC""",
                (match_key, match_key)
            )
            for candidate in cursor:
                matched_key = candidate['match_key']
                remainder = match_key[len(matched_key):]
                # Also blocks same-generation minor-version prefixes (e.g. claudesonnet45 -> claudesonnet4).
                if remainder and remainder[0].isdigit():
                    logger.warning(
                        f"Cost lookup: refusing version-crossing prefix match "
                        f"'{match_key}' -> '{matched_key}' (next char is a digit)"
                    )
                    continue
                row = candidate
                logger.info(
                    f"Cost lookup: prefix match '{match_key}' -> '{matched_key}' "
                    f"-- verify pricing is correct"
                )
                break

        if not row:
            return None

        input_per_mtok = row['input_cost_per_mtok']
        output_per_mtok = row['output_cost_per_mtok']
        # Clamp legacy negative pricing (#237).
        if input_per_mtok < 0 or output_per_mtok < 0:
            logger.warning(
                "Clamping negative pricing for model '%s' (in=%s out=%s)",
                model_id, input_per_mtok, output_per_mtok,
            )
            input_per_mtok = max(0.0, input_per_mtok)
            output_per_mtok = max(0.0, output_per_mtok)

        cache_read_per_mtok = row['cache_read_cost_per_mtok']
        if cache_read_per_mtok is not None and cache_read_per_mtok < 0:
            cache_read_per_mtok = None

        return ModelRate(input_per_mtok, output_per_mtok, cache_read_per_mtok,
                         f"{row['source']}:{row['updated_at']}")

    def _apply_token_usage_counters(self, conn, model_id: str,
                                    input_tokens: int, output_tokens: int,
                                    cost: float) -> None:
        """Upsert the per-model token_usage row and bump global stats.

        Takes a conn so finalize_llm_attempt writes counters in its own transaction; caller commits.
        """
        match_key = normalize_model_key(model_id)
        conn.execute(
            """INSERT INTO token_usage
                   (model_id, match_key, total_input_tokens, total_output_tokens,
                    total_cost, call_count, updated_at)
               VALUES (?, ?, ?, ?, ?, 1, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
               ON CONFLICT(model_id) DO UPDATE SET
                 match_key = excluded.match_key,
                 total_input_tokens = total_input_tokens + excluded.total_input_tokens,
                 total_output_tokens = total_output_tokens + excluded.total_output_tokens,
                 total_cost = total_cost + excluded.total_cost,
                 call_count = call_count + 1,
                 updated_at = excluded.updated_at""",
            (model_id, match_key, input_tokens, output_tokens, cost)
        )

        self._bump_stats(conn, [
            ('total_input_tokens', float(input_tokens)),
            ('total_output_tokens', float(output_tokens)),
            ('total_llm_cost', cost),
        ])

    def begin_llm_attempt(self, *, run_id, podcast_id, episode_id, phase_key,
                          invoking_pass, provider_key, configured_model,
                          window_label=None, credential_slot='primary',
                          reserved_tokens=None, logical_call_id=None) -> str:
        """Insert an in_flight llm_call_usage row; return a new attempt_id."""
        return self.reserve_llm_attempt(
            run_id=run_id, podcast_id=podcast_id, episode_id=episode_id,
            phase_key=phase_key, invoking_pass=invoking_pass,
            provider_key=provider_key, configured_model=configured_model,
            window_label=window_label, credential_slot=credential_slot,
            reserved_tokens=reserved_tokens,
            logical_call_id=logical_call_id)['attempt_id']

    def reserve_llm_attempt(self, *, run_id, podcast_id, episode_id, phase_key,
                            invoking_pass, provider_key, configured_model,
                            window_label=None, credential_slot='primary',
                            reserved_tokens=None, caps=None,
                            logical_call_id=None, cleanup_run_id=None,
                            cleanup_pattern_id=None, dispatch_count=1) -> dict:
        """Reserve one request against the manual caps by inserting its in_flight ledger row, or refuse at a cap.

        The row is the reservation: the window count and insert share one BEGIN
        IMMEDIATE transaction, so concurrent gunicorn workers cannot all see room and
        dispatch. `caps` is {rpm, rpd, tpm, minute_since, day_since}; omit it (probe,
        tests) to insert unconditionally. Returns {'attempt_id', 'blocked', 'oldest'};
        attempt_id is None when blocked names the refusing cap.
        """
        attempt_id = str(uuid.uuid4())
        row = (attempt_id, logical_call_id, run_id, cleanup_run_id, cleanup_pattern_id,
               podcast_id, episode_id, phase_key,
               invoking_pass, window_label, provider_key, credential_slot,
               configured_model, dispatch_count, reserved_tokens)
        # No cap configured means nothing to reserve against, so the write
        # lock BEGIN IMMEDIATE takes up front would only add contention.
        if not any((caps or {}).get(name, 0) > 0 for name in ('rpm', 'rpd', 'tpm')):
            conn = self.get_connection()
            self._insert_llm_attempt(conn, row)
            conn.commit()
            return {'attempt_id': attempt_id, 'blocked': None, 'oldest': None}
        with self.transaction(immediate=True) as conn:
            blocked, oldest = self._llm_cap_blocked(
                conn, provider_key, credential_slot, caps)
            if blocked is not None:
                return {'attempt_id': None, 'blocked': blocked, 'oldest': oldest}
            self._insert_llm_attempt(conn, row)
        return {'attempt_id': attempt_id, 'blocked': None, 'oldest': None}

    @staticmethod
    def _insert_llm_attempt(conn, row: tuple) -> None:
        conn.execute(
            """INSERT INTO llm_call_usage
                   (attempt_id, logical_call_id, run_id, cleanup_run_id, cleanup_pattern_id,
                    podcast_id, episode_id, phase_key,
                    invoking_pass, window_label, provider_key, credential_slot,
                    configured_model, state, dispatch_count, reserved_tokens)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'in_flight', ?, ?)""",
            row
        )

    def record_systemone_call_diagnostics(self, *, logical_call_id, run_id,
                                          podcast_id, episode_id, provider_key,
                                          credential_slot, configured_model,
                                          phase_key, window_label, created_at=None,
                                          logical_latency_ms, outcome,
                                          reason=None, stage=None,
                                          diagnostics=None) -> None:
        """Store one logical adapter result without duplicating request usage."""
        allowed_outcomes = {'completed', 'failed', 'inconclusive'}
        if outcome not in allowed_outcomes:
            outcome = 'failed'
        reason = redact_error(reason) if isinstance(reason, str) else None
        reason = reason if reason and len(reason) <= 64 else None
        stage = stage if isinstance(stage, str) and len(stage) <= 64 else None
        conn = self.get_connection()
        conn.execute(
            """INSERT OR REPLACE INTO systemone_call_diagnostics
               (logical_call_id, run_id, podcast_id, episode_id, provider_key,
                credential_slot, configured_model, phase_key, window_label,
                created_at,
                logical_latency_ms, outcome, reason, stage, diagnostics_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now')), ?, ?, ?, ?, ?)""",
            (logical_call_id, run_id, podcast_id, episode_id, provider_key,
             credential_slot, configured_model, phase_key, window_label,
             created_at,
             logical_latency_ms, outcome, reason, stage,
             _safe_systemone_diagnostics(diagnostics)),
        )
        conn.commit()

    def _llm_cap_blocked(self, conn, provider_key: str, credential_slot: str,
                         caps: dict | None) -> tuple[str | None, str | None]:
        """(cap name, oldest contributing created_at) when a manual cap is
        already met inside this transaction, else (None, None)."""
        if not caps:
            return None, None
        day_since = caps.get('day_since')
        if caps.get('rpd', 0) > 0 and day_since:
            if self._count_llm_daily_requests(conn, provider_key, credential_slot,
                                              day_since) >= caps['rpd']:
                return 'rpd', None
        minute_since = caps.get('minute_since')
        if caps.get('rpm', 0) > 0 and minute_since:
            if self._count_llm_dispatches(conn, provider_key, credential_slot,
                                          minute_since) >= caps['rpm']:
                return 'rpm', self._oldest_llm_attempt(
                    conn, provider_key, credential_slot, minute_since)
        if caps.get('tpm', 0) > 0 and minute_since:
            if self._sum_llm_tokens(conn, provider_key, credential_slot,
                                    minute_since) >= caps['tpm']:
                return 'tpm', self._oldest_llm_token_attempt(
                    conn, provider_key, credential_slot, minute_since)
        return None, None

    @staticmethod
    def _count_llm_dispatches(conn, provider_key: str, credential_slot: str,
                              since_iso: str) -> int:
        row = conn.execute(
            """SELECT COALESCE(SUM(CASE WHEN finalized_at IS NULL THEN MAX(COALESCE(dispatch_count, 1), 1)
                                ELSE COALESCE(dispatch_count, 1) END), 0) AS n
               FROM llm_call_usage
               WHERE provider_key = ?
                 AND (credential_slot = ? OR (credential_slot IS NULL AND ? = 'primary'))
                 AND created_at >= ?""",
            (provider_key, credential_slot, credential_slot, since_iso)
        ).fetchone()
        return int(row['n']) if row else 0

    @staticmethod
    def _count_llm_daily_requests(conn, provider_key: str, credential_slot: str,
                                  since_iso: str) -> int:
        """Requests using daily quota (in flight, succeeded, or output before failing); a finalized row counts once."""
        row = conn.execute(
            """SELECT COALESCE(SUM(CASE
                        WHEN finalized_at IS NULL THEN MAX(COALESCE(dispatch_count, 1), 1)
                        WHEN state = 'success' OR COALESCE(output_tokens, 0) > 0 THEN 1
                        ELSE 0 END), 0) AS n
               FROM llm_call_usage
               WHERE provider_key = ?
                 AND (credential_slot = ? OR (credential_slot IS NULL AND ? = 'primary'))
                 AND created_at >= ?""",
            (provider_key, credential_slot, credential_slot, since_iso)
        ).fetchone()
        return int(row['n']) if row else 0

    @staticmethod
    def _oldest_llm_attempt(conn, provider_key: str, credential_slot: str,
                            since_iso: str) -> str | None:
        row = conn.execute(
            """SELECT MIN(created_at) AS oldest FROM llm_call_usage
               WHERE provider_key = ?
                 AND (credential_slot = ? OR (credential_slot IS NULL AND ? = 'primary'))
                 AND created_at >= ? AND (finalized_at IS NULL OR COALESCE(dispatch_count, 1) > 0)""",
            (provider_key, credential_slot, credential_slot, since_iso)
        ).fetchone()
        return row['oldest'] if row and row['oldest'] else None

    @staticmethod
    def _sum_llm_tokens(conn, provider_key: str, credential_slot: str,
                        since_iso: str) -> int:
        row = conn.execute(
            """SELECT COALESCE(SUM(CASE WHEN finalized_at IS NOT NULL
                                        THEN COALESCE(input_tokens, 0)
                                             + COALESCE(output_tokens, 0)
                                        ELSE COALESCE(reserved_tokens, 0) END), 0) AS n
               FROM llm_call_usage
               WHERE provider_key = ?
                 AND (credential_slot = ? OR (credential_slot IS NULL AND ? = 'primary'))
                 AND created_at >= ?""",
            (provider_key, credential_slot, credential_slot, since_iso)
        ).fetchone()
        return int(row['n']) if row else 0

    @staticmethod
    def _oldest_llm_token_attempt(conn, provider_key: str, credential_slot: str,
                                  since_iso: str) -> str | None:
        row = conn.execute(
            """SELECT MIN(created_at) AS oldest FROM llm_call_usage
               WHERE provider_key = ?
                 AND (credential_slot = ? OR (credential_slot IS NULL AND ? = 'primary'))
                 AND created_at >= ?
                 AND ((finalized_at IS NOT NULL
                       AND (input_tokens IS NOT NULL OR output_tokens IS NOT NULL))
                      OR (finalized_at IS NULL AND reserved_tokens IS NOT NULL))""",
            (provider_key, credential_slot, credential_slot, since_iso)
        ).fetchone()
        return row['oldest'] if row and row['oldest'] else None

    def bump_llm_attempt_dispatches(self, attempt_id: str, delta: int = 1) -> None:
        """Count another SDK dispatch (a provider-adapter compatibility retry)
        against an in-flight attempt, so manual request caps see it."""
        conn = self.get_connection()
        conn.execute(
            "UPDATE llm_call_usage SET dispatch_count = COALESCE(dispatch_count, 1) + ? "
            "WHERE attempt_id = ?",
            (delta, attempt_id)
        )
        conn.commit()

    def count_recent_llm_attempts(self, provider_key: str, credential_slot: str,
                                  since_iso: str) -> int:
        """SDK dispatches for one (provider, slot) with created_at >= since_iso.

        Counts dispatch_count, not rows: an adapter retry makes several requests
        per attempt. NULL credential_slot (historical rows) reads as 'primary'.
        Backs the manual per-provider RPM/RPD throttle.
        """
        return self._count_llm_dispatches(
            self.get_connection(), provider_key, credential_slot, since_iso)

    def count_daily_llm_requests(self, provider_key: str, credential_slot: str,
                                 since_iso: str) -> int:
        """Requests for one (provider, slot) since since_iso that count toward the manual daily cap."""
        return self._count_llm_daily_requests(
            self.get_connection(), provider_key, credential_slot, since_iso)

    def oldest_recent_llm_attempt(self, provider_key: str, credential_slot: str,
                                  since_iso: str) -> str | None:
        """created_at of the oldest (provider, slot) attempt at or after
        since_iso, or None when the window holds none. NULL slot reads as
        'primary'."""
        return self._oldest_llm_attempt(
            self.get_connection(), provider_key, credential_slot, since_iso)

    def sum_recent_llm_tokens(self, provider_key: str, credential_slot: str,
                              since_iso: str) -> int:
        """Tokens charged to one (provider, slot) with created_at >= since_iso.

        Reservation-based: an in-flight row counts its dispatch-time estimate
        (prompt + max_tokens), a finalized row its actual usage, so one large call
        cannot cross the TPM cap unseen. NULL slot reads as 'primary'.
        """
        return self._sum_llm_tokens(
            self.get_connection(), provider_key, credential_slot, since_iso)

    def oldest_recent_llm_token_attempt(self, provider_key: str,
                                        credential_slot: str,
                                        since_iso: str) -> str | None:
        """created_at of the oldest token-contributing (provider, slot) row at
        or after since_iso, reserved or finalized, or None. TPM reset."""
        return self._oldest_llm_token_attempt(
            self.get_connection(), provider_key, credential_slot, since_iso)

    def finalize_llm_attempt(self, attempt_id: str, *, state: str,
                             returned_model=None, input_tokens=None,
                             output_tokens=None, cache_read_tokens=None,
                             cache_write_tokens=None, reasoning_tokens=None,
                             provider_reported_cost_usd=None,
                             dispatch_latency_ms=None,
                             call_latency_ms=None, actual_dispatch_count=None,
                             error_class=None) -> float:
        """Finalize one ledger attempt and derive counters when billable.

        Cost/cost_source: provider_reported_cost_usd wins ('provider_reported'); else a
        resolved rate over known tokens ('estimated', or 'explicit_zero' for a 0/0
        rate); else 'unknown' with cost_usd NULL. Counters (token_usage + global
        stats) update in this transaction only if the attempt meets
        _ledger_row_is_billable. Missing usage on success stays visible as unknown
        cost; reported cost on failure still counts. Cancelled and unbilled failures
        update the ledger row only.
        """
        conn = self.get_connection()
        row = conn.execute(
            "SELECT configured_model, provider_key FROM llm_call_usage WHERE attempt_id = ?",
            (attempt_id,)
        ).fetchone()
        if row is None:
            logger.warning(f"finalize_llm_attempt: unknown attempt_id '{attempt_id}'")
            return 0.0
        configured_model = row['configured_model']

        tokens_known = input_tokens is not None and output_tokens is not None
        cost_usd = None
        cost_source = 'unknown'
        rate_snapshot = None
        pricing_revision = None
        cost = 0.0

        if provider_reported_cost_usd is not None:
            cost_source = 'provider_reported'
            cost_dec = Decimal(str(provider_reported_cost_usd))
            cost_usd = str(cost_dec)
            cost = float(cost_dec)
        elif tokens_known or (row['provider_key'] == 'typesafe' and input_tokens is not None):
            if row['provider_key'] == 'typesafe':
                resolved = ModelRate(0.042, 0.0, None, 'typesafe-v1')
            else:
                resolved = self._resolve_model_rate(conn, configured_model)
            # An endpoint alias may resolve to a differently-named priced model.
            if resolved is None and returned_model and returned_model != configured_model:
                resolved = self._resolve_model_rate(conn, returned_model)
            if resolved is not None:
                input_per_mtok = resolved.input_per_mtok
                output_per_mtok = resolved.output_per_mtok
                cache_read_per_mtok = resolved.cache_read_per_mtok
                if input_per_mtok == 0 and output_per_mtok == 0:
                    cost_source = 'explicit_zero'
                    cost_dec = Decimal('0')
                else:
                    cost_source = 'estimated'
                    mtok = Decimal(1_000_000)
                    billed_input = Decimal(input_tokens)
                    rates = {
                        'inputCostPerMtok': input_per_mtok,
                        'outputCostPerMtok': output_per_mtok,
                    }
                    cost_dec_cache = Decimal('0')
                    if row['provider_key'] == 'anthropic' and (
                            cache_read_tokens or cache_write_tokens):
                        read_multiplier = _anthropic_cache_read_multiplier(
                            returned_model or configured_model)
                        write_multiplier = Decimal('1.25')
                        read_tokens = Decimal(cache_read_tokens or 0)
                        write_tokens = Decimal(cache_write_tokens or 0)
                        billed_input += (
                            read_tokens * (read_multiplier - 1)
                            + write_tokens * (write_multiplier - 1)
                        )
                        rates['cacheReadCostPerMtok'] = float(
                            Decimal(str(input_per_mtok)) * read_multiplier)
                        rates['cacheWriteCostPerMtok'] = float(
                            Decimal(str(input_per_mtok)) * write_multiplier)
                    elif cache_read_tokens and cache_read_per_mtok is not None:
                        # Cached share bills at the cache rate, the rest at the input rate.
                        read_tokens = min(Decimal(cache_read_tokens), billed_input)
                        cache_rate = Decimal(str(cache_read_per_mtok))
                        billed_input -= read_tokens
                        cost_dec_cache = read_tokens / mtok * cache_rate
                        rates['cacheReadCostPerMtok'] = float(cache_rate)
                    cost_dec = (
                        billed_input / mtok * Decimal(str(input_per_mtok))
                        + Decimal(output_tokens or 0) / mtok * Decimal(str(output_per_mtok))
                        + cost_dec_cache
                    )
                    rate_snapshot = json.dumps(rates)
                    pricing_revision = resolved.revision
                cost_usd = str(cost_dec)
                cost = float(cost_dec)

        # Guard on finalized_at IS NULL so a duplicate finalize is a no-op:
        # counters must not double-count when an attempt is finalized twice
        # (recovery, retry). A repeat returns the already-recorded cost.
        cursor = conn.execute(
            """UPDATE llm_call_usage SET
                   finalized_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now'),
                   state = ?, returned_model = ?, input_tokens = ?,
                   output_tokens = ?, cache_read_tokens = ?,
                   cache_write_tokens = ?, reasoning_tokens = ?, cost_usd = ?,
                   cost_source = ?, rate_snapshot = ?, pricing_revision = ?,
                   dispatch_latency_ms = ?, call_latency_ms = ?,
                   dispatch_count = COALESCE(?, dispatch_count),
                   error_class = ?
               WHERE attempt_id = ? AND finalized_at IS NULL""",
            (state, returned_model, input_tokens, output_tokens,
             cache_read_tokens, cache_write_tokens, reasoning_tokens,
             cost_usd, cost_source, rate_snapshot, pricing_revision,
             dispatch_latency_ms, call_latency_ms, actual_dispatch_count,
             _safe_error_class(error_class), attempt_id)
        )
        if cursor.rowcount == 0:
            conn.commit()
            existing = conn.execute(
                "SELECT cost_usd FROM llm_call_usage WHERE attempt_id = ?",
                (attempt_id,)
            ).fetchone()
            if existing is not None and existing['cost_usd'] is not None:
                return float(existing['cost_usd'])
            return 0.0

        counter_input = input_tokens or 0
        counter_output = output_tokens or 0
        if _ledger_row_is_billable(state, input_tokens, output_tokens, cost):
            self._apply_token_usage_counters(
                conn, configured_model, counter_input, counter_output, cost)

        conn.commit()
        return cost

    def set_llm_call_latency(self, attempt_id: str, latency_ms: int) -> None:
        """Set logical-call latency on its first request row once."""
        conn = self.get_connection()
        conn.execute(
            "UPDATE llm_call_usage SET call_latency_ms = ? "
            "WHERE attempt_id = ? AND call_latency_ms IS NULL",
            (latency_ms, attempt_id),
        )
        conn.commit()

    def finalize_llm_attempt_from_response(self, attempt_id: str, state: str,
                                           response, *, dispatch_latency_ms=None,
                                           call_latency_ms=None, error_class=None) -> float:
        """finalize_llm_attempt fed from a provider response object.

        Guards every field a client may leave unset or mistype, so the dispatch
        path and rate-limit probe extract usage, model and cost identically.
        Returns the cost.
        """
        usage = getattr(response, 'usage', None)
        if not isinstance(usage, dict):
            usage = {}
        returned_model = getattr(response, 'returned_model', None)
        if not isinstance(returned_model, str):
            returned_model = None
        provider_cost = getattr(response, 'provider_reported_cost_usd', None)
        if isinstance(provider_cost, bool) or not isinstance(provider_cost, (int, float)):
            provider_cost = None
        actual_dispatch_count = getattr(response, 'actual_dispatch_count', None)
        if (isinstance(actual_dispatch_count, bool) or not isinstance(actual_dispatch_count, int)
                or not 0 <= actual_dispatch_count <= 2**63 - 1):
            actual_dispatch_count = None
        return self.finalize_llm_attempt(
            attempt_id, state=state, returned_model=returned_model,
            input_tokens=usage.get('input_tokens'),
            output_tokens=usage.get('output_tokens'),
            cache_read_tokens=usage.get('cache_read_tokens'),
            cache_write_tokens=usage.get('cache_write_tokens'),
            reasoning_tokens=usage.get('reasoning_tokens'),
            provider_reported_cost_usd=provider_cost,
            dispatch_latency_ms=dispatch_latency_ms,
            call_latency_ms=call_latency_ms,
            actual_dispatch_count=actual_dispatch_count,
            error_class=error_class,
        )

    def get_last_llm_call(self) -> dict | None:
        """The latest finished real call (success or failure; probes and cancellations excluded), or None."""
        row = self.get_connection().execute(_LAST_LLM_CALL_SQL).fetchone()
        return dict(row) if row else None

    def get_run_usage_totals(self, run_id: str) -> dict:
        """Sum one run's finalized billable ledger rows.

        Single source for run totals: processing_history and provider reconcile read
        this rather than a live in-process accumulator, so a late pool worker cannot
        diverge from what was billed.
        """
        conn = self.get_connection()
        rows = conn.execute(
            """SELECT state, input_tokens, output_tokens, cache_read_tokens,
                      cache_write_tokens, cost_usd
               FROM llm_call_usage
               WHERE run_id IS ? AND finalized_at IS NOT NULL""",
            (run_id,)
        ).fetchall()
        totals = _sum_billable_rows(rows)
        return {
            'input_tokens': totals.input_tokens,
            'output_tokens': totals.output_tokens,
            'cost_usd': str(totals.cost),
            'has_unknown_cost': totals.has_unknown_cost,
        }

    def get_episode_run_usage_totals(self, podcast_id: int, episode_id: str) -> dict:
        """get_run_usage_totals for every run of one episode, keyed by run_id,
        in a single scan so a page rendering N runs does not issue N queries.
        Runs with no billable rows are still present with zeroed totals."""
        conn = self.get_connection()
        rows = conn.execute(
            """SELECT run_id, state, input_tokens, output_tokens,
                      cache_read_tokens, cache_write_tokens, cost_usd
               FROM llm_call_usage
               WHERE podcast_id = ? AND episode_id = ? AND finalized_at IS NOT NULL""",
            (podcast_id, episode_id)
        ).fetchall()
        by_run: dict = {}
        for row in rows:
            by_run.setdefault(row['run_id'], []).append(row)
        totals = {}
        for run_id, run_rows in by_run.items():
            t = _sum_billable_rows(run_rows)
            totals[run_id] = {
                'input_tokens': t.input_tokens,
                'output_tokens': t.output_tokens,
                'cache_read_tokens': t.cache_read_tokens,
                'cache_write_tokens': t.cache_write_tokens,
                'cost_usd': str(t.cost),
                'has_unknown_cost': t.has_unknown_cost,
            }
        return totals

    def get_run_provider_spend(self, run_id: str, provider_key: str) -> int:
        """MicroUSD spend of one run's finalized billable ledger rows for one provider.

        Backs budget reconcile so it reads the same ledger sum as get_run_usage_totals.
        """
        conn = self.get_connection()
        rows = conn.execute(
            """SELECT state, input_tokens, output_tokens, cost_usd
               FROM llm_call_usage
               WHERE run_id IS ? AND provider_key = ? AND finalized_at IS NOT NULL""",
            (run_id, provider_key)
        ).fetchall()
        total_cost = Decimal('0')
        for row in rows:
            cost = float(row['cost_usd']) if row['cost_usd'] is not None else 0.0
            if not _ledger_row_is_billable(
                    row['state'], row['input_tokens'], row['output_tokens'], cost):
                continue
            if row['cost_usd'] is not None:
                total_cost += Decimal(row['cost_usd'])
        return round(total_cost * 1_000_000)

    def get_ledger_filter_options(self, *, from_date: str = None, to_date: str = None,
                                  podcast_slug: str = None, tz_name: str = None) -> list[dict]:
        """Distinct (provider, model) pairs in the billable ledger for the Stats filter dropdowns.

        Ordered by provider then model, null rows dropped. Same scope as the list
        endpoints so a value past the first page stays selectable."""
        conn = self.get_connection()
        filter_sql, filter_params = _build_ledger_filters(
            from_date, to_date, podcast_slug, zone=resolve_display_timezone(tz_name))
        rows = conn.execute(
            f"""SELECT DISTINCT provider_key, configured_model
                FROM llm_call_usage
                WHERE finalized_at IS NOT NULL AND {_LEDGER_BILLABLE_SQL}{filter_sql}
                ORDER BY provider_key, configured_model""",  # noqa: S608
            filter_params
        ).fetchall()
        return [{'provider': r['provider_key'], 'model': r['configured_model']}
                for r in rows if r['provider_key'] and r['configured_model']]

    def run_provider_spend_is_incomplete(self, run_id: str, provider_key: str) -> bool:
        """True when the run has a billable call for the provider with unknown cost (cost_usd IS NULL).

        Budget reconcile then keeps a conservative reservation rather than settling
        on an understated subtotal. Same billable predicate as get_run_provider_spend,
        so an all-zero row never counts as missing."""
        conn = self.get_connection()
        row = conn.execute(
            f"""SELECT 1 FROM llm_call_usage
                WHERE run_id IS ? AND provider_key = ? AND finalized_at IS NOT NULL
                  AND {_LEDGER_BILLABLE_SQL} AND cost_usd IS NULL
                LIMIT 1""",  # noqa: S608
            (run_id, provider_key)
        ).fetchone()
        return row is not None

    def get_episode_phase_usage(self, podcast_id: int, episode_id: str) -> dict:
        """Per-run phase/provider/model usage breakdown from the ledger.

        Returns {run_id: [{phaseKey, invokingPass, provider, configuredModel,
        returnedModel, inputTokens, outputTokens, cacheReadTokens,
        cacheWriteTokens, reasoningTokens, costUsd, costSource}, ...]}, one row per
        distinct (phase_key, invoking_pass, provider_key, configured_model); a
        fallback changes configured_model, so a retried phase yields several rows.
        Only finalized billable rows count (as in get_run_usage_totals), so phase
        costs sum to the run subtotal. A group with an 'unknown' cost_source row
        reports costUsd=None and costSource='unknown' instead of understating.
        """
        conn = self.get_connection()
        rows = conn.execute(
            """SELECT run_id, phase_key, invoking_pass, provider_key,
                      configured_model, returned_model, state, input_tokens,
                      output_tokens, cache_read_tokens, cache_write_tokens,
                      reasoning_tokens, cost_usd, cost_source
               FROM llm_call_usage
               WHERE podcast_id = ? AND episode_id = ? AND finalized_at IS NOT NULL
               ORDER BY run_id, created_at""",
            (podcast_id, episode_id)
        ).fetchall()

        groups: dict = {}
        for row in rows:
            cost = float(row['cost_usd']) if row['cost_usd'] is not None else 0.0
            if not _ledger_row_is_billable(
                    row['state'], row['input_tokens'], row['output_tokens'], cost):
                continue
            key = (row['run_id'], row['phase_key'], row['invoking_pass'],
                   row['provider_key'], row['configured_model'])
            group = groups.get(key)
            if group is None:
                group = {
                    'phaseKey': row['phase_key'],
                    'invokingPass': row['invoking_pass'],
                    'provider': row['provider_key'],
                    'configuredModel': row['configured_model'],
                    'returnedModel': row['returned_model'],
                    'inputTokens': 0,
                    'outputTokens': 0,
                    'cacheReadTokens': 0,
                    'cacheWriteTokens': 0,
                    'reasoningTokens': 0,
                    'costUsd': Decimal('0'),
                    'costKnown': True,
                    'costSources': set(),
                }
                groups[key] = group
            group['inputTokens'] += row['input_tokens'] or 0
            group['outputTokens'] += row['output_tokens'] or 0
            group['cacheReadTokens'] += row['cache_read_tokens'] or 0
            group['cacheWriteTokens'] += row['cache_write_tokens'] or 0
            group['reasoningTokens'] += row['reasoning_tokens'] or 0
            if row['returned_model']:
                group['returnedModel'] = row['returned_model']
            if row['cost_usd'] is None:
                group['costKnown'] = False
            else:
                group['costUsd'] += Decimal(row['cost_usd'])
            group['costSources'].add(row['cost_source'])

        result: dict = {}
        for (run_id, *_rest), group in groups.items():
            sources = group.pop('costSources')
            cost_known = group.pop('costKnown')
            if cost_known and 'unknown' not in sources:
                group['costUsd'] = str(group['costUsd'])
                group['costSource'] = sources.pop() if len(sources) == 1 else 'mixed'
            else:
                group['costUsd'] = None
                group['costSource'] = 'unknown'
            result.setdefault(run_id, []).append(group)
        return result

    def get_episode_cumulative_usage(self, podcast_id: int, episode_id: str) -> dict:
        """Sum all finalized billable ledger rows for this episode across every run (lifetime spend).

        As in get_run_usage_totals, cost_usd sums only known-cost rows while
        unknown-cost rows still count toward tokens. ``hasUnknownCost`` flags that
        costUsd may understate the total.
        """
        conn = self.get_connection()
        rows = conn.execute(
            """SELECT state, input_tokens, output_tokens, cache_read_tokens,
                      cache_write_tokens, cost_usd
               FROM llm_call_usage
               WHERE podcast_id = ? AND episode_id = ? AND finalized_at IS NOT NULL""",
            (podcast_id, episode_id)
        ).fetchall()
        totals = _sum_billable_rows(rows)
        return {
            'inputTokens': totals.input_tokens,
            'outputTokens': totals.output_tokens,
            'costUsd': str(totals.cost),
            'hasUnknownCost': totals.has_unknown_cost,
        }

    _MODEL_USAGE_SORT_COLUMNS = {
        'provider': 'provider_key',
        'model': 'configured_model',
        'calls': 'calls',
        'distinctEpisodes': 'distinct_episodes',
        'inputTokens': 'input_tokens',
        'outputTokens': 'output_tokens',
        'knownCostUsd': 'known_cost_usd',
        'unknownCostCount': 'unknown_cost_count',
        'cacheHitRate': 'cache_hit_rate',
    }

    def get_model_usage_stats(self, *, page: int = 1, limit: int = 50,
                              sort_by: str = 'knownCostUsd', sort_dir: str = 'desc',
                              from_date: str = None, to_date: str = None,
                              podcast_slug: str = None, provider: str = None,
                              model: str = None, tz_name: str = None) -> tuple[list[dict], int]:
        """Paginated spend-by-(provider, model) breakdown over the ledger.

        Grouped across every episode; the same model id under two providers stays
        two rows (provider_key is in the GROUP BY). unknownCostCount counts billable
        rows with cost_usd NULL, so an unpriced model shows as incomplete, not $0.
        """
        conn = self.get_connection()
        offset = max(0, (max(1, page) - 1) * limit)
        filter_sql, filter_params = _build_ledger_filters(
            from_date, to_date, podcast_slug, provider, model,
            zone=resolve_display_timezone(tz_name))
        where_sql = f"finalized_at IS NOT NULL AND {_LEDGER_BILLABLE_SQL}{filter_sql}"
        sort_col = self._MODEL_USAGE_SORT_COLUMNS.get(sort_by, 'known_cost_usd')
        sort_dir_sql = 'ASC' if sort_dir.lower() == 'asc' else 'DESC'

        total = conn.execute(
            f"""SELECT COUNT(*) FROM (
                    SELECT 1 FROM llm_call_usage
                    WHERE {where_sql}
                    GROUP BY provider_key, configured_model
                )""",  # noqa: S608
            filter_params
        ).fetchone()[0]

        rows = conn.execute(
            f"""SELECT
                    provider_key,
                    configured_model,
                    COUNT(*) AS calls,
                    COUNT(DISTINCT CASE WHEN podcast_id IS NOT NULL AND episode_id IS NOT NULL
                                         THEN podcast_id || ':' || episode_id END) AS distinct_episodes,
                    COALESCE(SUM(COALESCE(input_tokens, 0)), 0) AS input_tokens,
                    COALESCE(SUM(COALESCE(output_tokens, 0)), 0) AS output_tokens,
                    COALESCE(SUM(COALESCE(cache_read_tokens, 0)), 0) AS cache_read_tokens,
                    COALESCE(SUM(COALESCE(cache_write_tokens, 0)), 0) AS cache_write_tokens,
                    COALESCE(SUM(COALESCE(cache_read_tokens, 0)), 0) * 1.0
                        / NULLIF(SUM(COALESCE(input_tokens, 0)), 0) AS cache_hit_rate,
                    COALESCE(SUM(CASE WHEN cost_usd IS NOT NULL
                                      THEN CAST(cost_usd AS REAL) ELSE 0 END), 0) AS known_cost_usd,
                    SUM(CASE WHEN cost_usd IS NULL THEN 1 ELSE 0 END) AS unknown_cost_count
                FROM llm_call_usage
                WHERE {where_sql}
                GROUP BY provider_key, configured_model
                ORDER BY {sort_col} {sort_dir_sql}
                LIMIT ? OFFSET ?""",  # noqa: S608
            filter_params + [limit, offset]
        ).fetchall()

        items = [{
            'provider': row['provider_key'],
            'model': row['configured_model'],
            'calls': row['calls'],
            'distinctEpisodes': row['distinct_episodes'],
            'inputTokens': row['input_tokens'],
            'outputTokens': row['output_tokens'],
            'cacheReadTokens': row['cache_read_tokens'],
            'cacheWriteTokens': row['cache_write_tokens'],
            'knownCostUsd': str(Decimal(str(round(row['known_cost_usd'], 6)))),
            'unknownCostCount': row['unknown_cost_count'],
        } for row in rows]
        return items, total

    @staticmethod
    def _ledger_scope_clauses(alias, from_date, to_date, podcast_slug, provider, model,
                              tz_name=None):
        """WHERE clauses and params shared by the ledger stats queries."""
        clauses, params = _date_range_clauses(
            f'{alias}.created_at', from_date, to_date, resolve_display_timezone(tz_name))
        if podcast_slug:
            clauses.append('p.slug = ?')
            params.append(podcast_slug)
        if provider:
            clauses.append(f'{alias}.provider_key = ?')
            params.append(provider)
        if model:
            clauses.append(f'{alias}.configured_model = ?')
            params.append(model)
        return clauses, params

    def get_llm_stats(self, *, from_date=None, to_date=None,
                      podcast_slug=None, provider=None, model=None, tz_name=None) -> dict:
        """Aggregate non-System One ledger rows as LLM calls."""
        clauses, params = self._ledger_scope_clauses(
            'u', from_date, to_date, podcast_slug, provider, model, tz_name)
        clauses.append(f"u.provider_key NOT IN ({','.join('?' * len(SYSTEMONE_PROVIDERS))})")
        params += list(SYSTEMONE_PROVIDERS)
        where_sql = ' AND '.join(clauses)
        conn = self.get_connection()
        row = conn.execute(
            f"""SELECT COUNT(*) AS calls,
                       COALESCE(SUM(u.dispatch_count), 0) AS requests,
                       COALESCE(SUM(u.dispatch_latency_ms), 0) AS dispatch_latency_ms,
                       COALESCE(SUM(u.state = 'success'), 0) AS success,
                       COALESCE(SUM(u.state = 'failure'), 0) AS failure,
                       COALESCE(SUM(u.state = 'inconclusive'), 0) AS inconclusive,
                       COALESCE(SUM(u.state = 'in_flight'), 0) AS in_flight,
                       AVG(u.call_latency_ms) AS call_latency_ms,
                       COALESCE(SUM(u.input_tokens), 0) AS input_tokens,
                       COALESCE(SUM(u.output_tokens), 0) AS output_tokens,
                       COALESCE(SUM(u.cache_read_tokens), 0) AS cache_read_tokens,
                       COALESCE(SUM(u.cache_write_tokens), 0) AS cache_write_tokens,
                       COALESCE(SUM(u.reasoning_tokens), 0) AS reasoning_tokens,
                       COALESCE(SUM(CASE WHEN u.dispatch_count > 0 AND
                                    (u.input_tokens IS NULL OR u.output_tokens IS NULL)
                                THEN 1 ELSE 0 END), 0) AS unknown_usage_count,
                       COALESCE(SUM(CASE WHEN u.dispatch_count > 0 AND u.cost_usd IS NULL
                                THEN 1 ELSE 0 END), 0) AS unknown_cost_count
                FROM llm_call_usage u
                LEFT JOIN podcasts p ON p.id = u.podcast_id
                WHERE {where_sql}""",  # noqa: S608
            params,
        ).fetchone()
        phase_rows = conn.execute(
            f"""SELECT u.phase_key, COUNT(*) AS calls
                FROM llm_call_usage u
                LEFT JOIN podcasts p ON p.id = u.podcast_id
                WHERE {where_sql}
                GROUP BY u.phase_key
                ORDER BY calls DESC, MIN(u.rowid)""",  # noqa: S608
            params).fetchall()
        phases = {item['phase_key']: {'calls': item['calls'], 'cost': Decimal('0')}
                  for item in phase_rows}
        cost_rows = conn.execute(
            f"""SELECT u.phase_key, u.cost_usd FROM llm_call_usage u
                LEFT JOIN podcasts p ON p.id = u.podcast_id
                WHERE {where_sql} AND u.cost_usd IS NOT NULL""",  # noqa: S608
            params).fetchall()
        total_cost = Decimal('0')
        for item in cost_rows:
            amount = Decimal(item['cost_usd'])
            phases[item['phase_key']]['cost'] += amount
            total_cost += amount
        requests = row['requests']
        return {
            'calls': row['calls'],
            'requests': requests,
            'outcomes': {
                'success': row['success'], 'failure': row['failure'],
                'inconclusive': row['inconclusive'], 'inFlight': row['in_flight'],
            },
            'callLatencyMsAverage': (
                round(row['call_latency_ms']) if row['call_latency_ms'] is not None else None),
            'dispatchLatencyMsAverage': (
                round(row['dispatch_latency_ms'] / requests) if requests else None),
            'tokens': {
                'input': row['input_tokens'], 'output': row['output_tokens'],
                'cacheRead': row['cache_read_tokens'],
                'cacheWrite': row['cache_write_tokens'],
                'reasoning': row['reasoning_tokens'],
                'unknownRequestCount': row['unknown_usage_count'],
            },
            'costUsd': str(total_cost),
            'unknownCostRequestCount': row['unknown_cost_count'],
            'byPhase': {
                key: {'calls': value['calls'], 'costUsd': str(value['cost'])}
                for key, value in phases.items()
            },
        }

    def get_systemone_stats(self, *, from_date=None, to_date=None,
                            podcast_slug=None, provider=None, model=None, tz_name=None) -> dict:
        """Aggregate logical adapter calls separately from their HTTP rows."""
        clauses, params = self._ledger_scope_clauses(
            'd', from_date, to_date, podcast_slug, provider, model, tz_name)
        where_sql = ' AND '.join(clauses) if clauses else '1 = 1'
        conn = self.get_connection()
        row = conn.execute(
            f"""SELECT COUNT(DISTINCT d.logical_call_id) AS calls,
                       COALESCE(SUM(u.dispatch_count), 0) AS requests,
                       COALESCE(SUM(u.dispatch_latency_ms), 0) AS dispatch_latency_ms,
                       COALESCE(SUM(u.input_tokens), 0) AS input_tokens,
                       COALESCE(SUM(u.output_tokens), 0) AS output_tokens,
                       SUM(CASE WHEN u.attempt_id IS NOT NULL AND u.dispatch_count > 0 AND
                                    (u.input_tokens IS NULL OR u.output_tokens IS NULL)
                                THEN 1 ELSE 0 END) AS unknown_usage_count,
                       SUM(CASE WHEN u.attempt_id IS NOT NULL AND u.dispatch_count > 0 AND u.cost_usd IS NULL
                                THEN 1 ELSE 0 END) AS unknown_cost_count,
                       COUNT(DISTINCT d.logical_call_id) AS logical_calls
                FROM systemone_call_diagnostics d
                LEFT JOIN llm_call_usage u ON u.logical_call_id = d.logical_call_id
                LEFT JOIN podcasts p ON p.id = d.podcast_id
                WHERE {where_sql}""",  # noqa: S608
            params,
        ).fetchone()
        cost_rows = conn.execute(
            f"""SELECT u.cost_usd FROM llm_call_usage u
                JOIN systemone_call_diagnostics d ON d.logical_call_id = u.logical_call_id
                LEFT JOIN podcasts p ON p.id = d.podcast_id
                WHERE {where_sql} AND u.cost_usd IS NOT NULL""",  # noqa: S608
            params).fetchall()
        calls = conn.execute(
            f"""SELECT d.outcome, d.reason, d.logical_latency_ms
                FROM systemone_call_diagnostics d
                LEFT JOIN podcasts p ON p.id = d.podcast_id
                WHERE {where_sql}""",  # noqa: S608
            params,
        ).fetchall()
        outcomes = {'completed': 0, 'failed': 0, 'inconclusive': 0}
        reasons = {}
        logical_latencies = [item['logical_latency_ms'] for item in calls
                             if item['logical_latency_ms'] is not None]
        for item in calls:
            outcomes[item['outcome']] = outcomes.get(item['outcome'], 0) + 1
            if item['reason']:
                reason = redact_error(item['reason'])
                reasons[reason] = reasons.get(reason, 0) + 1
        return {
            'calls': row['calls'],
            'requests': row['requests'],
            'dispatchLatencyMsTotal': row['dispatch_latency_ms'],
            'dispatchLatencyMsAverage': (
                round(row['dispatch_latency_ms'] / row['requests']) if row['requests'] else None),
            'logicalLatencyMsTotal': sum(logical_latencies),
            'logicalLatencyMsAverage': (
                sum(logical_latencies) / len(logical_latencies)
                if logical_latencies else None),
            'tokens': {
                'input': row['input_tokens'], 'output': row['output_tokens'],
                'unknownRequestCount': row['unknown_usage_count'] or 0,
            },
            'costUsd': str(sum((Decimal(item['cost_usd']) for item in cost_rows), Decimal('0'))),
            'unknownCostRequestCount': row['unknown_cost_count'] or 0,
            'outcomes': outcomes,
            'reviewReasons': reasons,
        }

    def get_cleanup_stats(self, *, from_date=None, to_date=None,
                          podcast_slug=None, provider=None, model=None, tz_name=None) -> dict:
        """Cleanup cohorts use run start; unattributed usage uses request time."""
        conn = self.get_connection()
        dates, date_params = _date_range_clauses(
            'r.started_at', from_date, to_date, resolve_display_timezone(tz_name))
        request_filters, request_params = [], []
        if provider:
            request_filters.append('u.provider_key = ?')
            request_params.append(provider)
        if model:
            request_filters.append('u.configured_model = ?')
            request_params.append(model)
        request_where = ' AND '.join(request_filters) or '1 = 1'
        pattern_filters, pattern_params = [], []
        if podcast_slug:
            pattern_filters.append('c.podcast_slug = ?')
            pattern_params.append(podcast_slug)
        if request_filters:
            pattern_filters.append(f"""EXISTS (SELECT 1 FROM llm_call_usage u
                WHERE u.cleanup_run_id = c.run_id AND u.cleanup_pattern_id = c.pattern_id
                  AND {request_where})""")  # noqa: S608
            pattern_params.extend(request_params)
        pattern_where = ' AND '.join(pattern_filters) or '1 = 1'
        proposal_source = """(SELECT run_id, pattern_id, pattern_scope, podcast_slug, kind, status
            FROM pattern_cleanup_suggestions UNION ALL
            SELECT run_id, pattern_id, pattern_scope, podcast_slug, kind, status
            FROM pattern_cleanup_deleted_actions)"""
        run_filters = list(dates)
        run_params = list(date_params)
        if pattern_filters:
            run_filters.append(f"""(EXISTS (SELECT 1 FROM pattern_cleanup_checks c
                WHERE c.run_id = r.id AND {pattern_where}) OR
                EXISTS (SELECT 1 FROM {proposal_source} c
                WHERE c.run_id = r.id AND {pattern_where}))""")  # noqa: S608
            run_params.extend(pattern_params * 2)
        run_where = ' AND '.join(run_filters) or '1 = 1'
        runs = conn.execute(f'SELECT r.* FROM pattern_cleanup_runs r WHERE {run_where}',  # noqa: S608
                            run_params).fetchall()
        date_where = ' AND '.join(dates) or '1 = 1'
        checks = conn.execute(f"""SELECT c.* FROM pattern_cleanup_checks c
            JOIN pattern_cleanup_runs r ON r.id = c.run_id
            WHERE {date_where} AND {pattern_where}""",  # noqa: S608
            date_params + pattern_params).fetchall()
        suggestions = conn.execute(f"""SELECT c.run_id, c.pattern_id, c.kind, c.status, c.pattern_scope
            FROM {proposal_source} c
            JOIN pattern_cleanup_runs r ON r.id = c.run_id
            WHERE {date_where} AND {pattern_where}""",  # noqa: S608
            date_params + pattern_params).fetchall()
        usage_filters = list(dates) + request_filters
        usage_params = date_params + request_params
        if podcast_slug:
            usage_filters.append('c.podcast_slug = ?')
            usage_params.append(podcast_slug)
        usage_where = ' AND '.join(usage_filters) or '1 = 1'
        usage = conn.execute(f"""SELECT u.* FROM llm_call_usage u
            JOIN pattern_cleanup_runs r ON r.id = u.cleanup_run_id
            LEFT JOIN pattern_cleanup_checks c ON c.run_id = u.cleanup_run_id
                AND c.pattern_id = u.cleanup_pattern_id
            WHERE u.phase_key = 'pattern_cleanup' AND {usage_where}""",  # noqa: S608
            usage_params).fetchall()
        unattributed = None
        if not podcast_slug:
            legacy_where = date_where.replace('r.started_at', 'u.created_at')
            legacy_rows = conn.execute(f"""SELECT u.* FROM llm_call_usage u
                WHERE u.phase_key = 'pattern_cleanup' AND u.cleanup_run_id IS NULL
                  AND {legacy_where} AND {request_where}""",  # noqa: S608
                date_params + request_params).fetchall()
            unattributed = _cleanup_usage_summary(legacy_rows)
        actions = {}
        changed_patterns = set()
        for kind in ('trim', 'split', 'rename', 'retire', 'flag', 'category', 'unnamed_sponsor'):
            items = [row for row in suggestions if row['kind'] == kind]
            accepted = [row for row in items if row['status'] in ('approved', 'undone')]
            changed_patterns.update(row['pattern_id'] for row in accepted)
            actions[kind] = {
                'proposed': len({(row['run_id'], row['pattern_id']) for row in items}),
                'accepted': len(accepted),
                'applied': sum(row['status'] == 'approved' for row in items),
                'reverted': sum(row['status'] == 'undone' for row in items),
            }
        legacy_runs = [row for row in runs if row['accounting_version'] is None]
        coverage = conn.execute("SELECT applied_at FROM schema_migrations WHERE name = ?",
                                ('pattern_cleanup_accounting_v1',)).fetchone()
        return {
            'runs': {
                'total': len(runs),
                **{status: sum(row['status'] == status for row in runs)
                   for status in ('running', 'completed', 'failed')},
                'exactAccounting': len(runs) - len(legacy_runs), 'legacy': len(legacy_runs),
            },
            'patterns': {
                'checked': len(checks),
                'distinctChecked': len({row['pattern_id'] for row in checks}),
                'modelReviewed': sum(row['model_status'] in ('completed', 'stale') for row in checks),
                'proposed': len({row['pattern_id'] for row in suggestions}),
                'changed': len(changed_patterns),
                'legacyReportedReviews': (sum(row['reviewed_count'] for row in legacy_runs)
                                          if not (podcast_slug or provider or model) else 0),
            },
            'actions': actions, 'usage': _cleanup_usage_summary(usage),
            'unattributedUsage': unattributed,
            'coverage': {
                'historicalRunCountWithUnknownSpend': len(legacy_runs),
                'unattributedProposalCount': sum(row['pattern_scope'] is None for row in suggestions),
                'proposalHistoryCompleteSince': coverage['applied_at'] if coverage else None,
            },
        }

    _EPISODE_COST_SORT_COLUMNS = {
        'podcastSlug': 'podcast_slug',
        'podcastTitle': 'podcast_title',
        'episodeTitle': 'episode_title',
        'runCount': 'run_count',
        'latestRunCostUsd': 'latest_run_cost_usd',
        'cumulativeCostUsd': 'cumulative_cost_usd',
        'lastActivityAt': 'last_activity_at',
    }

    def get_episode_cost_stats(self, *, page: int = 1, limit: int = 50,
                               sort_by: str = 'lastActivityAt', sort_dir: str = 'desc',
                               from_date: str = None, to_date: str = None,
                               podcast_slug: str = None, provider: str = None,
                               model: str = None, tz_name: str = None) -> tuple[list[dict], int]:
        """Paginated per-episode cost breakdown over the ledger.

        The provider/model filter never changes which run is latest:
        latestRunCostUsd and lastActivityAt describe the actual latest run within
        the from/to window. cumulativeCostUsd, runCount, modelsUsed and which
        episodes are listed do respect provider/model.

        One page reads the ledger once: the filter is a per-row flag on a single
        base pass and the per-episode model aggregates join the paginated key set.
        """
        conn = self.get_connection()
        offset = max(0, (max(1, page) - 1) * limit)
        # Latest-run determination drops provider/model so it can't reorder
        # runs by content; it still respects the date window and podcast scope.
        latest_filter_sql, latest_filter_params = _build_ledger_filters(
            from_date, to_date, podcast_slug, None, None,
            zone=resolve_display_timezone(tz_name))
        match_sql, match_params = _build_ledger_filters(
            None, None, None, provider, model)
        base_sql = (
            f"finalized_at IS NOT NULL AND {_LEDGER_BILLABLE_SQL} "  # noqa: S608
            f"AND podcast_id IS NOT NULL AND episode_id IS NOT NULL "
            f"AND podcast_id IN (SELECT id FROM podcasts)"
        )
        latest_where_sql = base_sql + latest_filter_sql
        sort_col = self._EPISODE_COST_SORT_COLUMNS.get(sort_by, 'last_activity_at')
        sort_dir_sql = 'ASC' if sort_dir.lower() == 'asc' else 'DESC'

        # base is the only read of llm_call_usage; in_filter marks the rows
        # the provider/model filter keeps, so filtered and unfiltered
        # aggregates come off the same pass.
        episodes_cte = f"""
            WITH base AS (
                SELECT podcast_id, episode_id, run_id, configured_model, cost_usd,
                       COALESCE(finalized_at, created_at) AS activity_at,
                       CASE WHEN 1 = 1{match_sql} THEN 1 ELSE 0 END AS in_filter
                FROM llm_call_usage
                WHERE {latest_where_sql}
            ),
            run_agg AS (
                SELECT podcast_id, episode_id, run_id,
                       MAX(in_filter) AS run_in_filter,
                       SUM(CASE WHEN in_filter = 1 AND cost_usd IS NOT NULL
                                THEN CAST(cost_usd AS REAL) ELSE 0 END) AS filtered_cost_usd,
                       SUM(CASE WHEN cost_usd IS NOT NULL
                                THEN CAST(cost_usd AS REAL) ELSE 0 END) AS run_cost_usd,
                       SUM(CASE WHEN cost_usd IS NULL THEN 1 ELSE 0 END) AS run_unknown_count,
                       MAX(activity_at) AS run_activity_at
                FROM base
                GROUP BY podcast_id, episode_id, run_id
            ),
            episode_agg AS (
                SELECT podcast_id, episode_id,
                       COUNT(run_id) AS run_count,
                       SUM(filtered_cost_usd) AS cumulative_cost_usd
                FROM run_agg
                WHERE run_in_filter = 1
                GROUP BY podcast_id, episode_id
            ),
            latest_run AS (
                SELECT podcast_id, episode_id, run_cost_usd AS latest_run_cost_usd,
                       run_unknown_count AS latest_run_unknown_count,
                       run_activity_at AS last_activity_at
                FROM (
                    SELECT podcast_id, episode_id, run_cost_usd, run_unknown_count,
                           run_activity_at,
                           ROW_NUMBER() OVER (
                               PARTITION BY podcast_id, episode_id
                               ORDER BY run_activity_at DESC, run_id DESC
                           ) AS rn
                    FROM run_agg
                )
                WHERE rn = 1
            )
        """  # noqa: S608
        base_params = match_params + latest_filter_params

        items_sql = f"""{episodes_cte},
            page AS (
                SELECT
                    p.slug AS podcast_slug,
                    p.title AS podcast_title,
                    ea.podcast_id AS podcast_id,
                    ea.episode_id AS episode_id,
                    e.title AS episode_title,
                    ea.run_count AS run_count,
                    lr.latest_run_cost_usd AS latest_run_cost_usd,
                    lr.latest_run_unknown_count AS latest_run_unknown_count,
                    ea.cumulative_cost_usd AS cumulative_cost_usd,
                    lr.last_activity_at AS last_activity_at,
                    COUNT(*) OVER () AS total_count
                FROM episode_agg ea
                JOIN podcasts p ON p.id = ea.podcast_id
                LEFT JOIN episodes e ON e.podcast_id = ea.podcast_id
                                    AND e.episode_id = ea.episode_id
                JOIN latest_run lr ON lr.podcast_id = ea.podcast_id
                                  AND lr.episode_id = ea.episode_id
                ORDER BY {sort_col} {sort_dir_sql}
                LIMIT ? OFFSET ?
            ),
            episode_models AS (
                SELECT b.podcast_id, b.episode_id,
                       GROUP_CONCAT(DISTINCT b.configured_model) AS models_used,
                       SUM(CASE WHEN b.cost_usd IS NULL THEN 1 ELSE 0 END) AS unknown_cost_count
                FROM base b
                JOIN page pg ON pg.podcast_id = b.podcast_id
                            AND pg.episode_id = b.episode_id
                WHERE b.in_filter = 1
                GROUP BY b.podcast_id, b.episode_id
            ),
            episode_top_model AS (
                SELECT podcast_id, episode_id, configured_model AS top_model FROM (
                    SELECT podcast_id, episode_id, configured_model,
                           ROW_NUMBER() OVER (
                               PARTITION BY podcast_id, episode_id
                               ORDER BY model_cost DESC, configured_model ASC
                           ) AS rn
                    FROM (
                        SELECT b.podcast_id, b.episode_id, b.configured_model,
                               SUM(CASE WHEN b.cost_usd IS NOT NULL
                                        THEN CAST(b.cost_usd AS REAL) ELSE 0 END) AS model_cost
                        FROM base b
                        JOIN page pg ON pg.podcast_id = b.podcast_id
                                    AND pg.episode_id = b.episode_id
                        WHERE b.in_filter = 1
                        GROUP BY b.podcast_id, b.episode_id, b.configured_model
                    )
                ) WHERE rn = 1
            )
            SELECT pg.*, em.models_used AS models_used,
                   em.unknown_cost_count AS unknown_cost_count,
                   etm.top_model AS top_model
            FROM page pg
            JOIN episode_models em ON em.podcast_id = pg.podcast_id
                                  AND em.episode_id = pg.episode_id
            JOIN episode_top_model etm ON etm.podcast_id = pg.podcast_id
                                      AND etm.episode_id = pg.episode_id
            ORDER BY {sort_col} {sort_dir_sql}
        """  # noqa: S608
        rows = conn.execute(items_sql, base_params + [limit, offset]).fetchall()

        if rows:
            total = rows[0]['total_count']
        else:
            # Past the last page: the window count has no row to ride on.
            total = conn.execute(
                f"{episodes_cte} SELECT COUNT(*) FROM episode_agg",  # noqa: S608
                base_params
            ).fetchone()[0]

        items = [{
            'podcastSlug': row['podcast_slug'],
            'podcastTitle': row['podcast_title'],
            'episodeId': row['episode_id'],
            'episodeTitle': row['episode_title'],
            'modelsUsed': row['models_used'].split(',') if row['models_used'] else [],
            'topModel': row['top_model'] or '',
            'runCount': row['run_count'],
            'latestRunCostUsd': str(Decimal(str(round(row['latest_run_cost_usd'] or 0, 6)))),
            'latestRunUnknownCount': row['latest_run_unknown_count'] or 0,
            'cumulativeCostUsd': str(Decimal(str(round(row['cumulative_cost_usd'] or 0, 6)))),
            'unknownCostCount': row['unknown_cost_count'] or 0,
            'hasUnknownCost': (row['unknown_cost_count'] or 0) > 0,
            'lastActivityAt': row['last_activity_at'],
        } for row in rows]
        return items, total

    def get_token_usage_summary(self) -> dict:
        """Get global totals and per-model breakdown of token usage."""
        conn = self.get_connection()

        # Global totals from stats table
        total_input = self.get_stat('total_input_tokens')
        total_output = self.get_stat('total_output_tokens')
        total_cost = self.get_stat('total_llm_cost')

        # Per-model breakdown with pricing info
        cursor = conn.execute(
            """SELECT tu.model_id, tu.total_input_tokens, tu.total_output_tokens,
                      tu.total_cost, tu.call_count,
                      mp.display_name, mp.input_cost_per_mtok, mp.output_cost_per_mtok
               FROM token_usage tu
               LEFT JOIN model_pricing mp ON tu.match_key = mp.match_key
               ORDER BY tu.total_cost DESC"""
        )

        models = []
        overrides = self.get_model_pricing_overrides()
        for row in cursor:
            override = self.get_model_pricing_override(
                row['model_id'], overrides=overrides)
            models.append({
                'modelId': row['model_id'],
                'displayName': row['display_name'] or row['model_id'],
                'totalInputTokens': row['total_input_tokens'],
                'totalOutputTokens': row['total_output_tokens'],
                'totalCost': round(row['total_cost'], 6),
                'callCount': row['call_count'],
                'inputCostPerMtok': (
                    override['inputCostPerMtok'] if override is not None
                    else row['input_cost_per_mtok']),
                'outputCostPerMtok': (
                    override['outputCostPerMtok'] if override is not None
                    else row['output_cost_per_mtok']),
            })

        return {
            'totalInputTokens': int(total_input),
            'totalOutputTokens': int(total_output),
            'totalCost': round(total_cost, 6),
            'models': models,
        }

    def record_processing_history(self, podcast_id: int, podcast_slug: str,
                                   podcast_title: str, episode_id: str,
                                   episode_title: str, status: str,
                                   processing_duration_seconds: float = None,
                                   ads_detected: int = 0,
                                   error_message: str = None,
                                   input_tokens: int = 0,
                                   output_tokens: int = 0,
                                   llm_cost: float = 0.0,
                                   audio_cues_detected: int = 0,
                                   processing_stats: dict = None,
                                   run_id: str = None) -> int:
        """Record a processing attempt in history. Returns history entry ID.

        ``processing_stats`` is the per-run stats dict (#519), JSON-encoded here.
        ``run_id`` links the row to its llm_call_usage attempts for the phase-cost
        breakdown; None outside a bound run (recuts, offline-queue expiry)."""
        conn = self.get_connection()

        # Calculate reprocess number (count existing real runs + 1; stream previews do not count)
        cursor = conn.execute(
            f"""SELECT COUNT(*) FROM processing_history
               WHERE podcast_id = ? AND episode_id = ? AND {_NOT_STREAM_SQL}""",  # noqa: S608
            (podcast_id, episode_id)
        )
        existing_count = cursor.fetchone()[0]
        reprocess_number = existing_count + 1

        cursor = conn.execute(
            """INSERT INTO processing_history
               (podcast_id, podcast_slug, podcast_title, episode_id, episode_title,
                processed_at, processing_duration_seconds, status, ads_detected,
                error_message, reprocess_number, input_tokens, output_tokens, llm_cost,
                audio_cues_detected, processing_stats_json, app_version, run_id)
               VALUES (?, ?, ?, ?, ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (podcast_id, podcast_slug, podcast_title, episode_id, episode_title,
             processing_duration_seconds, status, ads_detected, redact_error(error_message),
             reprocess_number, input_tokens, output_tokens, llm_cost,
             audio_cues_detected,
             redact_json_fields(json.dumps(processing_stats), _STATS_ERROR_FIELDS) if processing_stats else None,
             __version__, run_id)
        )
        conn.commit()
        # Logger errors must not propagate: callers (e.g. _record_history_and_event)
        # treat any exception from this function as "row not written" and skip
        # downstream webhooks. The row is committed at this point.
        try:
            logger.info(f"Recorded processing history: {podcast_slug}/{episode_id} - {status} (run #{reprocess_number})")
        except Exception:
            pass
        return cursor.lastrowid

    def get_processing_runs(self, start_iso: str, end_iso: str, limit: int) -> list[dict]:
        """Runs recorded inside [start_iso, end_iso], newest first, with no feed or episode identity."""
        rows = self.get_connection().execute(
            f"""SELECT h.processed_at, h.status, h.processing_duration_seconds, e.original_duration,
                      h.ads_detected, h.reprocess_number,
                      CASE WHEN p.feed_type = 'youtube' AND p.youtube_source_kind = ? THEN 'one-off'
                           WHEN p.feed_type = 'youtube' THEN 'youtube'
                           WHEN p.feed_type = 'local' THEN 'local'
                           WHEN p.feed_type = 'subscribed' THEN 'rss' END AS feed_kind
               FROM processing_history h
               LEFT JOIN podcasts p ON p.id = h.podcast_id
               LEFT JOIN episodes e ON e.podcast_id = h.podcast_id AND e.episode_id = h.episode_id
               WHERE h.processed_at >= ? AND h.processed_at <= ?
                 AND {_NOT_STREAM_H_SQL}
               ORDER BY h.processed_at DESC LIMIT ?""",  # noqa: S608
            (ONEOFF_KIND, start_iso, end_iso, limit)).fetchall()
        return [dict(r) for r in rows]

    def get_history_log_pointers(self) -> dict:
        """Map of stored run log path to history row id, for the retention sweep."""
        conn = self.get_connection()
        rows = conn.execute(
            "SELECT id, log_file FROM processing_history WHERE log_file IS NOT NULL"
        ).fetchall()
        return {row['log_file']: row['id'] for row in rows}

    def set_history_log_pointer(self, history_id: int, log_file: str | None) -> bool:
        """Point a history row at its run log file (#660), or clear it with
        None when the retention sweep deletes the file."""
        conn = self.get_connection()
        cursor = conn.execute(
            "UPDATE processing_history SET log_file = ? WHERE id = ?",
            (log_file, history_id)
        )
        conn.commit()
        return cursor.rowcount > 0

    def get_episode_processing_runs(self, podcast_id: int, episode_id: str) -> list:
        """All processing-history rows for one episode, oldest first.

        Feeds the per-run Processing stats section (#519).
        """
        conn = self.get_connection()
        rows = conn.execute(
            """SELECT * FROM processing_history
               WHERE podcast_id = ? AND episode_id = ?
               ORDER BY processed_at ASC, id ASC""",
            (podcast_id, episode_id)
        ).fetchall()
        return [dict(r) for r in rows]

    def increment_episode_token_usage(self, podcast_id: int, episode_id: str,
                                       input_tokens: int,
                                       output_tokens: int,
                                       llm_cost: float) -> bool:
        """Add token usage to the latest completed audio run; return whether it was updated."""
        conn = self.get_connection()
        cursor = conn.execute(
            f"""UPDATE processing_history
               SET input_tokens = input_tokens + ?,
                   output_tokens = output_tokens + ?,
                   llm_cost = llm_cost + ?
               WHERE id = (
                   SELECT id FROM processing_history
                   WHERE podcast_id = ? AND episode_id = ? AND status = 'completed'
                     AND {_NOT_CHAPTERS_OR_STREAM_SQL}
                   ORDER BY processed_at DESC LIMIT 1
               )""",  # noqa: S608
            (input_tokens, output_tokens, llm_cost, podcast_id, episode_id)
        )
        conn.commit()
        updated = cursor.rowcount > 0
        if updated:
            logger.info(f"Incremented token usage for episode {episode_id}: +{input_tokens} in, +{output_tokens} out, +${llm_cost:.6f}")
        else:
            logger.warning(f"No completed processing_history entry found for episode {episode_id} to increment tokens")
        return updated

    def backfill_processing_history(self) -> int:
        """Migrate existing processed episodes to processing_history table.
        Only backfills episodes that don't already have history entries.
        Returns count of records created."""
        conn = self.get_connection()

        # Only backfill episodes not already in history
        # Note: processed_at is often NULL in older records, so use updated_at as fallback
        rows = conn.execute('''
            SELECT
                e.podcast_id,
                p.slug,
                p.title,
                e.episode_id,
                e.title,
                COALESCE(e.processed_at, e.updated_at),
                NULL,
                CASE
                    WHEN e.status = 'failed' THEN 'failed'
                    ELSE 'completed'
                END,
                COALESCE(e.ads_removed, 0),
                e.error_message,
                1
            FROM episodes e
            JOIN podcasts p ON e.podcast_id = p.id
            WHERE e.status IN ('processed', 'failed')
              AND NOT EXISTS (
                  SELECT 1 FROM processing_history h
                  WHERE h.podcast_id = e.podcast_id
                    AND h.episode_id = e.episode_id
              )
        ''').fetchall()
        # Rows copied in Python so the legacy error text is redacted before it lands in history.
        conn.executemany('''
            INSERT INTO processing_history
                (podcast_id, podcast_slug, podcast_title, episode_id, episode_title,
                 processed_at, processing_duration_seconds, status, ads_detected,
                 error_message, reprocess_number)
            VALUES (?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, 1)
        ''', [(*tuple(r)[:6], tuple(r)[7], tuple(r)[8], redact_error(tuple(r)[9])) for r in rows])
        count = len(rows)
        conn.commit()
        if count > 0:
            logger.info(f"Backfilled {count} records to processing_history")
        return count

    def get_processing_history(self, limit: int = 50, offset: int = 0,
                                status_filter: str = None,
                                podcast_slug: str = None,
                                sort_by: str = 'processed_at',
                                sort_dir: str = 'desc') -> tuple[list[dict], int]:
        """Get processing history with pagination. Returns (entries, total_count)."""
        conn = self.get_connection()

        where_sql, params = _history_where(status_filter, podcast_slug)

        # Validate sort column
        valid_sort_cols = ['processed_at', 'podcast_title', 'episode_title',
                          'processing_duration_seconds', 'ads_detected',
                          'reprocess_number', 'status', 'llm_cost',
                          'app_version']
        if sort_by not in valid_sort_cols:
            sort_by = 'processed_at'
        sort_dir = 'DESC' if sort_dir.lower() == 'desc' else 'ASC'

        # Get total count
        cursor = conn.execute(
            f"SELECT COUNT(*) FROM processing_history WHERE {where_sql}",  # noqa: S608
            params
        )
        total_count = cursor.fetchone()[0]

        # Get paginated results
        query_params = params + [limit, offset]
        # downloaded_duration is extracted from the per-run stats blob in
        # SQL so the API layer stays a flat column map (#519).
        cursor = conn.execute(
            f"""SELECT *, CASE WHEN json_valid(processing_stats_json)
                            THEN json_extract(processing_stats_json, '$.downloaded_duration')
                       END AS downloaded_duration,
                       CASE WHEN json_valid(processing_stats_json)
                            THEN json_extract(processing_stats_json, '$.mode')
                       END AS mode,
                       CASE WHEN json_valid(processing_stats_json)
                            THEN json_extract(processing_stats_json, '$.stream_speed')
                       END AS stream_speed,
                       CASE WHEN json_valid(processing_stats_json)
                            THEN json_extract(processing_stats_json, '$.stream_outcome')
                       END AS stream_outcome
                FROM processing_history
                WHERE {where_sql}
                ORDER BY {sort_by} {sort_dir}
                LIMIT ? OFFSET ?""",  # noqa: S608
            query_params
        )

        entries = [dict(row) for row in cursor.fetchall()]
        return entries, total_count

    def get_processing_history_stats(self) -> dict:
        """Get aggregate statistics from processing history in a single query."""
        conn = self.get_connection()

        cursor = conn.execute(
            f"""SELECT
                COUNT(*) AS total_processed,
                COUNT(CASE WHEN status = 'completed' THEN 1 END) AS completed_count,
                COUNT(CASE WHEN status = 'failed' THEN 1 END) AS failed_count,
                AVG(CASE WHEN status = 'completed' AND processing_duration_seconds IS NOT NULL
                         THEN processing_duration_seconds END) AS avg_time,
                COALESCE(SUM(CASE WHEN status = 'completed' THEN ads_detected END), 0) AS total_ads,
                COUNT(CASE WHEN reprocess_number > 1 THEN 1 END) AS reprocess_count,
                COUNT(DISTINCT podcast_slug || '/' || episode_id) AS unique_episodes,
                COALESCE(SUM(CASE WHEN status = 'completed' THEN input_tokens END), 0) AS total_input_tokens,
                COALESCE(SUM(CASE WHEN status = 'completed' THEN output_tokens END), 0) AS total_output_tokens,
                COALESCE(SUM(CASE WHEN status = 'completed' THEN llm_cost END), 0.0) AS total_llm_cost
            FROM processing_history
            WHERE {_NOT_STREAM_SQL}"""  # noqa: S608
        )
        row = cursor.fetchone()

        return {
            'total_processed': row['total_processed'],
            'completed_count': row['completed_count'],
            'failed_count': row['failed_count'],
            'avg_processing_time_seconds': round(row['avg_time'] or 0, 2),
            'total_ads_detected': row['total_ads'],
            'reprocess_count': row['reprocess_count'],
            'unique_episodes': row['unique_episodes'],
            'total_input_tokens': row['total_input_tokens'],
            'total_output_tokens': row['total_output_tokens'],
            'total_llm_cost': round(row['total_llm_cost'], 6),
        }

    def iter_processing_history_rows(self, status_filter: str = None,
                                     podcast_slug: str = None):
        """Yield per-row dicts lazily for streaming exports, keeping memory near one row.
        """
        conn = self.get_connection()
        where_sql, params = _history_where(status_filter, podcast_slug)
        cursor = conn.execute(
            f"""SELECT *, CASE WHEN json_valid(processing_stats_json)
                            THEN json_extract(processing_stats_json, '$.downloaded_duration')
                       END AS downloaded_duration,
                       CASE WHEN json_valid(processing_stats_json)
                            THEN json_extract(processing_stats_json, '$.mode')
                       END AS mode,
                       CASE WHEN json_valid(processing_stats_json)
                            THEN json_extract(processing_stats_json, '$.stream_speed')
                       END AS stream_speed,
                       CASE WHEN json_valid(processing_stats_json)
                            THEN json_extract(processing_stats_json, '$.stream_outcome')
                       END AS stream_outcome
                FROM processing_history
                WHERE {where_sql}
                ORDER BY processed_at DESC""",  # noqa: S608
            params
        )
        try:
            for row in cursor:
                yield dict(row)
        finally:
            cursor.close()

    def get_latest_completed_processing(self) -> dict | None:
        """Get the most recent completed processing history entry with episode durations.

        Keys: episode_id, podcast_slug, episode_title, processing_duration_seconds,
        llm_cost, ads_detected, original_duration, new_duration, podcast_title.
        None if there are no completed entries.
        """
        conn = self.get_connection()
        row = conn.execute(
            f"""SELECT h.episode_id, h.podcast_slug, h.episode_title,
                      h.processing_duration_seconds, h.llm_cost, h.ads_detected,
                      e.original_duration, e.new_duration, h.podcast_title
               FROM processing_history h
               LEFT JOIN episodes e ON e.episode_id = h.episode_id
                   AND e.podcast_id = h.podcast_id
               WHERE h.status = 'completed'
                 AND {_NOT_CHAPTERS_OR_STREAM_H_SQL}
               ORDER BY h.processed_at DESC
               LIMIT 1"""  # noqa: S608
        ).fetchone()
        if row is None:
            return None
        return {
            'episode_id': row['episode_id'],
            'podcast_slug': row['podcast_slug'],
            'episode_title': row['episode_title'],
            'processing_duration_seconds': row['processing_duration_seconds'],
            'llm_cost': row['llm_cost'],
            'ads_detected': row['ads_detected'],
            'original_duration': row['original_duration'],
            'new_duration': row['new_duration'],
            'podcast_title': row['podcast_title'],
        }

    def get_dashboard_stats(self, podcast_slug: str = None) -> dict:
        """Get aggregate dashboard stats with avg/min/max, optionally filtered by podcast."""
        conn = self.get_connection()
        run_where = ["h.status = 'completed'", _NOT_STREAM_H_SQL]
        run_params = []
        if podcast_slug:
            run_where.append("h.podcast_slug = ?")
            run_params.append(podcast_slug)
        run_where_sql = " AND ".join(run_where)

        run_row = conn.execute(
            f"""SELECT
                COUNT(*) AS total_runs,
                COALESCE(AVG(h.ads_detected), 0) AS avg_ads_removed,
                COALESCE(MIN(h.ads_detected), 0) AS min_ads_removed,
                COALESCE(MAX(h.ads_detected), 0) AS max_ads_removed,
                COALESCE(SUM(h.ads_detected), 0) AS total_ads_removed,
                COALESCE(AVG(h.audio_cues_detected), 0) AS avg_audio_cues,
                COALESCE(MIN(h.audio_cues_detected), 0) AS min_audio_cues,
                COALESCE(MAX(h.audio_cues_detected), 0) AS max_audio_cues,
                COALESCE(SUM(h.audio_cues_detected), 0) AS total_audio_cues,
                COALESCE(AVG(h.llm_cost), 0) AS avg_cost,
                COALESCE(MIN(h.llm_cost), 0) AS min_cost,
                COALESCE(MAX(h.llm_cost), 0) AS max_cost,
                COALESCE(AVG(h.processing_duration_seconds), 0) AS avg_processing_time,
                COALESCE(MIN(h.processing_duration_seconds), 0) AS min_processing_time,
                COALESCE(MAX(h.processing_duration_seconds), 0) AS max_processing_time,
                COALESCE(SUM(h.input_tokens), 0) AS total_input_tokens,
                COALESCE(SUM(h.output_tokens), 0) AS total_output_tokens,
                COALESCE(SUM(h.llm_cost), 0) AS total_llm_cost,
                COALESCE(AVG(h.input_tokens), 0) AS avg_input_tokens,
                COALESCE(AVG(h.output_tokens), 0) AS avg_output_tokens
            FROM processing_history h
            WHERE {run_where_sql}""",  # noqa: S608
            run_params
        ).fetchone()

        if not run_row or run_row['total_runs'] == 0:
            return {k: 0 for k in [
                'totalEpisodesProcessed', 'totalRuns', 'episodesWithTimeSaved',
                'avgTimeSavedSeconds', 'minTimeSavedSeconds',
                'maxTimeSavedSeconds', 'totalTimeSavedSeconds', 'avgAdsRemoved',
                'minAdsRemoved', 'maxAdsRemoved', 'totalAdsRemoved',
                'avgCostPerEpisode', 'minCostPerEpisode', 'maxCostPerEpisode',
                'avgProcessingTimeSeconds', 'minProcessingTimeSeconds',
                'maxProcessingTimeSeconds', 'avgEpisodeLengthSeconds',
                'minEpisodeLengthSeconds', 'maxEpisodeLengthSeconds',
                'totalInputTokens', 'totalOutputTokens', 'totalLlmCost',
                'avgInputTokens', 'avgOutputTokens',
                'avgAudioCuesDetected', 'minAudioCuesDetected',
                'maxAudioCuesDetected', 'totalAudioCuesDetected',
            ]}

        # Saved-time aggregates count only episodes that got shorter, so
        # avg * episodesWithTimeSaved == totalTimeSavedSeconds.
        ep_where_sql = " AND p.slug = ?" if podcast_slug else ""
        ep_params = [podcast_slug] if podcast_slug else []
        saved = _SAVED_SECONDS_CASE_SQL

        ep_row = conn.execute(
            f"""SELECT
                COUNT(*) AS total_episodes,
                COALESCE(AVG(e.original_duration), 0) AS avg_episode_length,
                COALESCE(MIN(e.original_duration), 0) AS min_episode_length,
                COALESCE(MAX(e.original_duration), 0) AS max_episode_length,
                COUNT({saved}) AS episodes_with_time_saved,
                COALESCE(AVG({saved}), 0) AS avg_time_saved,
                COALESCE(MIN({saved}), 0) AS min_time_saved,
                COALESCE(MAX({saved}), 0) AS max_time_saved,
                COALESCE(SUM({saved}), 0) AS total_time_saved
            FROM episodes e
            JOIN podcasts p ON p.id = e.podcast_id
            WHERE {_PROCESSED_EPISODE_EXISTS_SQL}{ep_where_sql}""",  # noqa: S608
            ep_params
        ).fetchone()

        return {
            'totalEpisodesProcessed': ep_row['total_episodes'],
            'totalRuns': run_row['total_runs'],
            'episodesWithTimeSaved': ep_row['episodes_with_time_saved'],
            'avgTimeSavedSeconds': round(ep_row['avg_time_saved'], 1),
            'minTimeSavedSeconds': round(ep_row['min_time_saved'], 1),
            'maxTimeSavedSeconds': round(ep_row['max_time_saved'], 1),
            'totalTimeSavedSeconds': round(ep_row['total_time_saved'], 1),
            'avgAdsRemoved': round(run_row['avg_ads_removed'], 1),
            'minAdsRemoved': run_row['min_ads_removed'],
            'maxAdsRemoved': run_row['max_ads_removed'],
            'totalAdsRemoved': run_row['total_ads_removed'],
            'avgCostPerEpisode': round(run_row['avg_cost'], 6),
            'minCostPerEpisode': round(run_row['min_cost'], 6),
            'maxCostPerEpisode': round(run_row['max_cost'], 6),
            'avgProcessingTimeSeconds': round(run_row['avg_processing_time'], 1),
            'minProcessingTimeSeconds': round(run_row['min_processing_time'], 1),
            'maxProcessingTimeSeconds': round(run_row['max_processing_time'], 1),
            'avgEpisodeLengthSeconds': round(ep_row['avg_episode_length'], 1),
            'minEpisodeLengthSeconds': round(ep_row['min_episode_length'], 1),
            'maxEpisodeLengthSeconds': round(ep_row['max_episode_length'], 1),
            'totalInputTokens': run_row['total_input_tokens'],
            'totalOutputTokens': run_row['total_output_tokens'],
            'totalLlmCost': round(run_row['total_llm_cost'], 6),
            'avgInputTokens': round(run_row['avg_input_tokens']),
            'avgOutputTokens': round(run_row['avg_output_tokens']),
            'avgAudioCuesDetected': round(run_row['avg_audio_cues'], 1),
            'minAudioCuesDetected': run_row['min_audio_cues'],
            'maxAudioCuesDetected': run_row['max_audio_cues'],
            'totalAudioCuesDetected': run_row['total_audio_cues'],
        }

    def get_stats_by_day(self, podcast_slug: str = None, tz_name: str = None) -> list[dict]:
        """Get episode processing counts by weekday in the viewer's zone (`tz_name`, else UTC)."""
        conn = self.get_connection()
        where_clauses = ["status = 'completed'", _NOT_STREAM_SQL]
        params = []
        if podcast_slug:
            where_clauses.append("podcast_slug = ?")
            params.append(podcast_slug)
        where_sql = " AND ".join(where_clauses)

        rows = conn.execute(
            f"""SELECT processed_at, ads_detected
            FROM processing_history
            WHERE {where_sql} AND processed_at IS NOT NULL""",  # noqa: S608
            params
        ).fetchall()

        zone = resolve_display_timezone(tz_name)
        counts = [0] * 7
        ad_sums = [0.0] * 7
        ad_counts = [0] * 7
        for row in rows:
            moment = parse_iso_utc(row['processed_at'])
            if moment is None:
                continue
            index = (moment.astimezone(zone).weekday() + 1) % 7  # 0 = Sunday
            counts[index] += 1
            if row['ads_detected'] is not None:
                ad_sums[index] += row['ads_detected']
                ad_counts[index] += 1

        day_names = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday']
        return [{
            'day': day_names[i],
            'dayIndex': i,
            'count': counts[i],
            'avgAds': round(ad_sums[i] / ad_counts[i], 1) if ad_counts[i] else 0,
        } for i in range(7)]

    def get_stats_by_podcast(self) -> list[dict]:
        """Get per-podcast aggregate stats, ordered by total ads removed."""
        conn = self.get_connection()
        run_rows = conn.execute(
            f"""SELECT
                h.podcast_slug,
                h.podcast_title,
                COUNT(*) AS run_count,
                COALESCE(SUM(h.ads_detected), 0) AS total_ads,
                COALESCE(AVG(h.ads_detected), 0) AS avg_ads,
                COALESCE(SUM(h.llm_cost), 0) AS total_cost,
                COALESCE(SUM(h.input_tokens), 0) AS total_input_tokens,
                COALESCE(SUM(h.output_tokens), 0) AS total_output_tokens,
                COALESCE(AVG(h.input_tokens + h.output_tokens), 0) AS avg_tokens_per_episode
            FROM processing_history h
            WHERE h.status = 'completed' AND {_NOT_STREAM_H_SQL}
            GROUP BY h.podcast_slug
            ORDER BY total_ads DESC"""  # noqa: S608
        ).fetchall()

        ep_rows = conn.execute(
            f"""SELECT
                p.slug AS podcast_slug,
                COUNT(*) AS episode_count,
                COALESCE(AVG(e.original_duration), 0) AS avg_episode_length,
                COALESCE(AVG({_SAVED_SECONDS_CASE_SQL}), 0) AS avg_time_saved
            FROM episodes e
            JOIN podcasts p ON p.id = e.podcast_id
            WHERE {_PROCESSED_EPISODE_EXISTS_SQL}
            GROUP BY p.slug"""  # noqa: S608
        ).fetchall()
        ep_by_slug = {r['podcast_slug']: r for r in ep_rows}

        results = []
        for r in run_rows:
            ep = ep_by_slug.get(r['podcast_slug'])
            results.append({
                'podcastSlug': r['podcast_slug'],
                'podcastTitle': r['podcast_title'],
                'episodeCount': ep['episode_count'] if ep else 0,
                'totalAds': r['total_ads'],
                'avgAds': round(r['avg_ads'], 1),
                'avgEpisodeLengthSeconds': round(ep['avg_episode_length'], 1) if ep else 0,
                'avgTimeSavedSeconds': round(ep['avg_time_saved'], 1) if ep else 0,
                'totalCost': round(r['total_cost'], 6),
                'totalInputTokens': r['total_input_tokens'],
                'totalOutputTokens': r['total_output_tokens'],
                'avgTokensPerEpisode': round(r['avg_tokens_per_episode']),
                'runCount': r['run_count'],
            })
        return results

    def get_reviewer_stats(self, podcast_slug: str = None,
                           episode_id: str = None) -> dict:
        """Aggregate ad reviewer stats from ad_reviewer_log.

        Filters: podcast_slug joins to podcasts.slug; episode_id is the raw episodes
        id. Either, both or neither may be set.
        """
        conn = self.get_connection()
        where: list[str] = []
        params: list = []
        if episode_id:
            where.append("l.episode_id = ?")
            params.append(episode_id)
        if podcast_slug:
            where.append(
                "l.podcast_id IN (SELECT id FROM podcasts WHERE slug = ?)"
            )
            params.append(podcast_slug)
        where_clause = ("WHERE " + " AND ".join(where)) if where else ""

        # SQL-side aggregation. Avg shift is (|delta_start| + |delta_end|) / 2 across
        # adjust rows: AVG does the mean over the inline numerator.
        agg_rows = conn.execute(
            f"""
            SELECT verdict, pass, COUNT(*) AS n,
                   AVG(
                       (ABS(adjusted_start - original_start) +
                        ABS(adjusted_end - original_end)) / 2.0
                   ) AS avg_shift
            FROM ad_reviewer_log l
            {where_clause}
            GROUP BY verdict, pass
            """,  # noqa: S608
            params,
        ).fetchall()

        counts = {
            'confirmed': 0, 'adjust': 0, 'reject': 0,
            'resurrect': 0, 'inconclusive': 0, 'failure': 0,
        }
        pass1_adjust = 0
        pass2_adjust = 0
        adjust_shift_sum = 0.0
        adjust_shift_count = 0

        for r in agg_rows:
            verdict = r['verdict']
            n = r['n']
            counts[verdict] = counts.get(verdict, 0) + n
            if verdict == 'adjust':
                if r['pass'] == 1:
                    pass1_adjust += n
                else:
                    pass2_adjust += n
                if r['avg_shift'] is not None:
                    adjust_shift_sum += r['avg_shift'] * n
                    adjust_shift_count += n

        avg_adjust_magnitude = (
            round(adjust_shift_sum / adjust_shift_count, 2)
            if adjust_shift_count else 0.0
        )

        return {
            'byMode': self._reviewer_stats_by_mode(conn, where_clause, params),
            'totalReviews': sum(counts.values()),
            'verdictCounts': counts,
            'pass1AdjustmentCount': pass1_adjust,
            'pass2AdjustmentCount': pass2_adjust,
            'avgBoundaryShiftSeconds': avg_adjust_magnitude,
            'resurrectionCount': counts.get('resurrect', 0),
            'failureCount': counts.get('failure', 0),
        }

    @staticmethod
    def _reviewer_stats_by_mode(conn, where_clause: str, params: list) -> dict:
        """Verdict counts and mean |shift| per addressing mode; NULL-mode rows are excluded."""
        clause = (where_clause + " AND " if where_clause else "WHERE ") + \
            "l.addressing_mode IN ('timestamps', 'segment_ids')"
        rows = conn.execute(
            f"""
            SELECT addressing_mode, verdict, COUNT(*) AS n,
                   AVG((ABS(adjusted_start - original_start) +
                        ABS(adjusted_end - original_end)) / 2.0) AS avg_shift
            FROM ad_reviewer_log l
            {clause}
            GROUP BY addressing_mode, verdict
            """,  # noqa: S608
            params,
        ).fetchall()
        modes = _blank_by_mode({'reviews': 0, **dict.fromkeys(_REVIEWER_VERDICT_KEYS.values(), 0),
                                'avgBoundaryShiftSeconds': None})
        for r in rows:
            entry = modes[r['addressing_mode']]
            entry['reviews'] += r['n']
            if r['verdict'] in _REVIEWER_VERDICT_KEYS:
                entry[_REVIEWER_VERDICT_KEYS[r['verdict']]] += r['n']
            if r['verdict'] == 'adjust' and r['avg_shift'] is not None:
                entry['avgBoundaryShiftSeconds'] = round(r['avg_shift'], 2)
        return modes

    def record_addressing_log(self, podcast_slug: str, episode_id: str,
                               pass_name: str, configured_mode: str,
                               effective_mode: str, windows_judged: int,
                               windows_compliant: int, *,
                               ads_proposed: int | None = None,
                               ads_kept: int | None = None,
                               ads_dropped_invalid_ref: int | None = None,
                               ads_dropped_out_of_window: int | None = None,
                               ads_dropped_too_long: int | None = None) -> None:
        """Record one addressing-mode sample to addressing_log (random addressing mode A/B tracking).

        One row per detection/verification pass that judged a window. Omitted yield
        keywords store NULL, meaning no yield data (as for pre-2.92 rows). Callers
        wrap this in try/except; stats must never fail a detection pass.
        """
        conn = self.get_connection()
        conn.execute(
            """INSERT INTO addressing_log
               (podcast_slug, episode_id, pass_name, configured_mode,
                effective_mode, windows_judged, windows_compliant,
                ads_proposed, ads_kept, ads_dropped_invalid_ref,
                ads_dropped_out_of_window, ads_dropped_too_long)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (podcast_slug, episode_id, pass_name, configured_mode,
             effective_mode, windows_judged, windows_compliant,
             ads_proposed, ads_kept, ads_dropped_invalid_ref,
             ads_dropped_out_of_window, ads_dropped_too_long),
        )
        conn.commit()

    def get_addressing_stats(self, podcast_slug: str = None) -> dict:
        """Aggregate per-effective-mode LLM contract compliance from addressing_log.

        Always includes 'timestamps' and 'segment_ids', zeroed when a mode has no
        rows, so the UI can tell unconfigured from unused.
        """
        conn = self.get_connection()
        where_clause = ""
        params: list = []
        if podcast_slug:
            where_clause = "WHERE podcast_slug = ?"
            params.append(podcast_slug)

        rows = conn.execute(
            f"""
            SELECT effective_mode,
                   COUNT(*) AS runs,
                   SUM(windows_judged) AS windows_judged,
                   SUM(windows_compliant) AS windows_compliant,
                   COUNT(ads_proposed) AS yield_runs,
                   SUM(ads_proposed) AS ads_proposed,
                   SUM(ads_kept) AS ads_kept,
                   SUM(ads_dropped_invalid_ref) AS dropped_invalid_ref,
                   SUM(ads_dropped_out_of_window) AS dropped_out_of_window,
                   SUM(ads_dropped_too_long) AS dropped_too_long
            FROM addressing_log
            {where_clause}
            GROUP BY effective_mode
            """,  # noqa: S608
            params,
        ).fetchall()

        zero = {
            'runs': 0, 'windowsJudged': 0, 'windowsCompliant': 0,
            'compliancePct': 0.0, 'yieldRuns': 0, 'adsProposed': 0,
            'adsKept': 0, 'adsDroppedInvalidRef': 0,
            'adsDroppedOutOfWindow': 0, 'adsDroppedTooLong': 0,
            'keptPct': 0.0,
        }
        modes = {mode: dict(zero) for mode in ('timestamps', 'segment_ids')}
        for r in rows:
            judged = r['windows_judged'] or 0
            compliant = r['windows_compliant'] or 0
            # SUM skips NULLs and COUNT(col) counts non-NULL, so rows from
            # before yield recording existed never dilute these rates.
            proposed = r['ads_proposed'] or 0
            kept = r['ads_kept'] or 0
            modes[r['effective_mode']] = {
                'runs': r['runs'],
                'windowsJudged': judged,
                'windowsCompliant': compliant,
                'compliancePct': round(100.0 * compliant / judged, 1) if judged else 0.0,
                'yieldRuns': r['yield_runs'] or 0,
                'adsProposed': proposed,
                'adsKept': kept,
                'adsDroppedInvalidRef': r['dropped_invalid_ref'] or 0,
                'adsDroppedOutOfWindow': r['dropped_out_of_window'] or 0,
                'adsDroppedTooLong': r['dropped_too_long'] or 0,
                'keptPct': round(100.0 * kept / proposed, 1) if proposed else 0.0,
            }
        return {'modes': modes,
                'byMode': self._addressing_outcomes_by_mode(conn, podcast_slug)}

    def _addressing_outcomes_by_mode(self, conn, podcast_slug: str | None) -> dict:
        """Per-mode correction rates and mean snap distance, grouped per marker."""
        out = _blank_by_mode({'heldRate': None, 'approveRate': None, 'rejectRate': None,
                              'avgSnapDistance': None})
        podcast_id = None
        if podcast_slug:
            row = conn.execute("SELECT id FROM podcasts WHERE slug = ?", (podcast_slug,)).fetchone()
            podcast_id = row[0] if row else None
        feed_params = [podcast_id] if podcast_slug else []
        for r in conn.execute(
            f"""
            SELECT addressing_mode, COUNT(*) AS n,
                   SUM(correction_type IN ('confirm', 'boundary_adjustment')) AS approved,
                   SUM(correction_type = 'false_positive') AS rejected,
                   SUM(source_hold_reason IS NOT NULL OR hold_id IS NOT NULL) AS held
            FROM pattern_corrections
            WHERE addressing_mode IN ('timestamps', 'segment_ids') {'AND podcast_id = ?' if podcast_slug else ''}
            GROUP BY addressing_mode
            """,  # noqa: S608
            feed_params,
        ).fetchall():
            out[r['addressing_mode']].update(
                heldRate=round(r['held'] / r['n'], 4),
                approveRate=round(r['approved'] / r['n'], 4),
                rejectRate=round(r['rejected'] / r['n'], 4),
            )

        # Distance from the model's raw bounds to the stored marker, all correction
        # stages included. The recent window keeps the stats request bounded.
        cutoff = (datetime.now(timezone.utc) - timedelta(days=_SNAP_WINDOW_DAYS)
                  ).strftime('%Y-%m-%dT%H:%M:%SZ')
        snap = self._episode_snap_sums(conn, cutoff, feed_params)
        for mode, (total, n) in snap.items():
            if n:
                out[mode]['avgSnapDistance'] = round(total / n, 3)
        return out

    def _episode_snap_sums(self, conn, cutoff: str, feed_params: list) -> dict:
        """Snap-distance (sum, count) per mode over the newest episodes with raw LLM bounds.

        Reads the episode_snap_stats cache; episodes without a row are computed from
        episode_details (the slow read) and cached best-effort.
        """
        feed_filter = "AND e.podcast_id = ?" if feed_params else ""
        rows = conn.execute(
            f"""
            SELECT e.id, s.has_llm, s.ts_total, s.ts_n, s.seg_total, s.seg_n
            FROM episodes e
            LEFT JOIN episode_snap_stats s ON s.episode_id = e.id
            WHERE COALESCE(e.processed_at, e.updated_at) >= ?
              AND EXISTS (SELECT 1 FROM episode_details d WHERE d.episode_id = e.id)
              {feed_filter}
            ORDER BY COALESCE(e.processed_at, e.updated_at) DESC
            """,  # noqa: S608
            [cutoff] + feed_params,
        ).fetchall()
        computed: dict = {}
        sums = {mode: [0.0, 0] for mode in _ADDRESSING_MODES}
        used = 0
        for i, r in enumerate(rows):
            if r['has_llm'] is None:
                if r['id'] not in computed:
                    # Fill in query order, a chunk at a time, so the cap bounds the slow reads.
                    todo = [x['id'] for x in rows[i:] if x['has_llm'] is None][:_SNAP_FILL_CHUNK]
                    computed.update(self._compute_snap_stats(todo))
                vals = computed[r['id']]
            else:
                vals = (r['has_llm'], r['ts_total'], r['ts_n'], r['seg_total'], r['seg_n'])
            if not vals[0]:
                continue
            for mode, total, n in (('timestamps', vals[1], vals[2]), ('segment_ids', vals[3], vals[4])):
                sums[mode][0] += total
                sums[mode][1] += n
            used += 1
            if used >= _SNAP_MAX_EPISODES:
                break
        return sums

    def _compute_snap_stats(self, episode_pks: list) -> dict:
        """{episodes.id: (has_llm, ts_total, ts_n, seg_total, seg_n)}; caches them when it can."""
        out: dict = {}
        texts: dict = {}
        conn = self.get_connection()
        for chunk in chunked(episode_pks):
            for r in conn.execute(
                f"""
                SELECT episode_id, ad_markers_json,
                       COALESCE(ad_markers_json LIKE '%"llm_start"%', 0) AS has_llm
                FROM episode_details WHERE episode_id IN ({','.join('?' for _ in chunk)})
                """,  # noqa: S608
                chunk,
            ).fetchall():
                tot = {mode: [0.0, 0] for mode in _ADDRESSING_MODES}
                if r['has_llm']:
                    try:
                        markers = json.loads(r['ad_markers_json'])
                    except (TypeError, ValueError):
                        markers = []
                    for m in markers if isinstance(markers, list) else []:
                        found = _marker_snap_dist(m)
                        if found:
                            tot[found[0]][0] += found[1]
                            tot[found[0]][1] += 1
                out[r['episode_id']] = (r['has_llm'], tot['timestamps'][0], tot['timestamps'][1],
                                        tot['segment_ids'][0], tot['segment_ids'][1])
                texts[r['episode_id']] = r['ad_markers_json']
        # An episode_details row can vanish between the candidate query and this read.
        for pk in episode_pks:
            out.setdefault(pk, (0, 0.0, 0, 0.0, 0))
        self._store_snap_stats(out, texts)
        return out

    def _store_snap_stats(self, computed: dict, texts: dict) -> None:
        """Best-effort cache write; a row is stored only if its markers are unchanged since the read."""
        if not texts or self.get_connection().in_transaction:
            return
        try:
            for chunk in chunked(list(texts.items())):
                with self.transaction(immediate=True, busy_timeout_ms=_SNAP_FILL_BUSY_MS) as conn:
                    conn.executemany(
                        "INSERT OR IGNORE INTO episode_snap_stats "
                        "(episode_id, has_llm, ts_total, ts_n, seg_total, seg_n) "
                        "SELECT d.episode_id, ?, ?, ?, ?, ? FROM episode_details d "
                        "JOIN episodes e ON e.id = d.episode_id "
                        "WHERE d.episode_id = ? AND d.ad_markers_json IS ?",
                        [(*computed[pk][0:5], pk, text) for pk, text in chunk])
        except sqlite3.Error as e:
            logger.info(f"Skipped episode_snap_stats fill: {e}")
