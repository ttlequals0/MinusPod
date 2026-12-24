"""Shared tail of a hard episode delete and the local/one-offs feed rebuild."""

import logging

from api import get_status_service
import local_feed_builder
import recents_feed
from database.podcasts import is_oneoffs_feed, owns_episode_rows
from youtube.feed import rebuild_youtube_feed

logger = logging.getLogger('podcast.api')

# A live soft bulk delete holds its marks for seconds.
STALE_SOFT_MARK_SECONDS = 600


def rebuild_feed(slug, podcast=None):
    """Rebuild a local or one-offs feed's RSS, then the recents feed."""
    if is_oneoffs_feed(podcast):
        rebuild_youtube_feed(slug, podcast)
    else:
        local_feed_builder.rebuild_local_feed(slug, podcast=podcast)
    recents_feed.rebuild_recents_feed()


def finish_hard_delete(db, storage, podcast, slug, episode_ids) -> int:
    """Delete rows and files, drop display-queue entries, rebuild the feed, bust the feed cache."""
    deleted = db.delete_episode_rows(slug, episode_ids, storage)
    get_status_service().remove_queued_episodes(slug, episode_ids)
    rebuild_feed(slug, podcast=podcast)
    from main_app.feeds import invalidate_feed_cache
    invalidate_feed_cache()
    return deleted


def complete_requested_delete(db, storage, slug, episode_id) -> bool:
    """Finish a requested delete once the episode is idle; never raises."""
    try:
        podcast = db.get_podcast_by_slug(slug)
        if not owns_episode_rows(podcast) or not db.is_deletion_ready(slug, episode_id):
            return False
        finish_hard_delete(db, storage, podcast, slug, [episode_id])
        logger.info("[%s:%s] Completed the requested delete", slug, episode_id)
        return True
    except Exception:
        logger.exception("[%s:%s] Could not complete the requested delete", slug, episode_id)
        return False


def sweep_requested_deletes(db, storage, skip=lambda slug, episode_id: False) -> int:
    """Clear stale soft marks, then complete every requested delete whose episode is idle; skip() excludes live orphan threads."""
    try:
        cleared = db.clear_stale_soft_deletion_marks(STALE_SOFT_MARK_SECONDS)
        if cleared:
            logger.info("Cleared %d stale soft deletion mark(s)", cleared)
    except Exception:
        logger.exception("Could not clear stale soft deletion marks")
    done = 0
    for slug, episode_id in db.list_deletion_ready_episodes():
        if not skip(slug, episode_id) and complete_requested_delete(db, storage, slug, episode_id):
            done += 1
    return done
