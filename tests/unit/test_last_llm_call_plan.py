"""The last-LLM-call lookup walks the created_at index and stops at the first match."""
from database import Database
from database.stats import _LAST_LLM_CALL_SQL


def test_the_last_call_query_uses_the_created_at_index_not_the_state_index(tmp_path):
    Database._instance = None  # type: ignore[attr-defined]
    db = Database(data_dir=str(tmp_path))
    try:
        plan = ' '.join(r['detail'] for r in db.get_connection().execute('EXPLAIN QUERY PLAN ' + _LAST_LLM_CALL_SQL))
        assert 'idx_llm_call_usage_created' in plan
        assert 'idx_llm_call_usage_state' not in plan
        assert 'TEMP B-TREE' not in plan
        assert db.get_last_llm_call() is None
    finally:
        Database._instance = None  # type: ignore[attr-defined]
