"""Network and DAI platform lists kept in ad_scope_networks and ad_scope_platforms."""
import json
import logging
import re
import threading

import ad_scope_seed
from utils.app_version import APP_VERSION
from utils.shared_rules import validate_text

logger = logging.getLogger(__name__)

AD_SCOPE_KINDS = {'networks': 'ad_scope_networks', 'platforms': 'ad_scope_platforms'}

# One counter moved by any write to either table, so every worker sees a change on its next read.
_BUMP = 'BEGIN UPDATE ad_scope_version SET version = version + 1 WHERE id = 1; END'
AD_SCOPE_VERSION_SQL = (
    'CREATE TABLE IF NOT EXISTS ad_scope_version ('
    'id INTEGER PRIMARY KEY CHECK (id = 1), version INTEGER NOT NULL)',
    'INSERT OR IGNORE INTO ad_scope_version (id, version) VALUES (1, 0)',
    *(f'CREATE TRIGGER IF NOT EXISTS {table}_{event.lower()} AFTER {event} ON {table} {_BUMP}'
      for table in AD_SCOPE_KINDS.values() for event in ('INSERT', 'UPDATE', 'DELETE')),
)

_SCOPE_ID_RE = re.compile(r'[a-z0-9_]{1,40}')
MAX_SCOPE_NAME = 80
MAX_SCOPE_SIGNATURES = 20
MAX_SIGNATURE_CHARS = 100
PLATFORM_SCOPE_GATE = 'ad_patterns_platform_scope_v1'
SPONSORBLOCK_SOURCE_GATE = 'ad_patterns_sponsorblock_source_v1'
_platform_scope_ready: set[str] = set()
_cache: dict[tuple[str, str], tuple[int, list[dict]]] = {}
_cache_lock = threading.Lock()


class PlatformScopeNotReady(Exception):
    """The patterns table upgrade that allows scope 'platform' has not completed."""


class UnknownPlatform(Exception):
    """The value is not the id of a known ad platform; `value` is what was given."""

    def __init__(self, value):
        super().__init__(value)
        self.value = value


def validate_platform_scope(db, dai_platform) -> str:
    """The stripped id of a known ad platform; raises PlatformScopeNotReady, then UnknownPlatform."""
    if not db.platform_scope_ready():
        raise PlatformScopeNotReady()
    if not isinstance(dai_platform, str) or not db.ad_platform_exists(dai_platform.strip()):
        raise UnknownPlatform(dai_platform)
    return dai_platform.strip()


def validate_platform_override(db, value) -> str | None:
    """A feed's platform override: the stripped id of a known platform, None for null or blank; else UnknownPlatform."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or not db.ad_platform_exists(value.strip()):
        raise UnknownPlatform(value)
    return value.strip()


def _title_name(entry_id: str) -> str:
    return entry_id.replace('_', ' ').title()


def display_name(entry_id: str) -> str:
    return ad_scope_seed.SEED_DISPLAY_NAMES.get(entry_id) or _title_name(entry_id)


def seed_ad_scope_tables(conn) -> None:
    """Insert built-in rows that are missing; an existing row is never touched except an old default name."""
    for kind, seed in (('networks', ad_scope_seed.SEED_NETWORKS),
                       ('platforms', ad_scope_seed.SEED_PLATFORMS)):
        table = AD_SCOPE_KINDS[kind]
        for position, (entry_id, signatures) in enumerate(seed.items()):
            conn.execute(
                f'INSERT OR IGNORE INTO {table} '  # noqa: S608
                '(id, name, signatures, position, added_in_version, retired, source) '
                "VALUES (?, ?, ?, ?, ?, 0, 'builtin')",
                (entry_id, display_name(entry_id), json.dumps(signatures), position, APP_VERSION))
            # A built-in still carrying the title-cased name an earlier build gave it takes the proper name;
            # a name an operator changed no longer equals the old one and stays.
            if display_name(entry_id) != _title_name(entry_id):
                conn.execute(
                    f"UPDATE {table} SET name = ? WHERE id = ? AND source = 'builtin' AND name = ?",  # noqa: S608
                    (display_name(entry_id), entry_id, _title_name(entry_id)))


def seed_ad_scope_tables_once(conn) -> None:
    """Seed once per SEED_VERSION so a worker start does not rewrite the lists."""
    gate = f'ad_scope_seed_v{ad_scope_seed.SEED_VERSION}'
    if conn.execute('SELECT 1 FROM schema_migrations WHERE name = ?', (gate,)).fetchone():
        return
    seed_ad_scope_tables(conn)
    conn.execute('INSERT OR IGNORE INTO schema_migrations (name) VALUES (?)', (gate,))


def _valid_server_scope(entry) -> bool:
    """True when a server-listed network or platform has a safe id, name and signature list."""
    if not isinstance(entry, dict):
        return False
    scope_id, name, signatures = entry.get('id'), entry.get('name'), entry.get('signatures')
    if not isinstance(scope_id, str) or not _SCOPE_ID_RE.fullmatch(scope_id):
        return False
    if not isinstance(name, str) or not 1 <= len(name) <= MAX_SCOPE_NAME or not name.strip() or validate_text(name):
        return False
    if not isinstance(signatures, list) or len(signatures) > MAX_SCOPE_SIGNATURES:
        return False
    return all(isinstance(sig, str) and 1 <= len(sig) <= MAX_SIGNATURE_CHARS and sig.strip() and not validate_text(sig)
               for sig in signatures) and isinstance(entry.get('retired', False), bool)


class AdScopeMixin:
    """Cached reads of the network and DAI platform tables."""

    def _ad_scope_rows(self, kind: str) -> list[dict]:
        """Active rows in match order, cached per database file until the counter moves."""
        table = AD_SCOPE_KINDS[kind]
        conn = self.get_connection()

        def load() -> list[dict]:
            return [
                {'id': r['id'], 'name': r['name'], 'signatures': json.loads(r['signatures'])}
                for r in conn.execute(
                    f'SELECT id, name, signatures FROM {table} '  # noqa: S608
                    'WHERE retired = 0 ORDER BY position, id')
            ]

        # Inside a transaction the counter can include a write that later rolls back.
        if conn.in_transaction:
            return load()
        row = conn.execute('SELECT version FROM ad_scope_version WHERE id = 1').fetchone()
        if row is None:
            return load()
        key = (str(self.db_path), kind)
        with _cache_lock:
            cached = _cache.get(key)
            if cached and cached[0] == row[0]:
                return cached[1]
        rows = load()
        with _cache_lock:
            _cache[key] = (row[0], rows)
        return rows

    def platform_scope_ready(self) -> bool:
        """True once the ad_patterns rebuild that allows scope 'platform' has completed; a yes is cached."""
        path = str(self.db_path)
        if path in _platform_scope_ready:
            return True
        ready = self.get_connection().execute(
            'SELECT 1 FROM schema_migrations WHERE name = ?', (PLATFORM_SCOPE_GATE,)).fetchone() is not None
        if ready:
            _platform_scope_ready.add(path)
        return ready

    def ad_platform_exists(self, dai_platform: str) -> bool:
        """True when ad_scope_platforms has the id, retired or not."""
        return bool(dai_platform) and self.get_connection().execute(
            'SELECT 1 FROM ad_scope_platforms WHERE id = ?', (dai_platform,)).fetchone() is not None

    def get_ad_scope_signatures(self, kind: str) -> list[tuple[str, list[str]]]:
        """(id, signatures) for each active row, in the order detection tries them."""
        return [(r['id'], r['signatures']) for r in self._ad_scope_rows(kind)]

    def get_ad_scope_names(self, kind: str) -> list[tuple[str, str]]:
        """(id, display name) for each active row."""
        return [(r['id'], r['name']) for r in self._ad_scope_rows(kind)]

    def get_ad_scope_ids(self, kind):
        # Retired scopes remain valid for receiving existing patterns.
        table = AD_SCOPE_KINDS[kind]
        return {r['id'] for r in self.get_connection().execute(f'SELECT id FROM {table}')}  # noqa: S608

    def apply_server_ad_scopes(self, payload: dict) -> dict:
        """Merge the server's network and platform lists; rows are inserted or updated, never deleted."""
        counts = {'inserted': 0, 'updated': 0, 'skipped': 0}
        with self.transaction() as conn:
            for kind, key in (('networks', 'networks'), ('platforms', 'ad_platforms')):
                table = AD_SCOPE_KINDS[kind]
                position = conn.execute(f'SELECT COALESCE(MAX(position), -1) FROM {table}').fetchone()[0]  # noqa: S608
                seen = set()
                for entry in payload.get(key) or []:
                    if not _valid_server_scope(entry) or entry['id'] in seen:
                        counts['skipped'] += 1
                        continue
                    seen.add(entry['id'])
                    values = (entry['name'], json.dumps(entry['signatures']), str(entry.get('added_in') or ''),
                              int(entry.get('retired', False)))
                    updated = conn.execute(
                        f"UPDATE ad_scope_{kind} SET name = ?, signatures = ?, added_in_version = ?, retired = ?, "  # noqa: S608
                        "source = 'server' WHERE id = ?", (*values, entry['id'])).rowcount
                    if updated:
                        counts['updated'] += 1
                        continue
                    position += 1
                    conn.execute(
                        f'INSERT INTO {table} (id, name, signatures, added_in_version, retired, position, source) '  # noqa: S608
                        "VALUES (?, ?, ?, ?, ?, ?, 'server')", (entry['id'], *values, position))
                    counts['inserted'] += 1
        return counts
