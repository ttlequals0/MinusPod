"""Per-sponsor near-duplicate clustering for merge suggestions (#399).

Groups same-sponsor patterns with near-identical canonicalized templates so the UI can offer to fold them.
Pairwise SequenceMatcher is O(n*m), so results are cached per sponsor group and
recomputed only when the group's membership or text signature changes.
"""
import hashlib
import json
import logging
import time
from collections.abc import Sequence

from utils.pattern_merge import is_own
from utils.pattern_similarity import VARIANT_THRESHOLD, canonicalize_for_dedupe, similarity

logger = logging.getLogger('podcast.pattern_clusters')

_SLOW_CALL_MS = 500

# (sponsor_id, own) -> (signature, clusters). Per-process cache; a signature mismatch
# always recomputes, so a stale worker can only recompute, never serve wrong
# data.
_CACHE: dict[object, tuple[str, list[dict]]] = {}


def _group_signature(patterns: Sequence[dict]) -> str:
    """Stable hash of (id, text_template) for every member. Create, edit,
    delete, and sponsor reassignment all change this, busting the cache."""
    items = sorted((p['id'], p.get('text_template') or '') for p in patterns)
    return hashlib.sha256(json.dumps(items).encode('utf-8')).hexdigest()


def tiebreaker_key(pattern: dict):
    """Keep-target preference: most confirmations, fewest false positives,
    longest template, then lowest id (terminal, stable across runs/machines)."""
    return (
        -(pattern.get('confirmation_count') or 0),
        pattern.get('false_positive_count') or 0,
        -len(pattern.get('text_template') or ''),
        pattern['id'],
    )


def _connected_components(ids: list, edges: list[tuple]) -> list[list]:
    """Union-find connected components over the similarity edges."""
    parent = {i: i for i in ids}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b in edges:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    comps: dict[object, list] = {}
    for i in ids:
        comps.setdefault(find(i), []).append(i)
    return list(comps.values())


def _cluster_group(patterns: list[dict]) -> list[dict]:
    """Cluster one sponsor group; one suggestion per cluster of >=2 patterns
    connected by >= the variant threshold similarity."""
    by_id = {p['id']: p for p in patterns}
    canon = {
        p['id']: canonicalize_for_dedupe(p.get('text_template') or '', p.get('source_language'))
        for p in patterns
    }
    ids = list(by_id)
    edges: list[tuple] = []
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            a, b = ids[i], ids[j]
            if similarity(canon[a], canon[b]) >= VARIANT_THRESHOLD:
                edges.append((a, b))

    suggestions: list[dict] = []
    for comp in _connected_components(ids, edges):
        if len(comp) < 2:
            continue
        members = sorted((by_id[i] for i in comp), key=tiebreaker_key)
        keep = members[0]
        suggestions.append({
            'sponsor_id': keep.get('sponsor_id'),
            'sponsor': keep.get('sponsor'),
            'suggested_keep_id': keep['id'],
            'pattern_ids': [m['id'] for m in members],
            'count': len(members),
        })
    return suggestions


def merge_suggestions(patterns: Sequence[dict]) -> list[dict]:
    """All merge suggestions across (sponsor, own-or-community) groups, cached per group signature.
    Patterns without a sponsor_id are never clustered (cross-sponsor folding is
    unsafe)."""
    started = time.monotonic()
    groups: dict[object, list[dict]] = {}
    for p in patterns:
        sid = p.get('sponsor_id')
        if sid is None:
            continue
        groups.setdefault((sid, is_own(p)), []).append(p)

    out: list[dict] = []
    n_groups = n_cached = n_recomputed = largest = pairs = 0
    for key, group in groups.items():
        if len(group) < 2:
            _CACHE.pop(key, None)
            continue
        n_groups += 1
        sig = _group_signature(group)
        cached = _CACHE.get(key)
        if cached and cached[0] == sig:
            clusters = cached[1]
            n_cached += 1
        else:
            n_recomputed += 1
            largest = max(largest, len(group))
            pairs += len(group) * (len(group) - 1) // 2
            clusters = _cluster_group(group)
            _CACHE[key] = (sig, clusters)
        out.extend(clusters)

    # Drop cache entries for sponsors no longer present in this snapshot.
    # pop(.., None): the cache is a per-process dict shared across gthread
    # workers, so another thread may have evicted the key already.
    live = set(groups)
    for key in list(_CACHE):
        if key not in live:
            _CACHE.pop(key, None)
    elapsed_ms = (time.monotonic() - started) * 1000
    # INFO only when the call recomputed or was slow; fast cached calls stay at DEBUG.
    level = logging.INFO if n_recomputed or elapsed_ms >= _SLOW_CALL_MS else logging.DEBUG
    logger.log(
        level,
        "merge suggestions: patterns=%d groups=%d cached=%d recomputed=%d "
        "largest_recomputed=%d pairs=%d elapsed_ms=%d",
        len(patterns), n_groups, n_cached, n_recomputed, largest, pairs, elapsed_ms,
    )
    return out
