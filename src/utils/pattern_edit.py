"""Tell whether an AdSieve pattern was edited after its last sync."""
import hashlib
import json

from utils.pattern_merge import is_own
from utils.pattern_similarity import canonicalize_for_dedupe


def _variants(value) -> list[str]:
    if isinstance(value, str):
        try:
            value = json.loads(value) if value else []
        except ValueError:
            return []
    return [v for v in value or [] if isinstance(v, str)]


def edit_hash(row: dict) -> str:
    """Hash of the pattern content with case, whitespace and variant order ignored."""
    parts = [
        canonicalize_for_dedupe(row.get('text_template') or ''),
        sorted(canonicalize_for_dedupe(v) for v in _variants(row.get('intro_variants'))),
        sorted(canonicalize_for_dedupe(v) for v in _variants(row.get('outro_variants'))),
    ]
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode('utf-8')).hexdigest()


def edit_state(row: dict) -> str:
    """own, not_synced, unedited or edited."""
    if is_own(row):
        return 'own'
    synced = row.get('community_synced_hash')
    if not synced:
        return 'not_synced'
    return 'unedited' if synced == edit_hash(row) else 'edited'
