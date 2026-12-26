"""Test helpers for the stream_runs table and the per-chunk layout file."""
import json

import streaming_jit

_DEFAULT_COLUMNS = ('state', 'retired', 'no_resume', 'prior_status', 'error', 'declared_size', 'source_length',
                    'emitted_bytes', 'output_seconds', 'duration_seconds', 'ads_removed', 'ads_seconds',
                    'stream_format', 'idle_since', 'ended_at')


def seed_stream_run(db, slug, episode_id, state='streaming', **columns):
    """Insert or replace the stream_runs row of an episode; a dict stream_format is stored as JSON."""
    if isinstance(columns.get('stream_format'), dict):
        columns['stream_format'] = json.dumps(columns['stream_format'])
    for key in ('retired', 'no_resume'):
        if key in columns:
            columns[key] = int(columns[key])
    columns = {'podcast_id': db.get_podcast_row(slug)['id'], 'episode_id': episode_id, 'state': state, **columns}
    conn = db.get_connection()
    conn.execute(
        f"INSERT OR REPLACE INTO stream_runs ({', '.join(columns)}) "  # noqa: S608
        f"VALUES ({', '.join('?' for _ in columns)})", list(columns.values()))
    conn.commit()


def write_layout(storage, slug, episode_id, chunks=None, **extra):
    """Write the layout file (chunks and markers) next to the preview."""
    _, path = streaming_jit.stream_paths(storage, slug, episode_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    streaming_jit._write_manifest(path, {'chunks': chunks or [], **extra})
    return path


def stream_view(storage, db, slug, episode_id):
    """The stream row and layout file as one dict: state, done, error, declared_size, chunks, ad_markers and so on."""
    _, path = streaming_jit.stream_paths(storage, slug, episode_id)
    run = db.get_stream_run(slug, episode_id) or {}
    view = {**streaming_jit._read_manifest(path), **{key: run.get(key) for key in _DEFAULT_COLUMNS}}
    view['done'] = run.get('state') == 'done'
    return view


def set_stream_state(db, slug, episode_id, state, **columns):
    """Move an existing stream row to ``state`` (and set any other columns)."""
    columns = {'state': state, **columns}
    conn = db.get_connection()
    conn.execute(
        f"UPDATE stream_runs SET {', '.join(f'{key} = ?' for key in columns)} "  # noqa: S608
        "WHERE podcast_id = (SELECT id FROM podcasts WHERE slug = ?) AND episode_id = ?",
        [*columns.values(), slug, episode_id])
    conn.commit()


def decide(db, storage, slug, episode_id, *, relay=False, head=False):
    """What serve_decision says for the episode's stored rows."""
    episode = db.get_episode_stream_state(slug, episode_id)
    facts = streaming_jit.serve_facts(
        db, storage, slug, episode_id, db.get_podcast_by_slug(slug), episode, relay=relay, head=head)
    return streaming_jit.serve_decision(episode, db.get_stream_run(slug, episode_id), facts)
