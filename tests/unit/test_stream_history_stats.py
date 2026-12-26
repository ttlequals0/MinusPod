"""Stream preview rows stay in the history list but never count in totals."""


def _seed(db, slug='example-podcast', episode_id='a1b2c3d4e5f6'):
    db.create_podcast(slug, 'https://example.com/feed.xml', 'Example Podcast')
    db.upsert_episode(slug, episode_id, original_url='https://example.com/a.mp3',
                      title='Episode', status='processed',
                      original_duration=3600, new_duration=3300)
    return db.get_podcast_by_slug(slug)


def _record(db, podcast, status='completed', stats=None, ads=2, episode_id='a1b2c3d4e5f6', stream=False):
    return db.record_processing_history(
        podcast_id=podcast['id'], podcast_slug=podcast['slug'],
        podcast_title=podcast['title'], episode_id=episode_id,
        episode_title='Episode', status=status, ads_detected=ads,
        processing_duration_seconds=5.0, input_tokens=10, output_tokens=5,
        llm_cost=0.5, processing_stats=stats, is_stream=stream)


def _both(db):
    podcast = _seed(db)
    _record(db, podcast)
    _record(db, podcast, stats={'mode': 'stream', 'stream_seconds': 60.0}, ads=7, stream=True)
    return podcast


def test_stream_row_does_not_bump_reprocess_number(temp_db):
    podcast = _seed(temp_db)
    stream_id = _record(temp_db, podcast, stats={'mode': 'stream'}, stream=True)
    normal_id = _record(temp_db, podcast)
    rows = {r['id']: r for r in temp_db.get_episode_processing_runs(
        podcast['id'], 'a1b2c3d4e5f6')}
    assert rows[stream_id]['reprocess_number'] == 1
    assert rows[normal_id]['reprocess_number'] == 1


def test_history_list_and_export_include_the_stream_row(temp_db):
    _both(temp_db)
    entries, total = temp_db.get_processing_history()
    assert total == 2
    assert len(list(temp_db.iter_processing_history_rows())) == 2


def test_history_stats_count_only_the_normal_run(temp_db):
    _both(temp_db)
    stats = temp_db.get_processing_history_stats()
    assert stats['total_processed'] == 1
    assert stats['completed_count'] == 1
    assert stats['total_ads_detected'] == 2
    assert stats['reprocess_count'] == 0
    assert stats['total_llm_cost'] == 0.5


def test_failed_stream_row_is_not_a_failure_in_stats(temp_db):
    podcast = _seed(temp_db)
    _record(temp_db, podcast, status='failed', stats={'mode': 'stream'}, stream=True)
    stats = temp_db.get_processing_history_stats()
    assert stats['total_processed'] == 0
    assert stats['failed_count'] == 0


def test_dashboard_stats_count_the_normal_run_once(temp_db):
    _both(temp_db)
    stats = temp_db.get_dashboard_stats()
    assert stats['totalRuns'] == 1
    assert stats['totalAdsRemoved'] == 2
    assert stats['totalEpisodesProcessed'] == 1
    assert stats['totalTimeSavedSeconds'] == 300.0
    assert stats['totalLlmCost'] == 0.5


def test_episode_with_only_a_stream_row_is_not_processed(temp_db):
    podcast = _seed(temp_db)
    _record(temp_db, podcast, stats={'mode': 'stream'}, stream=True)
    stats = temp_db.get_dashboard_stats()
    assert stats['totalRuns'] == 0
    assert stats['totalEpisodesProcessed'] == 0
    assert temp_db.get_stats_by_podcast() == []


def test_stats_by_day_and_by_podcast_skip_the_stream_row(temp_db):
    _both(temp_db)
    assert sum(d['count'] for d in temp_db.get_stats_by_day()) == 1
    by_podcast = temp_db.get_stats_by_podcast()
    assert len(by_podcast) == 1
    assert by_podcast[0]['runCount'] == 1
    assert by_podcast[0]['totalAds'] == 2
    assert by_podcast[0]['episodeCount'] == 1


def test_latest_completed_and_token_increment_skip_the_stream_row(temp_db):
    podcast = _seed(temp_db)
    normal_id = _record(temp_db, podcast)
    _record(temp_db, podcast, stats={'mode': 'stream'}, ads=7, stream=True)
    assert temp_db.get_latest_completed_processing()['ads_detected'] == 2
    assert temp_db.increment_episode_token_usage(
        podcast['id'], 'a1b2c3d4e5f6', 100, 50, 1.0)
    rows = {r['id']: r for r in temp_db.get_episode_processing_runs(
        podcast['id'], 'a1b2c3d4e5f6')}
    assert rows[normal_id]['input_tokens'] == 110


def test_processing_runs_skip_the_stream_row(temp_db):
    _both(temp_db)
    runs = temp_db.get_processing_runs('2000-01-01T00:00:00Z', '2100-01-01T00:00:00Z', 50)
    assert len(runs) == 1
