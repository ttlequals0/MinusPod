"""Test helpers for the processing queue."""


def peek_next_queued(db):
    """The next pending queue row in dequeue order, without claiming it."""
    from database.queue import _ORDERED_BY

    cte, params = db._ordered_pending()
    row = db.get_connection().execute(
        f"""{cte}
           SELECT q.*, p.slug as podcast_slug, p.title as podcast_title
           FROM ordered o
           JOIN auto_process_queue q ON q.id = o.id
           JOIN podcasts p ON q.podcast_id = p.id
           ORDER BY {_ORDERED_BY}
           LIMIT 1""",  # noqa: S608
        params,
    ).fetchone()
    return dict(row) if row else None


def pool(max_episodes, enabled=False):
    """A WhisperPool reporting the given max_episodes."""
    from whisper_pool import WhisperPool

    state = {'enabled': enabled, 'backend': 'openai-api', 'max_requests': 4, 'max_episodes': max_episodes}
    return WhisperPool(lambda: dict(state))


def queue_episodes(db, slug, count):
    """Enqueue `count` episodes ep0.. on a feed."""
    for i in range(count):
        db.upsert_episode(slug, f'ep{i}', title=f'E{i}', original_url='https://example.com/e.mp3')
        db.upsert_episode_for_processing(slug, f'ep{i}', 'https://example.com/e.mp3', title=f'E{i}')


def start_dispatcher(monkeypatch, db, pool_factory, fake_wait, *, main_limit=99, idle_wait=0.05):
    """Start background_queue_processor on a thread with a fake start that takes a real lease.

    `fake_wait(queue_id, slug, episode_id, run_ids)` replaces the claim waiter and releases the lease.
    Returns (thread, stop_event, started), started being [(slug, episode_id, lane)].
    """
    import threading

    from config import LANE_MAIN
    from main_app import background
    from processing_queue import ProcessingQueue

    monkeypatch.setattr(background, 'get_pool', pool_factory)
    registry = ProcessingQueue()
    run_ids, started = {}, []

    def fake_start(slug, episode_id, *args, lane=None, **kwargs):
        lane = lane or LANE_MAIN
        run_id = registry.acquire(slug, episode_id, lane=lane, main_limit=main_limit)
        if not run_id:
            return False, 'queue_busy'
        run_ids[(slug, episode_id)] = run_id
        started.append((slug, episode_id, lane))
        return True, 'started'

    monkeypatch.setattr('main_app.processing.start_background_processing', fake_start)
    monkeypatch.setattr(background, '_wait_for_claimed_episode',
                        lambda queue_id, slug, episode_id: fake_wait(queue_id, slug, episode_id, run_ids))
    monkeypatch.setattr(background, 'IDLE_WAIT_SECONDS', idle_wait)
    stop = threading.Event()
    monkeypatch.setattr(background, 'shutdown_event', stop)
    thread = threading.Thread(target=background.background_queue_processor)
    thread.start()
    return thread, stop, started
