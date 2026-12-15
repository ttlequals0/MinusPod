"""Build an older-schema database file for migration tests."""
import re
import sqlite3
from contextlib import contextmanager

from database.schema.tables import TABLE_DDL


def legacy_db_without_column(tmp_path, column_regex=None, slug='migration-feed', episode_ids=('ep-1',)):
    """Write a podcast.db whose episodes table lacks the column `column_regex` matches (full table when None); returns the path."""
    path = tmp_path / 'podcast.db'
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute(TABLE_DDL['podcasts'])
    episodes_ddl = TABLE_DDL['episodes']
    if column_regex:
        episodes_ddl = re.sub(column_regex, "\n", episodes_ddl)
        assert episodes_ddl != TABLE_DDL['episodes'], 'column_regex matched nothing'
    conn.execute(episodes_ddl)
    for table in ('episode_details', 'settings', 'stats'):
        conn.execute(TABLE_DDL[table])
    conn.execute("INSERT INTO podcasts (slug, source_url, title) VALUES (?, 'https://example.com/feed.xml', 'Feed')",
                 (slug,))
    for index, episode_id in enumerate(episode_ids, start=1):
        conn.execute(
            "INSERT INTO episodes (podcast_id, episode_id, original_url, status, title) "
            "VALUES (1, ?, ?, 'processed', ?)", (episode_id, f'https://example.com/{index}.mp3', f'Episode {index}'))
    conn.commit()
    conn.close()
    return path


@contextmanager
def open_database(path):
    """Open the Database singleton on a prepared file's directory; runs its migrations."""
    from database import Database

    Database._instance = None
    try:
        yield Database(data_dir=str(path.parent))
    finally:
        Database._instance = None
