"""The shows each profile follows, and how it listens to each: direct from the publisher or through MinusPod."""

from utils.sql import chunked
from utils.time import utc_now_iso

ROUTE_DIRECT = 'direct'
ROUTE_MINUSPOD = 'minuspod'
ROUTES = (ROUTE_DIRECT, ROUTE_MINUSPOD)


def _check_route(route: str) -> str:
    if route not in ROUTES:
        raise ValueError(f"route must be one of: {', '.join(ROUTES)}")
    return route


class FollowMixin:
    def follow_show(self, profile_id: int, podcast_id: int, route: str = ROUTE_MINUSPOD, *, conn=None) -> bool:
        """Follow a show; True when the follow is new, False when it already existed (its route is kept)."""
        _check_route(route)
        own_conn = conn is None
        conn = conn or self.get_connection()
        cursor = conn.execute(
            "INSERT OR IGNORE INTO profile_follows (profile_id, podcast_id, route, created_at) VALUES (?, ?, ?, ?)",
            (profile_id, podcast_id, route, utc_now_iso()))
        if own_conn:
            conn.commit()
        return cursor.rowcount > 0

    def unfollow_show(self, profile_id: int, podcast_id: int) -> bool:
        """Stop following a show; True when a follow was removed."""
        conn = self.get_connection()
        cursor = conn.execute(
            "DELETE FROM profile_follows WHERE profile_id = ? AND podcast_id = ?", (profile_id, podcast_id))
        conn.commit()
        return cursor.rowcount > 0

    def set_follow_route(self, profile_id: int, podcast_id: int, route: str) -> bool:
        """Change the route of an existing follow; False when the profile does not follow the show."""
        _check_route(route)
        conn = self.get_connection()
        cursor = conn.execute(
            "UPDATE profile_follows SET route = ? WHERE profile_id = ? AND podcast_id = ?",
            (route, profile_id, podcast_id))
        conn.commit()
        return cursor.rowcount > 0

    def is_following(self, profile_id: int, podcast_id: int) -> bool:
        return self.get_connection().execute(
            "SELECT 1 FROM profile_follows WHERE profile_id = ? AND podcast_id = ?",
            (profile_id, podcast_id)).fetchone() is not None

    def get_profile_follow(self, profile_id: int, podcast_id: int) -> dict | None:
        """The profile's follow of a show: podcast_id, route, created_at; None when it does not follow."""
        row = self.get_connection().execute(
            "SELECT podcast_id, route, created_at FROM profile_follows WHERE profile_id = ? AND podcast_id = ?",
            (profile_id, podcast_id)).fetchone()
        return dict(row) if row else None

    def get_followed_podcast_ids(self, profile_id: int) -> set[int]:
        """The ids of the feeds a profile follows."""
        return {r['podcast_id'] for r in self.get_connection().execute(
            "SELECT podcast_id FROM profile_follows WHERE profile_id = ?", (profile_id,))}

    def list_profile_follows(self, profile_id: int) -> list[dict]:
        """A profile's follows, oldest first: podcast_id, route, created_at."""
        rows = self.get_connection().execute(
            "SELECT podcast_id, route, created_at FROM profile_follows WHERE profile_id = ? "
            "ORDER BY created_at, podcast_id", (profile_id,))
        return [dict(r) for r in rows]

    def get_follower_counts(self, podcast_ids) -> dict[int, int]:
        """{podcast id: follower count} for every id asked, 0 for a show nobody follows; one query per 500 ids."""
        ids = list(dict.fromkeys(podcast_ids))
        counts = dict.fromkeys(ids, 0)
        for chunk in chunked(ids):
            rows = self.get_connection().execute(
                "SELECT podcast_id, COUNT(*) AS followers FROM profile_follows "  # noqa: S608
                f"WHERE podcast_id IN ({','.join('?' * len(chunk))}) GROUP BY podcast_id", chunk)
            counts.update({r['podcast_id']: r['followers'] for r in rows})
        return counts

    def get_unfollowed_podcast_ids(self) -> set[int]:
        """Ids of the feeds no profile follows."""
        rows = self.get_connection().execute(
            "SELECT id FROM podcasts p WHERE NOT EXISTS (SELECT 1 FROM profile_follows f WHERE f.podcast_id = p.id)")
        return {r['id'] for r in rows}

    def follow_new_feed(self, podcast_id: int, *, conn=None) -> bool:
        """Make the first profile follow a feed added outside the client API, through MinusPod."""
        profile_id = (conn or self.get_connection()).execute("SELECT MIN(id) FROM profiles").fetchone()[0]
        if profile_id is None:
            return False
        return self.follow_show(profile_id, podcast_id, ROUTE_MINUSPOD, conn=conn)
