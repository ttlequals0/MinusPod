"""Test harness: applies a catalog of entries through the same apply_entry and reconcile_absent path the sync engine uses."""
import hashlib
import json

from community_sync import ApplyContext, apply_entry, reconcile_absent


def apply_catalog(db, catalog, fetch_pattern=None):
    """Apply catalog['patterns'] under the sync guard and return the summary counts.

    An entry carries `data` (the body the fetch returns, hashed when no content_hash is given) or
    `content_hash` + `path` with a `fetch_pattern(path)` callable.
    """
    with db.community_sync_guard():
        ctx = ApplyContext.create(db)
        bodies = {}
        entries = []
        for entry in catalog['patterns']:
            if not isinstance(entry, dict):
                ctx.errors += 1
                continue
            cid, data = entry.get('community_id'), entry.get('data')
            content_hash, path = entry.get('content_hash'), entry.get('path')
            if not cid or (not data and not (content_hash and path)):
                ctx.errors += 1
                continue
            if data:
                content_hash = content_hash or hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
                path = path or f'{cid}.json'
                bodies[path] = data
            entries.append((cid, content_hash, path, entry.get('version', 1)))
        incoming = {e[0] for e in entries}
        existing = db.find_patterns_by_community_ids(list(incoming))
        for cid, content_hash, path, version in entries:
            fetch = fetch_pattern
            if path in bodies:
                fetch = lambda p: dict(bodies[p])  # noqa: E731
            apply_entry(db, ctx, cid, content_hash, path, version, fetch, existing=existing.get(cid))
        reconcile_absent(db, ctx, incoming, db.get_patterns_by_source('community', active_only=False))
        return ctx.summary()
