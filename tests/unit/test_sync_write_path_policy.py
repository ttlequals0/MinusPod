"""Guard 2: every ad_patterns write reachable from community sync is scoped to source = 'community'."""
import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / 'src'

# (file, function) pairs that sync calls into, or that purge/restore community rows.
SYNC_FUNCTIONS = {
    ('community_sync.py', None),
    ('community_import_scope.py', None),
    ('pattern_service.py', 'import_community_pattern'),
    ('database/patterns.py', 'update_community_pattern'),
    ('database/patterns.py', 'delete_community_pattern'),
    ('database/patterns.py', 'delete_all_community_patterns'),
    ('database/community_snapshots.py', 'restore_community_snapshot'),
    ('database/community_snapshots.py', '_restore_community_row'),
}
# function name -> reason a statement without the predicate is acceptable
ALLOWLIST: dict[str, str] = {}
STATEMENT_MARKERS = ('UPDATE ad_patterns', 'DELETE FROM ad_patterns')
GENERIC_WRITERS = {'update_ad_pattern', 'delete_ad_pattern', '_update_ad_pattern_conn',
                   '_delete_ad_pattern_conn', 'bulk_delete_patterns', '_bulk_delete_patterns_conn',
                   'bulk_disable_patterns', 'set_pattern_protected'}


def _text(node: ast.AST) -> str:
    return ''.join(c.value for c in ast.walk(node) if isinstance(c, ast.Constant) and isinstance(c.value, str))


def _scopes(path: str, name: str | None):
    tree = ast.parse((SRC / path).read_text())
    if name is None:
        return [(path, tree)]
    return [(name, n) for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name]


def _all_scopes():
    for path, name in sorted(SYNC_FUNCTIONS, key=str):
        found = _scopes(path, name)
        assert found, f'{path}:{name} not found; update SYNC_FUNCTIONS'
        yield from found


def test_every_sync_statement_has_a_community_predicate():
    seen = 0
    for label, node in _all_scopes():
        parts = {id(c) for j in ast.walk(node) if isinstance(j, ast.JoinedStr) for c in ast.walk(j)
                 if isinstance(c, ast.Constant)}
        for const in ast.walk(node):
            if id(const) in parts or not isinstance(const, (ast.Constant, ast.JoinedStr)):
                continue
            text = _text(const)
            if not any(marker in text for marker in STATEMENT_MARKERS):
                continue
            seen += 1
            assert "source = 'community'" in text or label in ALLOWLIST, (
                f"{label}: ad_patterns write without a source = 'community' predicate: {text[:80]!r}")
    assert seen >= 3


def test_sync_code_never_calls_the_generic_writers():
    for label, node in _all_scopes():
        called = {n.func.attr for n in ast.walk(node)
                  if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
        assert not called & GENERIC_WRITERS, f'{label} calls {called & GENERIC_WRITERS}'


def test_import_community_pattern_creates_only_community_rows():
    (_, fn), = _scopes('pattern_service.py', 'import_community_pattern')
    creates = [n for n in ast.walk(fn) if isinstance(n, ast.Call)
               and isinstance(n.func, ast.Attribute) and n.func.attr == 'create_ad_pattern']
    assert creates
    for call in creates:
        source = next(k.value for k in call.keywords if k.arg == 'source')
        assert isinstance(source, ast.Constant) and source.value == 'community'


def test_community_writers_ignore_a_local_row(tmp_path):
    from database import Database
    Database._instance = None  # type: ignore[attr-defined]
    db = Database(data_dir=str(tmp_path))
    try:
        local_id = db.create_ad_pattern(scope='global', text_template='acme local text', source='local')
        db.get_connection().execute(
            "INSERT INTO audio_fingerprints (pattern_id, fingerprint, duration) VALUES (?, x'00', 1.0)", (local_id,))
        db.get_connection().commit()
        assert db.update_community_pattern(local_id, is_active=0) is False
        assert db.delete_community_pattern(local_id) is False
        conn = db.get_connection()
        assert conn.execute('SELECT is_active FROM ad_patterns WHERE id = ?', (local_id,)).fetchone()[0] == 1
        assert conn.execute('SELECT COUNT(*) FROM audio_fingerprints WHERE pattern_id = ?', (local_id,)).fetchone()[0] == 1
    finally:
        Database._instance = None  # type: ignore[attr-defined]
