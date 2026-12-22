"""Unit tests for database operations."""
import pytest
import sys
import os
import json
import threading
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..', 'src'))

from tests.queue_helpers import peek_next_queued
from database import Database



class TestPodcastOperations:
    """Tests for podcast CRUD operations."""

    def test_create_podcast(self, temp_db):
        """Create and retrieve a podcast."""
        slug = 'my-test-podcast'
        source_url = 'https://example.com/feed.xml'
        title = 'My Test Podcast'

        podcast_id = temp_db.create_podcast(slug, source_url, title)

        assert podcast_id is not None
        assert podcast_id > 0

        podcast = temp_db.get_podcast_by_slug(slug)

        assert podcast is not None
        assert podcast['slug'] == slug
        assert podcast['source_url'] == source_url
        assert podcast['title'] == title

    def test_delete_podcast_removes_its_queue_rows(self, temp_db):
        """Deleting a podcast drops its queue rows and keeps other feeds' rows."""
        gone_id = temp_db.create_podcast('gone-feed', 'https://example.com/a.xml', 'Gone')
        kept_id = temp_db.create_podcast('kept-feed', 'https://example.com/b.xml', 'Kept')
        conn = temp_db.get_connection()
        for pid in (gone_id, kept_id):
            conn.execute(
                "INSERT INTO auto_process_queue (podcast_id, episode_id, original_url) "
                "VALUES (?, 'ep1', 'https://example.com/ep.mp3')", (pid,))
        conn.commit()

        assert temp_db.delete_podcast('gone-feed')

        rows = conn.execute("SELECT podcast_id FROM auto_process_queue").fetchall()
        assert [r[0] for r in rows] == [kept_id]

    def test_podcast_unique_slug(self, temp_db):
        """Duplicate slugs should raise an error."""
        slug = 'unique-podcast'
        source_url = 'https://example.com/feed1.xml'

        temp_db.create_podcast(slug, source_url, 'First Podcast')

        # Attempting to create another with same slug should fail
        with pytest.raises(Exception):
            temp_db.create_podcast(slug, 'https://example.com/feed2.xml', 'Second Podcast')

    def test_get_nonexistent_podcast(self, temp_db):
        """Getting a non-existent podcast should return None."""
        podcast = temp_db.get_podcast_by_slug('nonexistent-slug')

        assert podcast is None

    def test_cue_candidate_scan_state_machine(self, temp_db):
        pid = temp_db.create_podcast('scan-feed', 'http://x/sf.xml', 'SF')
        # First claim starts a scan; a second concurrent claim sees it running.
        assert temp_db.claim_cue_candidate_scan(pid, 'ep1', 900) == 'started'
        assert temp_db.claim_cue_candidate_scan(pid, 'ep1', 900) == 'scanning'
        # Result makes it readable; claim returns 'ready' and the row round-trips.
        temp_db.save_cue_candidate_scan_result(
            pid, 'ep1', [{'start': 1.0, 'end': 2.0, 'prominenceDb': 3.0, 'count': 4}])
        assert temp_db.claim_cue_candidate_scan(pid, 'ep1', 900) == 'ready'
        row = temp_db.get_cue_candidate_scan(pid, 'ep1')
        assert row['status'] == 'ready'
        assert json.loads(row['candidates_json'])[0]['count'] == 4
        # force reclaims a ready row for a fresh scan.
        assert temp_db.claim_cue_candidate_scan(pid, 'ep1', 900, force=True) == 'started'

    def test_cue_candidate_scan_error_and_staleness(self, temp_db):
        pid = temp_db.create_podcast('scan-feed2', 'http://x/sf2.xml', 'SF2')
        temp_db.claim_cue_candidate_scan(pid, 'ep2', 900)
        temp_db.save_cue_candidate_scan_error(pid, 'ep2', 'boom')
        # A fresh error is reported (so the UI can stop polling), not re-run.
        assert temp_db.claim_cue_candidate_scan(pid, 'ep2', 900) == 'error'
        # force reclaims the error for a retry.
        assert temp_db.claim_cue_candidate_scan(pid, 'ep2', 900, force=True) == 'started'
        # A scan older than the stale window is reclaimable without force.
        assert temp_db.claim_cue_candidate_scan(pid, 'ep2', 0) == 'started'

    def test_get_custom_network_overrides(self, temp_db):
        """Distinct non-empty network_id_override values across feeds."""
        temp_db.create_podcast('show-a', 'http://x/a.xml', 'A')
        temp_db.create_podcast('show-b', 'http://x/b.xml', 'B')
        temp_db.create_podcast('show-c', 'http://x/c.xml', 'C')
        temp_db.create_podcast('show-d', 'http://x/d.xml', 'D')
        # Two feeds share one custom network; one is blank; one has none.
        temp_db.update_podcast('show-a', network_id_override='Acme Audio')
        temp_db.update_podcast('show-b', network_id_override='Acme Audio')
        temp_db.update_podcast('show-c', network_id_override='   ')

        result = temp_db.get_custom_network_overrides()

        assert result == ['Acme Audio']

    def test_update_podcast(self, temp_db):
        """Update podcast fields."""
        slug = 'update-test'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Original Title')

        temp_db.update_podcast(slug, title='Updated Title', description='New description')

        podcast = temp_db.get_podcast_by_slug(slug)

        assert podcast['title'] == 'Updated Title'
        assert podcast['description'] == 'New description'

    def test_delete_podcast_cascade(self, temp_db):
        """Deleting podcast should cascade to episodes."""
        slug = 'delete-test'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Delete Me')

        # Add an episode
        temp_db.upsert_episode(slug, 'ep-001', original_url='https://example.com/ep.mp3')

        # Verify episode exists
        episode = temp_db.get_episode(slug, 'ep-001')
        assert episode is not None

        # Delete podcast
        result = temp_db.delete_podcast(slug)
        assert result is True

        # Podcast should be gone
        podcast = temp_db.get_podcast_by_slug(slug)
        assert podcast is None

        # Episode should also be gone (cascade)
        episode = temp_db.get_episode(slug, 'ep-001')
        assert episode is None

    def test_list_all_podcasts(self, temp_db):
        """List all podcasts."""
        temp_db.create_podcast('podcast-a', 'https://a.com/feed.xml', 'Podcast A')
        temp_db.create_podcast('podcast-b', 'https://b.com/feed.xml', 'Podcast B')

        podcasts = temp_db.get_all_podcasts()

        assert len(podcasts) >= 2
        slugs = [p['slug'] for p in podcasts]
        assert 'podcast-a' in slugs
        assert 'podcast-b' in slugs


class TestEpisodeOperations:
    """Tests for episode CRUD operations."""

    def test_upsert_episode_create(self, temp_db):
        """Create a new episode via upsert."""
        slug = 'episode-test'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test Podcast')

        episode_id = 'episode-001'
        db_id = temp_db.upsert_episode(
            slug,
            episode_id,
            original_url='https://example.com/episode.mp3',
            title='Test Episode',
            status='pending'
        )

        assert db_id is not None
        assert db_id > 0

        episode = temp_db.get_episode(slug, episode_id)

        assert episode is not None
        assert episode['episode_id'] == episode_id
        assert episode['title'] == 'Test Episode'
        assert episode['status'] == 'pending'

    def test_upsert_episode_update(self, temp_db):
        """Update existing episode via upsert."""
        slug = 'upsert-test'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Upsert Podcast')

        episode_id = 'ep-update'
        temp_db.upsert_episode(
            slug,
            episode_id,
            original_url='https://example.com/ep.mp3',
            title='Original Title',
            status='pending'
        )

        # Upsert again with updated values
        temp_db.upsert_episode(
            slug,
            episode_id,
            original_url='https://example.com/ep.mp3',
            title='Updated Title',
            status='processed'
        )

        episode = temp_db.get_episode(slug, episode_id)

        assert episode['title'] == 'Updated Title'
        assert episode['status'] == 'processed'

    def test_get_episodes_by_status(self, temp_db):
        """Get episodes filtered by status."""
        slug = 'status-test'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Status Test')

        temp_db.upsert_episode(slug, 'pending-ep', original_url='https://ex.com/1.mp3', status='pending')
        temp_db.upsert_episode(slug, 'processed-ep', original_url='https://ex.com/2.mp3', status='processed')
        temp_db.upsert_episode(slug, 'failed-ep', original_url='https://ex.com/3.mp3', status='failed')

        # get_episodes returns (episodes_list, total_count)
        pending, pending_count = temp_db.get_episodes(slug, status='pending')
        processed, processed_count = temp_db.get_episodes(slug, status='processed')

        pending_ids = [e['episode_id'] for e in pending]
        processed_ids = [e['episode_id'] for e in processed]

        assert 'pending-ep' in pending_ids
        assert 'processed-ep' in processed_ids
        assert 'failed-ep' not in pending_ids
        assert 'failed-ep' not in processed_ids


class TestAdPatternOperations:
    """Tests for ad pattern operations."""

    def test_create_ad_pattern(self, temp_db):
        """Create and retrieve ad pattern."""
        # BetterHelp is preloaded by the v2.4.0 migration; reuse it instead of
        # re-inserting (which would trip the UNIQUE constraint).
        sponsor = temp_db.get_known_sponsor_by_name('BetterHelp')
        sponsor_id = sponsor['id'] if sponsor else temp_db.create_known_sponsor(name='BetterHelp')
        pattern_id = temp_db.create_ad_pattern(
            scope='global',
            text_template='brought to you by {sponsor}',
            sponsor_id=sponsor_id
        )

        assert pattern_id is not None
        assert pattern_id > 0

    def test_null_pattern_category_reads_back_absent(self, temp_db):
        """Unset means the key is absent, matching markers; present-and-None
        defeats .get('category', default) consumers."""
        pattern_id = temp_db.create_ad_pattern(
            scope='global', text_template='no category here')
        assert 'category' not in temp_db.get_ad_pattern_by_id(pattern_id)

    def test_invalid_stored_pattern_category_reads_back_absent(self, temp_db):
        pattern_id = temp_db.create_ad_pattern(
            scope='global', text_template='bogus category here',
            category='advertisement')
        assert 'category' not in temp_db.get_ad_pattern_by_id(pattern_id)

    def test_known_pattern_category_survives_the_read(self, temp_db):
        pattern_id = temp_db.create_ad_pattern(
            scope='global', text_template='a self promo read',
            category='self_promo')
        assert temp_db.get_ad_pattern_by_id(pattern_id)['category'] == 'self_promo'

    def test_create_podcast_scoped_pattern(self, temp_db):
        """Create pattern scoped to a podcast."""
        slug = 'pattern-podcast'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Pattern Test')

        sponsor_id = temp_db.create_known_sponsor(name='CustomSponsor')
        pattern_id = temp_db.create_ad_pattern(
            scope='podcast',
            podcast_id=slug,
            text_template='This show is sponsored by {sponsor}',
            sponsor_id=sponsor_id
        )

        assert pattern_id is not None

    def test_list_ad_patterns(self, temp_db):
        """List all ad patterns."""
        a_id = temp_db.create_known_sponsor(name='SponsorA')
        b_id = temp_db.create_known_sponsor(name='SponsorB')
        temp_db.create_ad_pattern(scope='global', sponsor_id=a_id)
        temp_db.create_ad_pattern(scope='global', sponsor_id=b_id)

        patterns = temp_db.get_ad_patterns()

        assert len(patterns) >= 2


class TestPatternDuration:
    """Tests for update_pattern_duration and create_ad_pattern with duration."""

    @staticmethod
    def _get_duration_fields(db, pattern_id):
        """Fetch avg_duration and duration_samples for a pattern."""
        conn = db.get_connection()
        return conn.execute(
            "SELECT avg_duration, duration_samples FROM ad_patterns WHERE id = ?",
            (pattern_id,)
        ).fetchone()

    def test_update_pattern_duration_first_sample(self, temp_db):
        """First duration sample: NULL -> value, duration_samples 0 -> 1."""
        pattern_id = temp_db.create_ad_pattern(scope='global')

        row = self._get_duration_fields(temp_db, pattern_id)
        assert row['avg_duration'] is None
        assert row['duration_samples'] == 0

        temp_db.update_pattern_duration(pattern_id, 60.0)

        row = self._get_duration_fields(temp_db, pattern_id)
        assert abs(row['avg_duration'] - 60.0) < 0.001
        assert row['duration_samples'] == 1

    def test_update_pattern_duration_running_average(self, temp_db):
        """Subsequent samples update as running average."""
        pattern_id = temp_db.create_ad_pattern(scope='global')

        temp_db.update_pattern_duration(pattern_id, 60.0)
        temp_db.update_pattern_duration(pattern_id, 80.0)

        row = self._get_duration_fields(temp_db, pattern_id)
        # Running average: (60*1 + 80) / 2 = 70
        assert abs(row['avg_duration'] - 70.0) < 0.001
        assert row['duration_samples'] == 2

    def test_update_pattern_duration_increments_samples(self, temp_db):
        """duration_samples increments with each update."""
        pattern_id = temp_db.create_ad_pattern(scope='global')

        for _ in range(5):
            temp_db.update_pattern_duration(pattern_id, 60.0)

        row = self._get_duration_fields(temp_db, pattern_id)
        assert row['duration_samples'] == 5

    def test_create_ad_pattern_with_duration(self, temp_db):
        """Creating a pattern with duration sets avg_duration and duration_samples=1."""
        pattern_id = temp_db.create_ad_pattern(
            scope='global', duration=45.5
        )

        row = self._get_duration_fields(temp_db, pattern_id)
        assert abs(row['avg_duration'] - 45.5) < 0.001
        assert row['duration_samples'] == 1

    def test_create_ad_pattern_without_duration(self, temp_db):
        """Creating a pattern without duration leaves avg_duration NULL, samples=0."""
        pattern_id = temp_db.create_ad_pattern(scope='global')

        row = self._get_duration_fields(temp_db, pattern_id)
        assert row['avg_duration'] is None
        assert row['duration_samples'] == 0


class TestSettingsOperations:
    """Tests for settings operations."""

    def test_get_default_settings(self, temp_db):
        """Get default settings."""
        settings = temp_db.get_all_settings()

        assert settings is not None
        # Should have some default settings
        assert 'retention_days' in settings or len(settings) >= 0

    def test_update_setting(self, temp_db):
        """Update a setting value."""
        temp_db.set_setting('test_key', 'test_value')

        settings = temp_db.get_all_settings()

        # Settings are returned as dicts with 'value' and 'is_default' keys
        assert 'test_key' in settings
        assert settings['test_key']['value'] == 'test_value'

    def test_update_existing_setting(self, temp_db):
        """Update an existing setting."""
        temp_db.set_setting('my_setting', 'initial')
        temp_db.set_setting('my_setting', 'updated')

        settings = temp_db.get_all_settings()

        assert 'my_setting' in settings
        assert settings['my_setting']['value'] == 'updated'


class TestDeleteConflictingCorrections:
    """Tests for delete_conflicting_corrections()."""

    @pytest.fixture
    def podcast_id(self, temp_db):
        return temp_db.create_podcast(
            'correction-test', 'https://example.com/correction.xml', 'Correction Test'
        )

    def test_confirm_deletes_false_positive(self, temp_db, podcast_id):
        """Confirming an ad should delete a prior false_positive for the same segment."""
        episode_id = 'ep-conflict-001'

        # Create a false_positive correction
        temp_db.create_pattern_correction(
            correction_type='false_positive',
            episode_id=episode_id,
            podcast_id=podcast_id,
            original_bounds={'start': 100.0, 'end': 200.0}
        )

        # Verify it exists
        corrections = temp_db.get_episode_corrections(podcast_id, episode_id)
        assert len(corrections) == 1
        assert corrections[0]['correction_type'] == 'false_positive'

        # Delete conflicting corrections when confirming the same segment
        deleted = temp_db.delete_conflicting_corrections(
            podcast_id, episode_id, 'confirm', 100.0, 200.0
        )
        assert deleted == 1

        # Verify the false_positive was removed
        corrections = temp_db.get_episode_corrections(podcast_id, episode_id)
        assert len(corrections) == 0

    def test_false_positive_deletes_confirm(self, temp_db, podcast_id):
        """Rejecting an ad should delete a prior confirm for the same segment."""
        episode_id = 'ep-conflict-002'

        # Create a confirm correction
        temp_db.create_pattern_correction(
            correction_type='confirm',
            episode_id=episode_id,
            podcast_id=podcast_id,
            original_bounds={'start': 300.0, 'end': 400.0}
        )

        # Delete conflicting corrections when marking as false positive
        deleted = temp_db.delete_conflicting_corrections(
            podcast_id, episode_id, 'false_positive', 300.0, 400.0
        )
        assert deleted == 1

        corrections = temp_db.get_episode_corrections(podcast_id, episode_id)
        assert len(corrections) == 0

    def test_adjustment_keeps_rejection_extending_past_asserted_span(self, temp_db, podcast_id):
        """A rejection mostly outside the asserted-ad span survives: the
        conflict check requires mutual coverage, not one-directional."""
        episode_id = 'ep-conflict-partial-fp'
        temp_db.create_pattern_correction(
            correction_type='false_positive',
            episode_id=episode_id,
            podcast_id=podcast_id,
            original_bounds={'start': 100.0, 'end': 160.0},
        )

        # User asserts 90.0-125.0 is ad: only 25s of the 60s rejection.
        deleted = temp_db.delete_conflicting_corrections(
            podcast_id, episode_id, 'boundary_adjustment', 90.0, 125.0)

        assert deleted == 0
        assert len(temp_db.get_episode_corrections(podcast_id, episode_id)) == 1

    def test_boundary_adjustment_deletes_false_positive(self, temp_db, podcast_id):
        """A newer boundary edit supersedes an earlier rejection."""
        episode_id = 'ep-conflict-adjustment'
        temp_db.create_pattern_correction(
            correction_type='false_positive',
            episode_id=episode_id,
            podcast_id=podcast_id,
            original_bounds={'start': 100.0, 'end': 200.0},
        )

        deleted = temp_db.delete_conflicting_corrections(
            podcast_id, episode_id, 'boundary_adjustment', 100.0, 200.0)

        assert deleted == 1
        assert temp_db.get_episode_corrections(podcast_id, episode_id) == []

    def test_no_conflict_with_non_overlapping_bounds(self, temp_db, podcast_id):
        """Non-overlapping corrections should not be deleted."""
        episode_id = 'ep-conflict-003'

        temp_db.create_pattern_correction(
            correction_type='false_positive',
            episode_id=episode_id,
            podcast_id=podcast_id,
            original_bounds={'start': 100.0, 'end': 200.0}
        )

        # Confirm a completely different segment
        deleted = temp_db.delete_conflicting_corrections(
            podcast_id, episode_id, 'confirm', 500.0, 600.0
        )
        assert deleted == 0

        # Original correction should still exist
        corrections = temp_db.get_episode_corrections(podcast_id, episode_id)
        assert len(corrections) == 1

    def test_partial_overlap_above_threshold(self, temp_db, podcast_id):
        """Segments overlapping >= 50% should be considered conflicting."""
        episode_id = 'ep-conflict-004'

        # Segment: 100-200 (100s duration)
        temp_db.create_pattern_correction(
            correction_type='false_positive',
            episode_id=episode_id,
            podcast_id=podcast_id,
            original_bounds={'start': 100.0, 'end': 200.0}
        )

        # New segment: 90-200 (110s duration, overlap=100s, 100/110=91%)
        deleted = temp_db.delete_conflicting_corrections(
            podcast_id, episode_id, 'confirm', 90.0, 200.0
        )
        assert deleted == 1

    def test_partial_overlap_below_threshold(self, temp_db, podcast_id):
        """Segments overlapping < 50% should not be considered conflicting."""
        episode_id = 'ep-conflict-005'

        # Segment: 100-200
        temp_db.create_pattern_correction(
            correction_type='false_positive',
            episode_id=episode_id,
            podcast_id=podcast_id,
            original_bounds={'start': 100.0, 'end': 200.0}
        )

        # New segment: 150-400 (250s duration, overlap=50s, 50/250=20%)
        deleted = temp_db.delete_conflicting_corrections(
            podcast_id, episode_id, 'confirm', 150.0, 400.0
        )
        assert deleted == 0

        corrections = temp_db.get_episode_corrections(podcast_id, episode_id)
        assert len(corrections) == 1

    def test_adjust_does_not_delete_anything(self, temp_db, podcast_id):
        """Adjust corrections should not conflict with either type."""
        episode_id = 'ep-conflict-006'

        temp_db.create_pattern_correction(
            correction_type='false_positive',
            episode_id=episode_id,
            podcast_id=podcast_id,
            original_bounds={'start': 100.0, 'end': 200.0}
        )
        temp_db.create_pattern_correction(
            correction_type='confirm',
            episode_id=episode_id,
            podcast_id=podcast_id,
            original_bounds={'start': 100.0, 'end': 200.0}
        )

        deleted = temp_db.delete_conflicting_corrections(
            podcast_id, episode_id, 'adjust', 100.0, 200.0
        )
        assert deleted == 0

        corrections = temp_db.get_episode_corrections(podcast_id, episode_id)
        assert len(corrections) == 2

    def test_only_deletes_for_matching_episode(self, temp_db, podcast_id):
        """Should not delete corrections from a different episode."""
        ep1 = 'ep-conflict-007a'
        ep2 = 'ep-conflict-007b'

        temp_db.create_pattern_correction(
            correction_type='false_positive',
            episode_id=ep1,
            podcast_id=podcast_id,
            original_bounds={'start': 100.0, 'end': 200.0}
        )

        # Delete for a different episode
        deleted = temp_db.delete_conflicting_corrections(
            podcast_id, ep2, 'confirm', 100.0, 200.0
        )
        assert deleted == 0

        corrections = temp_db.get_episode_corrections(podcast_id, ep1)
        assert len(corrections) == 1


class TestDatabaseSingleton:
    """Tests for database singleton pattern."""

    def test_singleton_reset(self, temp_dir):
        """Verify singleton can be reset for testing."""
        from database import Database

        # Reset singleton
        Database._instance = None

        db1 = Database(data_dir=temp_dir)
        db2 = Database(data_dir=temp_dir)

        # Should be same instance
        assert db1 is db2

        # Reset and create new
        Database._instance = None
        db3 = Database(data_dir=temp_dir)

        # Should be different instance after reset
        assert db1 is not db3

        # Clean up
        Database._instance = None

    def test_isolated_fixture_does_not_publish_during_initialization(
            self, temp_dir, tmp_path, monkeypatch, request):
        previous = Database._instance
        if previous is None:
            previous = object.__new__(Database)
            previous._initialized = False
            Database.__init__(previous, data_dir=str(tmp_path / 'previous'))
            monkeypatch.setattr(Database, '_instance', previous)
        observed = []
        original_init = Database.__init__

        def init_with_interleaving(instance, data_dir=None):
            if threading.current_thread() is not threading.main_thread():
                observed.append(instance)
                return
            if data_dir == temp_dir:
                worker = threading.Thread(target=Database)
                worker.start()
                worker.join(timeout=1)
                assert not worker.is_alive()
            original_init(instance, data_dir)

        monkeypatch.setattr(Database, '__init__', init_with_interleaving)
        db = request.getfixturevalue('temp_db')

        assert observed == [previous]
        assert db.data_dir == Path(temp_dir)
        assert Database._instance is db


class TestResetFailedQueueItems:
    """Tests for reset_failed_queue_items() auto-retry logic."""

    def _setup_podcast_and_episode(self, db, slug, episode_id, episode_status='failed', retry_count=0):
        """Helper: create a podcast + episode and return podcast_id."""
        db.create_podcast(slug, f'https://example.com/{slug}.xml', slug)
        db.upsert_episode(slug, episode_id,
                          original_url=f'https://example.com/{episode_id}.mp3',
                          status=episode_status,
                          retry_count=retry_count)
        podcast = db.get_podcast_by_slug(slug)
        return podcast['id']

    def _queue_item(self, db, podcast_id, episode_id, status='failed', attempts=1, minutes_ago=10):
        """Helper: insert a queue item with a backdated updated_at."""
        conn = db.get_connection()
        conn.execute(
            """INSERT INTO auto_process_queue
               (podcast_id, episode_id, original_url, title, status, attempts, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, datetime('now', ?))""",
            (podcast_id, episode_id, f'https://example.com/{episode_id}.mp3',
             'Test', status, attempts, f'-{minutes_ago} minutes')
        )
        conn.commit()

    def test_claim_next_marks_processing_and_is_exclusive(self, temp_db):
        """claim_next_queued_episode atomically claims each pending row once."""
        pid = self._setup_podcast_and_episode(temp_db, 'cpod', 'cep1', 'pending')
        temp_db.upsert_episode('cpod', 'cep2',
                               original_url='https://example.com/cep2.mp3', status='pending')
        self._queue_item(temp_db, pid, 'cep1', status='pending')
        self._queue_item(temp_db, pid, 'cep2', status='pending')

        first = temp_db.claim_next_queued_episode()
        second = temp_db.claim_next_queued_episode()
        third = temp_db.claim_next_queued_episode()

        assert first is not None and second is not None
        assert first['status'] == 'processing' and second['status'] == 'processing'
        assert {first['episode_id'], second['episode_id']} == {'cep1', 'cep2'}
        # Both claimed, nothing pending left.
        assert third is None
        assert peek_next_queued(temp_db) is None

    def test_resets_eligible_transient_failure(self, temp_db):
        """Failed queue items with transient episode failure should be reset to pending."""
        pid = self._setup_podcast_and_episode(temp_db, 'pod1', 'ep1', 'failed', retry_count=0)
        self._queue_item(temp_db, pid, 'ep1', status='failed', attempts=1, minutes_ago=10)

        count = temp_db.reset_failed_queue_items(max_retries=3)

        assert count == 1
        queued = peek_next_queued(temp_db)
        assert queued is not None
        assert queued['episode_id'] == 'ep1'

    def test_skips_permanently_failed_episode(self, temp_db):
        """Queue items for permanently_failed episodes should NOT be reset."""
        pid = self._setup_podcast_and_episode(temp_db, 'pod2', 'ep2', 'permanently_failed', retry_count=3)
        self._queue_item(temp_db, pid, 'ep2', status='failed', attempts=1, minutes_ago=10)

        count = temp_db.reset_failed_queue_items(max_retries=3)

        assert count == 0
        queued = peek_next_queued(temp_db)
        assert queued is None

    def test_respects_retry_limit(self, temp_db):
        """Queue items where episode retry_count >= max_retries should NOT be reset."""
        pid = self._setup_podcast_and_episode(temp_db, 'pod3', 'ep3', 'failed', retry_count=3)
        self._queue_item(temp_db, pid, 'ep3', status='failed', attempts=3, minutes_ago=60)

        count = temp_db.reset_failed_queue_items(max_retries=3)

        assert count == 0

    def test_backoff_attempt1_requires_5_minutes(self, temp_db):
        """Attempt 1 should require 5 minutes of backoff before retry."""
        pid = self._setup_podcast_and_episode(temp_db, 'pod4', 'ep4', 'failed', retry_count=0)

        # 3 minutes ago - too soon for 5-minute backoff
        self._queue_item(temp_db, pid, 'ep4', status='failed', attempts=1, minutes_ago=3)
        count = temp_db.reset_failed_queue_items(max_retries=3)
        assert count == 0

        # Update to 6 minutes ago - should now be eligible
        conn = temp_db.get_connection()
        conn.execute(
            "UPDATE auto_process_queue SET updated_at = datetime('now', '-6 minutes') WHERE episode_id = 'ep4'"
        )
        conn.commit()
        count = temp_db.reset_failed_queue_items(max_retries=3)
        assert count == 1

    def test_backoff_attempt2_requires_15_minutes(self, temp_db):
        """Attempt 2 should require 15 minutes of backoff."""
        pid = self._setup_podcast_and_episode(temp_db, 'pod5', 'ep5', 'failed', retry_count=1)

        # 10 minutes ago - too soon for 15-minute backoff
        self._queue_item(temp_db, pid, 'ep5', status='failed', attempts=2, minutes_ago=10)
        count = temp_db.reset_failed_queue_items(max_retries=3)
        assert count == 0

        # 20 minutes ago - should be eligible
        conn = temp_db.get_connection()
        conn.execute(
            "UPDATE auto_process_queue SET updated_at = datetime('now', '-20 minutes') WHERE episode_id = 'ep5'"
        )
        conn.commit()
        count = temp_db.reset_failed_queue_items(max_retries=3)
        assert count == 1

    def test_backoff_attempt3_requires_30_minutes(self, temp_db):
        """Attempt 3 should require 30 minutes of backoff (2.0.5 ladder)."""
        pid = self._setup_podcast_and_episode(temp_db, 'pod6', 'ep6', 'failed', retry_count=2)

        # 20 minutes ago - too soon for 30-minute backoff
        self._queue_item(temp_db, pid, 'ep6', status='failed', attempts=3, minutes_ago=20)
        count = temp_db.reset_failed_queue_items(max_retries=4)
        assert count == 0

        # 35 minutes ago - should be eligible
        conn = temp_db.get_connection()
        conn.execute(
            "UPDATE auto_process_queue SET updated_at = datetime('now', '-35 minutes') WHERE episode_id = 'ep6'"
        )
        conn.commit()
        count = temp_db.reset_failed_queue_items(max_retries=4)
        assert count == 1

    def test_backoff_attempt4_requires_60_minutes(self, temp_db):
        """Attempt 4+ should require 60 minutes of backoff (2.0.5 ladder final step)."""
        pid = self._setup_podcast_and_episode(temp_db, 'pod6b', 'ep6b', 'failed', retry_count=3)

        # 45 minutes ago - too soon for 60-minute backoff
        self._queue_item(temp_db, pid, 'ep6b', status='failed', attempts=4, minutes_ago=45)
        count = temp_db.reset_failed_queue_items(max_retries=4)
        assert count == 0

        # 65 minutes ago - should be eligible
        conn = temp_db.get_connection()
        conn.execute(
            "UPDATE auto_process_queue SET updated_at = datetime('now', '-65 minutes') WHERE episode_id = 'ep6b'"
        )
        conn.commit()
        count = temp_db.reset_failed_queue_items(max_retries=4)
        assert count == 1

    def test_no_eligible_retries_after_max_attempts(self, temp_db):
        """After 4 retries (retry_count=4), episode is no longer eligible for auto-retry."""
        pid = self._setup_podcast_and_episode(temp_db, 'pod6c', 'ep6c', 'failed', retry_count=4)
        # Long enough past the 60-minute window that the backoff clause passes.
        self._queue_item(temp_db, pid, 'ep6c', status='failed', attempts=5, minutes_ago=120)
        count = temp_db.reset_failed_queue_items(max_retries=4)
        assert count == 0

    def test_skips_old_failed_items(self, temp_db):
        """Failed queue items older than max_age_hours should NOT be retried."""
        pid = self._setup_podcast_and_episode(temp_db, 'pod8', 'ep8', 'failed', retry_count=1)
        # Failed 72 hours ago - well past the 48-hour default
        conn = temp_db.get_connection()
        conn.execute(
            """INSERT INTO auto_process_queue
               (podcast_id, episode_id, original_url, title, status, attempts, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, datetime('now', '-72 hours'))""",
            (pid, 'ep8', 'https://example.com/ep8.mp3', 'Test', 'failed', 1)
        )
        conn.commit()

        count = temp_db.reset_failed_queue_items(max_retries=3, max_age_hours=48)

        assert count == 0

    def test_skips_already_processed_episode(self, temp_db):
        """If episode was already processed (e.g., by client retry), skip it."""
        pid = self._setup_podcast_and_episode(temp_db, 'pod7', 'ep7', 'processed', retry_count=1)
        self._queue_item(temp_db, pid, 'ep7', status='failed', attempts=1, minutes_ago=10)

        count = temp_db.reset_failed_queue_items(max_retries=3)

        assert count == 0


def _book_usage(temp_db, model_id, input_tokens, output_tokens):
    """One billable ledger attempt, the only production counter writer."""
    attempt_id = temp_db.begin_llm_attempt(
        run_id='run-usage', podcast_id=None, episode_id=None, phase_key='detection',
        invoking_pass=1, provider_key='anthropic', configured_model=model_id)
    return temp_db.finalize_llm_attempt(
        attempt_id, state='success', input_tokens=input_tokens,
        output_tokens=output_tokens)


class TestClearExpiredFailedQueueItems:
    """Failed rows past the retry window are purged; everything else is kept."""

    def _row(self, db, pid, episode_id, status, hours_ago):
        conn = db.get_connection()
        conn.execute(
            """INSERT INTO auto_process_queue
               (podcast_id, episode_id, original_url, title, status, attempts, updated_at)
               VALUES (?, ?, ?, 'Test', ?, 1, strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?))""",
            (pid, episode_id, f'https://example.com/{episode_id}.mp3', status, f'-{hours_ago} hours'),
        )
        conn.commit()

    def _setup(self, db, episode_status='failed'):
        db.create_podcast('pod', 'https://example.com/pod.xml', 'pod')
        db.upsert_episode('pod', 'ep', original_url='https://example.com/ep.mp3',
                          status=episode_status, retry_count=0, error_message='boom')
        return db.get_podcast_by_slug('pod')['id']

    def _statuses(self, db):
        rows = db.get_connection().execute(
            'SELECT episode_id, status FROM auto_process_queue').fetchall()
        return {r['episode_id']: r['status'] for r in rows}

    def test_deletes_only_expired_failed_rows(self, temp_db):
        pid = self._setup(temp_db)
        self._row(temp_db, pid, 'old-failed', 'failed', 72)
        self._row(temp_db, pid, 'new-failed', 'failed', 47)
        self._row(temp_db, pid, 'old-pending', 'pending', 72)
        self._row(temp_db, pid, 'old-processing', 'processing', 72)
        self._row(temp_db, pid, 'old-completed', 'completed', 72)

        assert temp_db.clear_expired_failed_queue_items() == 1

        assert self._statuses(temp_db) == {
            'new-failed': 'failed', 'old-pending': 'pending',
            'old-processing': 'processing', 'old-completed': 'completed',
        }

    def test_row_inside_window_is_still_retried_and_not_deleted(self, temp_db):
        pid = self._setup(temp_db)
        self._row(temp_db, pid, 'ep', 'failed', 47)

        assert temp_db.clear_expired_failed_queue_items() == 0
        assert temp_db.reset_failed_queue_items(max_retries=4) == 1
        assert self._statuses(temp_db) == {'ep': 'pending'}

    def test_row_past_window_is_not_retried(self, temp_db):
        pid = self._setup(temp_db)
        self._row(temp_db, pid, 'ep', 'failed', 49)

        assert temp_db.reset_failed_queue_items(max_retries=4) == 0
        assert temp_db.clear_expired_failed_queue_items() == 1

    def test_episode_row_is_untouched(self, temp_db):
        pid = self._setup(temp_db, 'permanently_failed')
        self._row(temp_db, pid, 'ep', 'failed', 72)

        temp_db.clear_expired_failed_queue_items()

        episode = temp_db.get_episode('pod', 'ep')
        assert episode['status'] == 'permanently_failed'
        assert episode['error_message'] == 'boom'

    def test_failed_count_drops_and_completed_purge_unchanged(self, temp_db):
        pid = self._setup(temp_db)
        self._row(temp_db, pid, 'old-failed', 'failed', 72)
        self._row(temp_db, pid, 'new-failed', 'failed', 1)
        self._row(temp_db, pid, 'old-completed', 'completed', 30)
        self._row(temp_db, pid, 'new-completed', 'completed', 1)
        assert temp_db.get_queue_status()['failed'] == 2

        temp_db.clear_expired_failed_queue_items()
        assert temp_db.get_queue_status()['failed'] == 1

        assert temp_db.clear_completed_queue_items(older_than_hours=24) == 1
        assert self._statuses(temp_db) == {'new-failed': 'failed', 'new-completed': 'completed'}


class TestTokenUsage:
    """Tests for LLM token usage tracking and cost calculation."""

    def test_finalized_attempt_creates_entry(self, temp_db):
        """Single call creates per-model row and global stats."""
        _book_usage(temp_db, 'claude-haiku-4-5-20251001', 1000, 500)

        summary = temp_db.get_token_usage_summary()
        assert summary['totalInputTokens'] == 1000
        assert summary['totalOutputTokens'] == 500
        assert summary['totalCost'] > 0
        assert len(summary['models']) == 1
        assert summary['models'][0]['modelId'] == 'claude-haiku-4-5-20251001'
        assert summary['models'][0]['callCount'] == 1

    def test_finalized_attempts_accumulate(self, temp_db):
        """Multiple calls for the same model increment correctly."""
        _book_usage(temp_db, 'claude-haiku-4-5-20251001', 1000, 500)
        _book_usage(temp_db, 'claude-haiku-4-5-20251001', 2000, 1000)

        summary = temp_db.get_token_usage_summary()
        assert summary['totalInputTokens'] == 3000
        assert summary['totalOutputTokens'] == 1500
        assert len(summary['models']) == 1
        assert summary['models'][0]['callCount'] == 2
        assert summary['models'][0]['totalInputTokens'] == 3000

    def test_finalized_attempts_keep_models_separate(self, temp_db):
        """Per-model isolation works, global totals sum correctly."""
        _book_usage(temp_db, 'claude-haiku-4-5-20251001', 1000, 500)
        _book_usage(temp_db, 'claude-sonnet-4-20250514', 2000, 1000)

        summary = temp_db.get_token_usage_summary()
        assert summary['totalInputTokens'] == 3000
        assert summary['totalOutputTokens'] == 1500
        assert len(summary['models']) == 2

    def test_resolve_rate_exact_match(self, temp_db):
        """Rates come from the catalog row for a known model."""
        conn = temp_db.get_connection()
        rate = temp_db._resolve_model_rate(conn, 'claude-haiku-4-5-20251001')
        assert rate[:2] == (1.0, 5.0)

    def test_resolve_rate_returns_cache_read_rate_when_catalog_has_one(self, temp_db):
        temp_db.upsert_fetched_pricing([{
            'match_key': 'cachedmodel', 'raw_model_id': 'cached-model',
            'display_name': 'cached-model', 'input_cost_per_mtok': 2.0,
            'output_cost_per_mtok': 8.0, 'cache_read_cost_per_mtok': 0.5,
        }], source='litellm')
        conn = temp_db.get_connection()
        rate = temp_db._resolve_model_rate(conn, 'cached-model')
        assert rate[:3] == (2.0, 8.0, 0.5)

    def test_resolve_rate_negative_catalog_cache_rate_resolves_to_none(self, temp_db):
        temp_db.upsert_fetched_pricing([{
            'match_key': 'negcache', 'raw_model_id': 'neg-cache',
            'display_name': 'neg-cache', 'input_cost_per_mtok': 2.0,
            'output_cost_per_mtok': 8.0, 'cache_read_cost_per_mtok': 0.5,
        }], source='litellm')
        conn = temp_db.get_connection()
        conn.execute("UPDATE model_pricing SET cache_read_cost_per_mtok = -1 WHERE match_key = 'negcache'")
        conn.commit()
        assert temp_db._resolve_model_rate(conn, 'neg-cache').cache_read_per_mtok is None

    def test_resolve_rate_cache_rate_is_none_when_unknown(self, temp_db):
        conn = temp_db.get_connection()
        assert temp_db._resolve_model_rate(conn, 'claude-haiku-4-5-20251001')[2] is None

    def test_override_cache_rate_is_optional(self, temp_db):
        temp_db.merge_model_pricing_overrides({
            'legacy-override': {'inputCostPerMtok': 1.0, 'outputCostPerMtok': 2.0},
            'cached-override': {'inputCostPerMtok': 1.0, 'outputCostPerMtok': 2.0,
                                'cacheReadCostPerMtok': 0.1},
            'bad-override': {'inputCostPerMtok': 1.0, 'outputCostPerMtok': 2.0,
                             'cacheReadCostPerMtok': -1},
        })
        conn = temp_db.get_connection()
        assert temp_db._resolve_model_rate(conn, 'legacy-override') == (1.0, 2.0, None, 'override')
        assert temp_db._resolve_model_rate(conn, 'cached-override') == (1.0, 2.0, 0.1, 'override')
        assert temp_db._resolve_model_rate(conn, 'bad-override') == (1.0, 2.0, None, 'override')

    def test_resolve_rate_prefix_match_close_length(self, temp_db):
        """Prefix match works when stored key covers >= 80% of lookup key length."""
        conn = temp_db.get_connection()
        # 'claudehaiku45x' (14 chars) vs stored 'claudehaiku45' (13 chars): 13 >= 14*0.8=11.2 -> match
        rate = temp_db._resolve_model_rate(conn, 'claude-haiku-4-5x', match_key='claudehaiku45x')
        assert rate[:2] == (1.0, 5.0)

    def test_resolve_rate_prefix_match_rejected_short_key(self, temp_db):
        """Prefix match rejects when stored key is much shorter than lookup key."""
        conn = temp_db.get_connection()
        # 'claudehaiku4520251001extra' (24 chars) vs stored 'claudehaiku45' (13 chars): 13 < 24*0.8 -> no match
        assert temp_db._resolve_model_rate(
            conn, 'claude-haiku-4-5-20251001-extra') is None

    def test_resolve_rate_unknown_model(self, temp_db):
        """Unknown model resolves no rate, so the call books as unknown cost."""
        conn = temp_db.get_connection()
        assert temp_db._resolve_model_rate(conn, 'unknown-model-xyz') is None

    def test_get_token_usage_summary_empty(self, temp_db):
        """Empty database returns zero totals."""
        summary = temp_db.get_token_usage_summary()
        assert summary['totalInputTokens'] == 0
        assert summary['totalOutputTokens'] == 0
        assert summary['totalCost'] == 0
        assert summary['models'] == []

    def test_get_token_usage_summary_with_data(self, temp_db):
        """Summary returns correct structure and values."""
        _book_usage(temp_db, 'claude-haiku-4-5-20251001', 100_000, 50_000)

        summary = temp_db.get_token_usage_summary()
        assert summary['totalInputTokens'] == 100_000
        assert summary['totalOutputTokens'] == 50_000
        assert summary['totalCost'] > 0

        model = summary['models'][0]
        assert model['modelId'] == 'claude-haiku-4-5-20251001'
        assert model['displayName'] == 'Claude Haiku 4.5'
        assert model['totalInputTokens'] == 100_000
        assert model['totalOutputTokens'] == 50_000
        assert model['callCount'] == 1
        assert model['inputCostPerMtok'] == 1.0
        assert model['outputCostPerMtok'] == 5.0

    def test_opus48_rate_is_exact_match_not_prefix(self, temp_db):
        """Opus 4.8 resolves to its own 5/25 pricing, not Opus 4.0 (15/75) via prefix."""
        conn = temp_db.get_connection()
        # claudeopus48 seeded from DEFAULT_MODEL_PRICING at 5/25; claudeopus4 is 15/75.
        assert temp_db._resolve_model_rate(conn, 'claude-opus-4-8')[:2] == (5.0, 25.0)

    def test_prefix_match_refused_when_next_char_is_digit(self, temp_db):
        """A version-crossing prefix (next char a digit) is refused -> no rate."""
        conn = temp_db.get_connection()
        # Row 'claudeopus4' (15/75) exists; remove the exact 'claudeopus48' row so
        # only the prefix candidate remains. Lookup 'claudeopus48' must NOT match it.
        conn.execute("DELETE FROM model_pricing WHERE match_key = 'claudeopus48'")
        conn.execute(
            """INSERT INTO model_pricing
                   (model_id, match_key, raw_model_id, display_name,
                    input_cost_per_mtok, output_cost_per_mtok, source)
               VALUES ('claude-opus-4', 'claudeopus4', 'claude-opus-4', 'Opus 4',
                       15.0, 75.0, 'default')
               ON CONFLICT(match_key) DO NOTHING""",
        )
        conn.commit()
        rate = temp_db._resolve_model_rate(conn, 'claude-opus-4-8', match_key='claudeopus48')
        assert rate is None  # refused: no false 15/75 charge

    def test_prefix_match_accepted_when_next_char_is_letter(self, temp_db):
        """A same-generation prefix (next char a letter) is still accepted."""
        conn = temp_db.get_connection()
        conn.execute(
            """INSERT INTO model_pricing
                   (model_id, match_key, raw_model_id, display_name,
                    input_cost_per_mtok, output_cost_per_mtok, source)
               VALUES ('claude-3-7-sonnet', 'claude37sonnet', 'claude-3-7-sonnet',
                       'Claude 3.7 Sonnet', 3.0, 15.0, 'default')
               ON CONFLICT(match_key) DO NOTHING""",
        )
        conn.commit()
        # 'claude37sonnetx' (15) vs 'claude37sonnet' (14): 14 >= 15*0.8=12 -> passes length
        # rule; next char 'x' is a letter -> digit guard allows the match.
        rate = temp_db._resolve_model_rate(
            conn, 'claude-3-7-sonnet-x', match_key='claude37sonnetx')
        assert rate[:2] == (3.0, 15.0)

    def test_sonnet5_and_fable5_default_pricing_present(self, temp_db):
        """New defaults resolve to verified LiteLLM 2026-07-02 rates via exact match."""
        conn = temp_db.get_connection()
        assert temp_db._resolve_model_rate(conn, 'claude-sonnet-5')[:2] == (3.0, 15.0)
        assert temp_db._resolve_model_rate(conn, 'claude-fable-5')[:2] == (10.0, 50.0)


class TestOpus48CostCorrectionMigration:
    """One-time retroactive correction of mis-booked Opus 4.8 token cost."""

    def _seed_miscosted(self, temp_db, in_tokens, out_tokens):
        """Insert a token_usage row costed at Opus 4.0 (15/75) and matching global stat."""
        conn = temp_db.get_connection()
        bad_cost = (in_tokens / 1_000_000) * 15.0 + (out_tokens / 1_000_000) * 75.0
        conn.execute(
            """INSERT INTO token_usage
                   (model_id, match_key, total_input_tokens, total_output_tokens,
                    total_cost, call_count, updated_at)
               VALUES ('claude-opus-4-8', 'claudeopus48', ?, ?, ?, 1,
                       strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))""",
            (in_tokens, out_tokens, bad_cost),
        )
        conn.execute(
            """INSERT INTO stats (key, value, updated_at)
               VALUES ('total_llm_cost', ?, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
               ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
            (bad_cost,),
        )
        conn.execute("DELETE FROM schema_migrations WHERE name = 'correct_opus48_token_cost'")
        conn.commit()
        return bad_cost

    def _assert_cost(self, conn, expected):
        """Assert both the per-model row and the global stat equal `expected`."""
        row = conn.execute(
            "SELECT total_cost FROM token_usage WHERE match_key = 'claudeopus48'"
        ).fetchone()
        assert abs(row['total_cost'] - expected) < 0.001
        stat = conn.execute(
            "SELECT value FROM stats WHERE key = 'total_llm_cost'"
        ).fetchone()
        assert abs(stat['value'] - expected) < 0.001

    def test_corrects_token_cost_and_global_stat(self, temp_db):
        # 2M in, 1M out -> correct 5/25 cost = 10 + 25 = 35.0 (bad was 30 + 75 = 105.0)
        bad_cost = self._seed_miscosted(temp_db, 2_000_000, 1_000_000)
        assert abs(bad_cost - 105.0) < 0.001

        conn = temp_db.get_connection()
        temp_db._run_correct_opus48_token_cost(conn)
        self._assert_cost(conn, 35.0)

    def test_is_idempotent_under_repeat_runs(self, temp_db):
        self._seed_miscosted(temp_db, 2_000_000, 1_000_000)
        conn = temp_db.get_connection()

        temp_db._run_correct_opus48_token_cost(conn)
        # Drop the gate so the second run exercises the writes again, not the early return.
        conn.execute("DELETE FROM schema_migrations WHERE name = 'correct_opus48_token_cost'")
        conn.commit()
        temp_db._run_correct_opus48_token_cost(conn)
        self._assert_cost(conn, 35.0)

    def test_gate_blocks_second_run(self, temp_db):
        self._seed_miscosted(temp_db, 2_000_000, 1_000_000)
        conn = temp_db.get_connection()
        temp_db._run_correct_opus48_token_cost(conn)

        # Gate is now set; manually corrupt the row and confirm a re-run leaves it.
        conn.execute(
            "UPDATE token_usage SET total_cost = 999.0 WHERE match_key = 'claudeopus48'"
        )
        conn.commit()
        temp_db._run_correct_opus48_token_cost(conn)
        row = conn.execute(
            "SELECT total_cost FROM token_usage WHERE match_key = 'claudeopus48'"
        ).fetchone()
        assert row['total_cost'] == 999.0  # untouched: gate short-circuited

    def test_no_opus48_row_leaves_global_untouched(self, temp_db):
        """With no Opus 4.8 usage, the migration is a no-op and does not rewrite the global."""
        conn = temp_db.get_connection()
        conn.execute("DELETE FROM schema_migrations WHERE name = 'correct_opus48_token_cost'")
        _book_usage(temp_db, 'claude-haiku-4-5-20251001', 1_000_000, 0)  # $1.0
        # Deliberately desync the global so we can prove the migration did not touch it.
        conn.execute("UPDATE stats SET value = 2.5 WHERE key = 'total_llm_cost'")
        conn.commit()

        temp_db._run_correct_opus48_token_cost(conn)
        stat = conn.execute(
            "SELECT value FROM stats WHERE key = 'total_llm_cost'"
        ).fetchone()
        assert abs(stat['value'] - 2.5) < 0.001  # untouched: no Opus 4.8 row to correct

    def test_global_reset_sums_all_models_after_correction(self, temp_db):
        """When Opus 4.8 is corrected, the global is reset to the sum across all models."""
        # Opus 4.8 miscosted at 15/75 for 2M/1M -> corrects to 35.0
        self._seed_miscosted(temp_db, 2_000_000, 1_000_000)
        conn = temp_db.get_connection()
        # Other real usage: Haiku 1M/0 = $1.0, Sonnet 4.5 1M/0 = $3.0
        _book_usage(temp_db, 'claude-haiku-4-5-20251001', 1_000_000, 0)
        _book_usage(temp_db, 'claude-sonnet-4-5-20250929', 1_000_000, 0)
        conn.execute("DELETE FROM schema_migrations WHERE name = 'correct_opus48_token_cost'")
        conn.commit()

        temp_db._run_correct_opus48_token_cost(conn)
        stat = conn.execute(
            "SELECT value FROM stats WHERE key = 'total_llm_cost'"
        ).fetchone()
        assert abs(stat['value'] - 39.0) < 0.001  # 35.0 + 1.0 + 3.0


class TestOpus56Sonnet56Pricing:
    """Opus 5.6 / Sonnet 5.6 are priced like 5.5; existing databases gain the rows."""

    GATE = 'price_opus56_sonnet56_models'

    def _forget_rows(self, temp_db):
        conn = temp_db.get_connection()
        conn.execute(
            "DELETE FROM model_pricing WHERE match_key IN ('claudeopus56', 'claudesonnet56')"
        )
        conn.execute("DELETE FROM schema_migrations WHERE name = ?", (self.GATE,))
        conn.commit()
        return conn

    @pytest.mark.parametrize('model_id,rate', [
        ('claude-opus-5-6', (4.0, 20.0)),
        ('claude-sonnet-5-6', (2.0, 10.0)),
    ])
    def test_rate_is_exact_and_logs_no_warning(self, temp_db, caplog, model_id, rate):
        conn = temp_db.get_connection()
        with caplog.at_level('WARNING'):
            resolved = temp_db._resolve_model_rate(conn, model_id)
        assert resolved[:2] == rate
        assert 'version-crossing' not in caplog.text

    def test_cache_read_multiplier_matches_55(self):
        from database.stats import _anthropic_cache_read_multiplier
        for model_id in ('claude-opus-5-6', 'claude-sonnet-5-6'):
            assert _anthropic_cache_read_multiplier(model_id) == Decimal('0.05')

    def test_migration_adds_missing_rows(self, temp_db):
        conn = self._forget_rows(temp_db)
        temp_db._run_price_opus56_sonnet56_models(conn)
        rows = {
            r['match_key']: (r['input_cost_per_mtok'], r['output_cost_per_mtok'])
            for r in conn.execute(
                "SELECT * FROM model_pricing WHERE match_key IN ('claudeopus56', 'claudesonnet56')"
            )
        }
        assert rows == {'claudeopus56': (4.0, 20.0), 'claudesonnet56': (2.0, 10.0)}

    def test_migration_keeps_existing_row_and_override(self, temp_db):
        conn = self._forget_rows(temp_db)
        conn.execute(
            """INSERT INTO model_pricing
                   (model_id, match_key, raw_model_id, display_name,
                    input_cost_per_mtok, output_cost_per_mtok, source)
               VALUES ('claude-sonnet-5-6', 'claudesonnet56', 'claude-sonnet-5-6',
                       'Sonnet 5.6', 7.0, 8.0, 'litellm')"""
        )
        conn.commit()
        temp_db.set_setting(
            'model_pricing_overrides',
            json.dumps({'claude-opus-5-6': {'inputCostPerMtok': 1.5, 'outputCostPerMtok': 2.5}}),
        )
        temp_db._run_price_opus56_sonnet56_models(conn)
        row = conn.execute(
            "SELECT input_cost_per_mtok, output_cost_per_mtok, source FROM model_pricing "
            "WHERE match_key = 'claudesonnet56'"
        ).fetchone()
        assert (row['input_cost_per_mtok'], row['output_cost_per_mtok'], row['source']) == (
            7.0, 8.0, 'litellm')
        assert temp_db._resolve_model_rate(conn, 'claude-opus-5-6')[:2] == (1.5, 2.5)

    def test_reprices_zero_cost_calls_and_leaves_costed_rows(self, temp_db):
        conn = self._forget_rows(temp_db)
        for model_id, key, cost in (
            ('claude-sonnet-5-6', 'claudesonnet56', 0),
            ('claude-opus-5-6', 'claudeopus56', 3.0),
        ):
            conn.execute(
                """INSERT INTO token_usage
                       (model_id, match_key, total_input_tokens, total_output_tokens,
                        total_cost, call_count, updated_at)
                   VALUES (?, ?, 1000000, 1000000, ?, 1, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))""",
                (model_id, key, cost),
            )
        conn.execute(
            """INSERT INTO stats (key, value, updated_at)
               VALUES ('total_llm_cost', 0, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
               ON CONFLICT(key) DO UPDATE SET value = 0""",
        )
        conn.commit()
        temp_db._run_price_opus56_sonnet56_models(conn)
        costs = {r['match_key']: r['total_cost'] for r in conn.execute(
            "SELECT match_key, total_cost FROM token_usage "
            "WHERE match_key IN ('claudeopus56', 'claudesonnet56')")}
        assert abs(costs['claudesonnet56'] - 12.0) < 0.001  # 2 + 10
        assert costs['claudeopus56'] == 3.0
        total = conn.execute(
            "SELECT value FROM stats WHERE key = 'total_llm_cost'").fetchone()
        assert abs(total['value'] - 15.0) < 0.001  # 12 + 3

    def test_gate_blocks_second_run(self, temp_db):
        conn = self._forget_rows(temp_db)
        temp_db._run_price_opus56_sonnet56_models(conn)
        conn.execute("DELETE FROM model_pricing WHERE match_key = 'claudeopus56'")
        conn.commit()
        temp_db._run_price_opus56_sonnet56_models(conn)
        assert conn.execute(
            "SELECT 1 FROM model_pricing WHERE match_key = 'claudeopus56'").fetchone() is None


class TestSonnet5Fable5CostRecomputeMigration:
    """One-time recompute of Sonnet 5 / Fable 5 token cost recorded as $0."""

    def _seed_zero_cost(self, temp_db, match_key, model_id, in_tokens, out_tokens):
        conn = temp_db.get_connection()
        conn.execute(
            """INSERT INTO token_usage
                   (model_id, match_key, total_input_tokens, total_output_tokens,
                    total_cost, call_count, updated_at)
               VALUES (?, ?, ?, ?, 0, 1, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))""",
            (model_id, match_key, in_tokens, out_tokens),
        )
        conn.execute(
            """INSERT INTO stats (key, value, updated_at)
               VALUES ('total_llm_cost', 0, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
               ON CONFLICT(key) DO UPDATE SET value = 0""",
        )
        conn.execute(
            "DELETE FROM schema_migrations WHERE name = 'recompute_sonnet5_fable5_token_cost'"
        )
        conn.commit()

    def test_recomputes_sonnet5_and_fable5_zero_costs(self, temp_db):
        # Sonnet 5 (3/15) 2M/1M -> 6 + 15 = 21.0; Fable 5 (10/50) 1M/1M -> 10 + 50 = 60.0
        self._seed_zero_cost(temp_db, 'claudesonnet5', 'claude-sonnet-5', 2_000_000, 1_000_000)
        self._seed_zero_cost(temp_db, 'claudefable5', 'claude-fable-5', 1_000_000, 1_000_000)
        conn = temp_db.get_connection()

        temp_db._run_recompute_sonnet5_fable5_token_cost(conn)

        sonnet = conn.execute(
            "SELECT total_cost FROM token_usage WHERE match_key = 'claudesonnet5'"
        ).fetchone()
        fable = conn.execute(
            "SELECT total_cost FROM token_usage WHERE match_key = 'claudefable5'"
        ).fetchone()
        assert abs(sonnet['total_cost'] - 21.0) < 0.001
        assert abs(fable['total_cost'] - 60.0) < 0.001
        stat = conn.execute(
            "SELECT value FROM stats WHERE key = 'total_llm_cost'"
        ).fetchone()
        assert abs(stat['value'] - 81.0) < 0.001  # 21.0 + 60.0

    def test_leaves_nonzero_costs_untouched(self, temp_db):
        """A row already costed (nonzero) is not touched by the recompute."""
        conn = temp_db.get_connection()
        conn.execute(
            """INSERT INTO token_usage
                   (model_id, match_key, total_input_tokens, total_output_tokens,
                    total_cost, call_count, updated_at)
               VALUES ('claude-sonnet-5', 'claudesonnet5', 1000000, 0, 5.0, 1,
                       strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))""",
        )
        conn.execute(
            "DELETE FROM schema_migrations WHERE name = 'recompute_sonnet5_fable5_token_cost'"
        )
        conn.commit()

        temp_db._run_recompute_sonnet5_fable5_token_cost(conn)
        row = conn.execute(
            "SELECT total_cost FROM token_usage WHERE match_key = 'claudesonnet5'"
        ).fetchone()
        assert abs(row['total_cost'] - 5.0) < 0.001  # untouched: was already nonzero

    def test_gate_blocks_second_run(self, temp_db):
        self._seed_zero_cost(temp_db, 'claudesonnet5', 'claude-sonnet-5', 1_000_000, 0)
        conn = temp_db.get_connection()
        temp_db._run_recompute_sonnet5_fable5_token_cost(conn)
        # Corrupt the row; gate is set, so a re-run must leave it.
        conn.execute(
            "UPDATE token_usage SET total_cost = 999.0 WHERE match_key = 'claudesonnet5'"
        )
        conn.commit()
        temp_db._run_recompute_sonnet5_fable5_token_cost(conn)
        row = conn.execute(
            "SELECT total_cost FROM token_usage WHERE match_key = 'claudesonnet5'"
        ).fetchone()
        assert row['total_cost'] == 999.0  # untouched: gate short-circuited

    def test_no_usage_leaves_global_untouched(self, temp_db):
        """With no Sonnet 5 / Fable 5 usage, the migration is a no-op on the global."""
        conn = temp_db.get_connection()
        conn.execute(
            "DELETE FROM schema_migrations WHERE name = 'recompute_sonnet5_fable5_token_cost'"
        )
        _book_usage(temp_db, 'claude-haiku-4-5-20251001', 1_000_000, 0)  # $1.0
        conn.execute("UPDATE stats SET value = 2.5 WHERE key = 'total_llm_cost'")
        conn.commit()

        temp_db._run_recompute_sonnet5_fable5_token_cost(conn)
        stat = conn.execute(
            "SELECT value FROM stats WHERE key = 'total_llm_cost'"
        ).fetchone()
        assert abs(stat['value'] - 2.5) < 0.001  # untouched

    def test_sibling_row_with_correct_cost_is_not_clobbered(self, temp_db):
        """Two rows share the claudesonnet5 match_key: one $0 (needs fix), one $42 (correct). At
        in=3.0/Mtok out=15.0/Mtok the $0 row (1M in + 1M out) recomputes to $18, the $42 row (dated
        model_id) stays, and global resets to $60."""
        conn = temp_db.get_connection()
        conn.execute(
            """INSERT INTO token_usage
                   (model_id, match_key, total_input_tokens, total_output_tokens,
                    total_cost, call_count, updated_at)
               VALUES ('claude-sonnet-5', 'claudesonnet5', 1000000, 1000000, 0, 1,
                       strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))"""
        )
        conn.execute(
            """INSERT INTO token_usage
                   (model_id, match_key, total_input_tokens, total_output_tokens,
                    total_cost, call_count, updated_at)
               VALUES ('claude-sonnet-5-20250620', 'claudesonnet5', 1000000, 1000000, 42.0, 1,
                       strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))"""
        )
        conn.execute(
            """INSERT INTO stats (key, value, updated_at)
               VALUES ('total_llm_cost', 42.0, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
               ON CONFLICT(key) DO UPDATE SET value = 42.0"""
        )
        conn.execute(
            "DELETE FROM schema_migrations WHERE name = 'recompute_sonnet5_fable5_token_cost'"
        )
        conn.commit()

        temp_db._run_recompute_sonnet5_fable5_token_cost(conn)

        base = conn.execute(
            "SELECT total_cost FROM token_usage WHERE model_id = 'claude-sonnet-5'"
        ).fetchone()
        dated = conn.execute(
            "SELECT total_cost FROM token_usage WHERE model_id = 'claude-sonnet-5-20250620'"
        ).fetchone()
        stat = conn.execute(
            "SELECT value FROM stats WHERE key = 'total_llm_cost'"
        ).fetchone()

        assert abs(base['total_cost'] - 18.0) < 0.001   # recomputed from its own tokens
        assert abs(dated['total_cost'] - 42.0) < 0.001  # untouched: was already nonzero
        assert abs(stat['value'] - 60.0) < 0.001        # 18 + 42


class MockStorage:
    """Mock storage for delete/cleanup tests."""
    def cleanup_episode_files(self, slug, episode_id):
        return 1024  # 1KB freed

    def delete_processed_file(self, slug, episode_id):
        pass


class TestBulkUpsertDiscoveredEpisodes:
    """Tests for bulk_upsert_discovered_episodes."""

    def _make_episode(self, ep_id, title='Test', url='https://example.com/ep.mp3',
                      episode_number=None, published=None):
        return {
            'id': ep_id,
            'title': title,
            'url': url,
            'description': 'desc',
            'artwork_url': None,
            'episode_number': episode_number,
            'published': published or '',
        }

    def test_bulk_upsert_inserts_new_episodes(self, temp_db):
        slug = 'bulk-test'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Bulk Test')

        episodes = [self._make_episode(f'ep-{i}') for i in range(3)]
        count = temp_db.bulk_upsert_discovered_episodes(slug, episodes)

        assert count == 3
        for i in range(3):
            ep = temp_db.get_episode(slug, f'ep-{i}')
            assert ep is not None
            assert ep['status'] == 'discovered'

    def test_bulk_upsert_stamps_yt_metadata_at_only_for_exact_described_youtube_rows(self, temp_db):
        temp_db.create_podcast('yt', 'youtube://playlist/PL1', 'Test', feed_type='youtube')
        temp_db.create_podcast('rss', 'https://example.com/rss.xml', 'Test')
        full = self._make_episode('ep-full', published='2026-10-20T10:30:00Z')
        temp_db.bulk_upsert_discovered_episodes('yt', [
            full,
            self._make_episode('ep-midnight', title='Midnight', published='2026-10-20T00:00:00Z'),
            {**full, 'id': 'ep-nodesc', 'title': 'No desc', 'description': ''},
            {**full, 'id': 'ep-placeholder', 'title': 'Private episode'}])
        temp_db.bulk_upsert_discovered_episodes('rss', [full])
        assert temp_db.get_episode('yt', 'ep-full')['yt_metadata_at']
        assert temp_db.get_episode('yt', 'ep-midnight')['yt_metadata_at'] is None
        assert temp_db.get_episode('yt', 'ep-nodesc')['yt_metadata_at'] is None
        assert temp_db.get_episode('yt', 'ep-placeholder')['yt_metadata_at'] is None
        assert temp_db.get_episode('rss', 'ep-full')['yt_metadata_at'] is None

    def test_bulk_upsert_does_not_overwrite_existing_status(self, temp_db):
        slug = 'bulk-no-overwrite'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')

        temp_db.bulk_upsert_discovered_episodes(slug, [self._make_episode('ep-1')])
        temp_db.upsert_episode(slug, 'ep-1', status='processed')

        temp_db.bulk_upsert_discovered_episodes(slug, [self._make_episode('ep-1')])
        ep = temp_db.get_episode(slug, 'ep-1')
        assert ep['status'] == 'processed'

    def test_bulk_upsert_updates_episode_number(self, temp_db):
        slug = 'bulk-epnum'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')

        temp_db.bulk_upsert_discovered_episodes(slug, [self._make_episode('ep-1')])
        ep = temp_db.get_episode(slug, 'ep-1')
        assert ep.get('episode_number') is None

        temp_db.bulk_upsert_discovered_episodes(slug, [self._make_episode('ep-1', episode_number=42)])
        ep = temp_db.get_episode(slug, 'ep-1')
        assert ep['episode_number'] == 42

    def test_bulk_upsert_updates_episode_id_on_guid_change_discovered(self, temp_db):
        """When RSS GUID changes for a discovered episode, update the stored episode_id."""
        slug = 'bulk-guid-change'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        pub_date = 'Mon, 10 Mar 2026 12:00:00 +0000'

        # Insert episode with original GUID
        temp_db.bulk_upsert_discovered_episodes(slug, [
            self._make_episode('old-guid', title='My Episode', published=pub_date)
        ])
        ep = temp_db.get_episode(slug, 'old-guid')
        assert ep is not None
        assert ep['status'] == 'discovered'

        # Re-insert same episode with new GUID (same title+date)
        temp_db.bulk_upsert_discovered_episodes(slug, [
            self._make_episode('new-guid', title='My Episode', published=pub_date)
        ])

        # Old ID should be gone, new ID should exist
        assert temp_db.get_episode(slug, 'old-guid') is None
        ep = temp_db.get_episode(slug, 'new-guid')
        assert ep is not None
        assert ep['status'] == 'discovered'

    def test_bulk_upsert_preserves_episode_id_on_guid_change_processed(self, temp_db):
        """When RSS GUID changes for a processed episode, do NOT update the stored episode_id."""
        slug = 'bulk-guid-processed'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        pub_date = 'Mon, 10 Mar 2026 12:00:00 +0000'

        # Insert and mark as processed
        temp_db.bulk_upsert_discovered_episodes(slug, [
            self._make_episode('original-id', title='Processed Ep', published=pub_date)
        ])
        temp_db.upsert_episode(slug, 'original-id', status='processed')

        # Re-insert with new GUID
        temp_db.bulk_upsert_discovered_episodes(slug, [
            self._make_episode('changed-id', title='Processed Ep', published=pub_date)
        ])

        # Original ID should still exist with processed status
        ep = temp_db.get_episode(slug, 'original-id')
        assert ep is not None
        assert ep['status'] == 'processed'
        # New ID should NOT exist
        assert temp_db.get_episode(slug, 'changed-id') is None

    def test_bulk_upsert_nonexistent_slug(self, temp_db):
        count = temp_db.bulk_upsert_discovered_episodes('no-such-slug', [self._make_episode('ep-1')])
        assert count == 0

    def test_bulk_upsert_returns_zero_when_all_episodes_already_exist(self, temp_db):
        """Force-refresh re-upserts every episode in the feed. The return value
        must reflect the count of GENUINELY new rows (not upsert-touched rows),
        otherwise the 'Discovered N new episode(s)' log over-reports."""
        slug = 'bulk-recount'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')

        episodes = [self._make_episode(f'ep-{i}') for i in range(5)]
        first = temp_db.bulk_upsert_discovered_episodes(slug, episodes)
        assert first == 5

        # Re-upsert the same five GUIDs: no new rows, count must be 0.
        second = temp_db.bulk_upsert_discovered_episodes(slug, episodes)
        assert second == 0

        # Mix: 3 existing + 2 new: count must be 2.
        mixed = episodes + [self._make_episode('ep-new-a'), self._make_episode('ep-new-b')]
        third = temp_db.bulk_upsert_discovered_episodes(slug, mixed)
        assert third == 2


class TestGetEpisodesByIds:
    """Tests for get_episodes_by_ids."""

    def test_get_episodes_by_ids(self, temp_db):
        slug = 'byids-test'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        for i in range(3):
            temp_db.upsert_episode(slug, f'ep-{i}', original_url=f'https://example.com/{i}.mp3')

        results = temp_db.get_episodes_by_ids(slug, ['ep-0', 'ep-2'])
        ids = [r['episode_id'] for r in results]
        assert len(results) == 2
        assert 'ep-0' in ids
        assert 'ep-2' in ids

    def test_get_episodes_by_ids_empty_list(self, temp_db):
        results = temp_db.get_episodes_by_ids('anything', [])
        assert results == []

    def test_get_episodes_by_ids_wrong_slug(self, temp_db):
        slug = 'byids-wrong'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-1', original_url='https://example.com/1.mp3')

        results = temp_db.get_episodes_by_ids('nonexistent-slug', ['ep-1'])
        assert results == []


class TestDeleteEpisodes:
    """Tests for delete_episodes."""

    def test_delete_episodes_resets_to_discovered(self, temp_db):
        slug = 'del-test'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-1',
                               original_url='https://example.com/1.mp3',
                               status='processed',
                               processed_file='/path/to/file.mp3')

        storage = MockStorage()
        count, freed = temp_db.delete_episodes(slug, ['ep-1'], storage)

        assert count == 1
        assert freed > 0
        ep = temp_db.get_episode(slug, 'ep-1')
        assert ep['status'] == 'discovered'
        assert ep['processed_file'] is None

    def test_delete_episodes_skips_unprocessed(self, temp_db):
        slug = 'del-skip'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-1',
                               original_url='https://example.com/1.mp3',
                               status='discovered')

        storage = MockStorage()
        count, freed = temp_db.delete_episodes(slug, ['ep-1'], storage)
        assert count == 0
        assert freed == 0.0


class TestCleanupOldEpisodes:
    """Tests for cleanup_old_episodes."""

    def test_cleanup_respects_retention_days(self, temp_db):
        slug = 'cleanup-ret'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.set_setting('retention_days', '1')
        temp_db.upsert_episode(slug, 'ep-old',
                               original_url='https://example.com/1.mp3',
                               status='processed',
                               processed_file='/path/file.mp3')
        # Backdate processed_at to 2 days ago
        conn = temp_db.get_connection()
        conn.execute(
            "UPDATE episodes SET processed_at = datetime('now', '-2 days') WHERE episode_id = 'ep-old'"
        )
        conn.commit()

        storage = MockStorage()
        count, freed = temp_db.cleanup_old_episodes(storage=storage)
        assert count == 1

    def test_cleanup_skips_recent(self, temp_db):
        slug = 'cleanup-recent'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.set_setting('retention_days', '30')
        temp_db.upsert_episode(slug, 'ep-new',
                               original_url='https://example.com/1.mp3',
                               status='processed',
                               processed_file='/path/file.mp3')
        # Set processed_at to now
        conn = temp_db.get_connection()
        conn.execute(
            "UPDATE episodes SET processed_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE episode_id = 'ep-new'"
        )
        conn.commit()

        storage = MockStorage()
        count, freed = temp_db.cleanup_old_episodes(storage=storage)
        assert count == 0

    def test_cleanup_disabled_when_zero(self, temp_db):
        slug = 'cleanup-zero'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.set_setting('retention_days', '0')
        temp_db.upsert_episode(slug, 'ep-1',
                               original_url='https://example.com/1.mp3',
                               status='processed',
                               processed_file='/path/file.mp3')

        storage = MockStorage()
        count, freed = temp_db.cleanup_old_episodes(storage=storage)
        assert count == 0
        assert freed == 0.0

    def test_cleanup_force_all(self, temp_db):
        slug = 'cleanup-force'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-1',
                               original_url='https://example.com/1.mp3',
                               status='processed',
                               processed_file='/path/file.mp3')
        conn = temp_db.get_connection()
        conn.execute(
            "UPDATE episodes SET processed_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now') WHERE episode_id = 'ep-1'"
        )
        conn.commit()

        storage = MockStorage()
        count, freed = temp_db.cleanup_old_episodes(force_all=True, storage=storage)
        assert count == 1

    def test_cleanup_crashes_without_storage(self, temp_db):
        with pytest.raises(ValueError, match="storage is required"):
            temp_db.cleanup_old_episodes()


class TestVacuum:
    """Tests for vacuum."""

    def test_vacuum_returns_duration(self, temp_db):
        duration = temp_db.vacuum()
        assert isinstance(duration, int)
        assert duration >= 0


class TestRetentionSettings:
    """Tests for retention settings."""

    def test_get_set_retention_days(self, temp_db):
        temp_db.set_setting('retention_days', '45')
        settings = temp_db.get_all_settings()
        assert settings['retention_days']['value'] == '45'


class TestEpisodeSorting:
    """Tests for episode sorting."""

    def test_sort_by_episode_number(self, temp_db):
        slug = 'sort-epnum'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-a', original_url='https://example.com/a.mp3')
        temp_db.upsert_episode(slug, 'ep-b', original_url='https://example.com/b.mp3')
        temp_db.upsert_episode(slug, 'ep-c', original_url='https://example.com/c.mp3')

        conn = temp_db.get_connection()
        conn.execute("UPDATE episodes SET episode_number = 3 WHERE episode_id = 'ep-a'")
        conn.execute("UPDATE episodes SET episode_number = 1 WHERE episode_id = 'ep-b'")
        conn.execute("UPDATE episodes SET episode_number = 2 WHERE episode_id = 'ep-c'")
        conn.commit()

        episodes, total = temp_db.get_episodes(slug, sort_by='episode_number', sort_dir='asc')
        ep_ids = [e['episode_id'] for e in episodes]
        assert ep_ids == ['ep-b', 'ep-c', 'ep-a']

    def test_sort_by_published_at(self, temp_db):
        slug = 'sort-pub'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-old', original_url='https://example.com/old.mp3')
        temp_db.upsert_episode(slug, 'ep-new', original_url='https://example.com/new.mp3')

        conn = temp_db.get_connection()
        conn.execute("UPDATE episodes SET published_at = '2025-01-01T00:00:00Z' WHERE episode_id = 'ep-old'")
        conn.execute("UPDATE episodes SET published_at = '2026-01-01T00:00:00Z' WHERE episode_id = 'ep-new'")
        conn.commit()

        episodes, total = temp_db.get_episodes(slug, sort_by='published_at', sort_dir='desc')
        ep_ids = [e['episode_id'] for e in episodes]
        assert ep_ids[0] == 'ep-new'
        assert ep_ids[1] == 'ep-old'

    def test_sort_by_invalid_column_defaults_to_created_at(self, temp_db):
        slug = 'sort-invalid'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-1', original_url='https://example.com/1.mp3')

        # Should not crash: falls back to created_at
        episodes, total = temp_db.get_episodes(slug, sort_by='bobby_tables; DROP TABLE--', sort_dir='asc')
        assert total >= 1


class TestBatchMethods:
    """Tests for batch DB methods."""

    def test_get_episodes_transcript_available_matches_has_transcript(self, temp_db):
        slug = 'transcript-flag'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        for ep in ('saved', 'no-details', 'empty', 'upstream'):
            temp_db.upsert_episode(slug, ep, original_url=f'https://example.com/{ep}.mp3')
        temp_db.save_episode_details(slug, 'saved', transcript_text='words')
        temp_db.save_episode_details(slug, 'empty', transcript_text='')
        temp_db.save_episode_details(slug, 'upstream', transcript_text='words')
        temp_db.save_processing_assets(slug, 'upstream', {'transcript_source': 'upstream'})

        plain, _ = temp_db.get_episodes(slug)
        assert all('transcript_available' not in r for r in plain)
        rows, _ = temp_db.get_episodes(slug, with_transcript_flag=True)
        flags = {r['episode_id']: r['transcript_available'] for r in rows}
        assert flags == {'saved': 1, 'no-details': 0, 'empty': 0, 'upstream': 0}
        for ep, flag in flags.items():
            assert bool(flag) == temp_db.has_transcript(slug, ep)
        assert all('transcript_text' not in r for r in rows)

        latest = temp_db.get_latest_episodes_for_podcasts(
            [temp_db.get_podcast_row(slug)['id']], 10)
        by_id = {r['episode_id']: r['transcript_available']
                 for r in next(iter(latest.values()))}
        assert by_id == flags

    def test_batch_clear_episode_details(self, temp_db):
        slug = 'batch-clear'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-1', original_url='https://example.com/1.mp3')
        temp_db.upsert_episode(slug, 'ep-2', original_url='https://example.com/2.mp3')

        temp_db.save_episode_details(slug, 'ep-1', transcript_text='transcript one')
        assert temp_db.has_transcript(slug, 'ep-1')

        temp_db.batch_clear_episode_details(slug, ['ep-1', 'ep-2'])

        assert not temp_db.has_transcript(slug, 'ep-1')
        assert not temp_db.has_transcript(slug, 'ep-2')

    def test_batch_reset_episodes_to_discovered(self, temp_db):
        slug = 'batch-reset'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-1', original_url='https://example.com/1.mp3',
                               status='processed', processed_file='/path/1.mp3')
        # processed_size_bytes is UPDATE-only (never set on INSERT), so it
        # needs its own call to land on the row, matching how the finalize
        # path actually populates it.
        temp_db.upsert_episode(slug, 'ep-1', processed_size_bytes=12345)
        temp_db.upsert_episode(slug, 'ep-2', original_url='https://example.com/2.mp3',
                               status='failed', error_message='oops')

        temp_db.batch_reset_episodes_to_discovered(slug, ['ep-1', 'ep-2'])

        for eid in ['ep-1', 'ep-2']:
            ep = temp_db.get_episode(slug, eid)
            assert ep['status'] == 'discovered'
            assert ep['processed_file'] is None
            assert ep['error_message'] is None
            assert ep['processed_size_bytes'] is None

    def test_batch_set_episodes_pending(self, temp_db):
        slug = 'batch-pending'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-1', original_url='https://example.com/1.mp3',
                               status='discovered')
        temp_db.upsert_episode(slug, 'ep-2', original_url='https://example.com/2.mp3',
                               status='discovered')

        count = temp_db.batch_set_episodes_pending(slug, ['ep-1', 'ep-2'])
        assert count == 2

        for eid in ['ep-1', 'ep-2']:
            ep = temp_db.get_episode(slug, eid)
            assert ep['status'] == 'pending'

    def test_batch_set_episodes_pending_with_reprocess(self, temp_db):
        slug = 'batch-reprocess'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-1', original_url='https://example.com/1.mp3',
                               status='processed')

        count = temp_db.batch_set_episodes_pending(
            slug, ['ep-1'],
            reprocess_mode='full',
            reprocess_requested_at='2026-01-01T00:00:00Z'
        )
        assert count == 1
        ep = temp_db.get_episode(slug, 'ep-1')
        assert ep['status'] == 'pending'
        assert ep['reprocess_mode'] == 'full'

    def test_insert_keeps_reprocess_requested_at(self, temp_db):
        """A play request on an episode with no row yet must keep the
        user-intent stamp, or the drainer's auto-process gate discards it."""
        slug = 'insert-stamp'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')

        temp_db.upsert_episode(slug, 'ep-new',
                               original_url='https://example.com/new.mp3',
                               reprocess_requested_at='2026-01-01T00:00:00Z')

        ep = temp_db.get_episode(slug, 'ep-new')
        assert ep['reprocess_requested_at'] == '2026-01-01T00:00:00Z'

    def test_batch_methods_empty_ids(self, temp_db):
        slug = 'batch-empty'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        # Should not crash with empty lists
        temp_db.batch_clear_episode_details(slug, [])
        temp_db.batch_reset_episodes_to_discovered(slug, [])
        assert temp_db.batch_set_episodes_pending(slug, []) == 0


class TestSetEpisodesPassthrough:
    """set_episodes_passthrough (#746): per-episode pass-through override."""

    def test_updates_only_requested_rows(self, temp_db):
        slug = 'passthrough-feed'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-1', original_url='https://example.com/1.mp3')
        temp_db.upsert_episode(slug, 'ep-2', original_url='https://example.com/2.mp3')

        count = temp_db.set_episodes_passthrough(slug, ['ep-1'], True)
        assert count == 1
        assert temp_db.get_episode(slug, 'ep-1')['passthrough_enabled'] == 1
        assert temp_db.get_episode(slug, 'ep-2')['passthrough_enabled'] is None

    def test_disable_clears_flag(self, temp_db):
        slug = 'passthrough-clear'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-1', original_url='https://example.com/1.mp3')
        temp_db.set_episodes_passthrough(slug, ['ep-1'], True)

        count = temp_db.set_episodes_passthrough(slug, ['ep-1'], False)
        assert count == 1
        assert temp_db.get_episode(slug, 'ep-1')['passthrough_enabled'] is None

    def test_does_not_touch_other_feeds(self, temp_db):
        slug_a = 'passthrough-a'
        slug_b = 'passthrough-b'
        temp_db.create_podcast(slug_a, 'https://example.com/a.xml', 'A')
        temp_db.create_podcast(slug_b, 'https://example.com/b.xml', 'B')
        # Same episode_id in both feeds, since episode_id is only unique per podcast.
        temp_db.upsert_episode(slug_a, 'shared-id', original_url='https://example.com/a.mp3')
        temp_db.upsert_episode(slug_b, 'shared-id', original_url='https://example.com/b.mp3')

        temp_db.set_episodes_passthrough(slug_a, ['shared-id'], True)

        assert temp_db.get_episode(slug_a, 'shared-id')['passthrough_enabled'] == 1
        assert temp_db.get_episode(slug_b, 'shared-id')['passthrough_enabled'] is None

    def test_empty_ids_is_a_noop(self, temp_db):
        slug = 'passthrough-empty'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        assert temp_db.set_episodes_passthrough(slug, [], True) == 0

    def test_unknown_feed_is_a_noop(self, temp_db):
        assert temp_db.set_episodes_passthrough('no-such-feed', ['ep-1'], True) == 0

    def test_reprocess_ids_get_the_obligation_with_the_flag(self, temp_db):
        slug = 'passthrough-obligation'
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-1', original_url='https://example.com/1.mp3',
                               status='processed')
        temp_db.upsert_episode(slug, 'ep-2', original_url='https://example.com/2.mp3',
                               status='processed')

        updated = temp_db.set_episodes_passthrough(
            slug, ['ep-1', 'ep-2'], True, reprocess_ids=['ep-1'],
            reprocess_requested_at='2026-03-01T00:00:00Z')

        assert updated == 2
        ep1 = temp_db.get_episode(slug, 'ep-1')
        assert ep1['passthrough_enabled'] == 1
        assert ep1['status'] == 'pending'
        assert ep1['reprocess_requested_at'] == '2026-03-01T00:00:00Z'
        assert ep1['reprocess_mode'] == 'reprocess'
        # Flagged but not asked to reprocess: status must not move.
        ep2 = temp_db.get_episode(slug, 'ep-2')
        assert ep2['passthrough_enabled'] == 1
        assert ep2['status'] == 'processed'


class TestGetEpisodeJobStates:
    """get_episode_job_states: ownership from the queue and the run registry."""

    def _seed(self, temp_db, slug='job-states-feed'):
        temp_db.create_podcast(slug, 'https://example.com/feed.xml', 'Test')
        temp_db.upsert_episode(slug, 'ep-1', original_url='https://example.com/1.mp3')
        return slug, temp_db.get_podcast_by_slug(slug)

    def test_empty_ids_is_a_noop(self, temp_db):
        assert temp_db.get_episode_job_states([]) == {}

    def test_pending_queue_row_reports_queued(self, temp_db):
        slug, _ = self._seed(temp_db)
        temp_db.queue_episode_for_processing(slug, 'ep-1', 'https://example.com/1.mp3')
        assert temp_db.get_episode_job_states(['ep-1']) == {(slug, 'ep-1'): 'queued'}

    def test_active_run_reports_processing(self, temp_db):
        slug, podcast = self._seed(temp_db)
        temp_db.get_connection().execute(
            "INSERT INTO processing_runs (run_id, podcast_id, episode_id, owner_pid, state) "
            "VALUES ('run-1', ?, 'ep-1', 1, 'running')", (podcast['id'],))
        temp_db.get_connection().commit()
        assert temp_db.get_episode_job_states(['ep-1']) == {(slug, 'ep-1'): 'processing'}

    def test_active_run_outranks_a_pending_queue_row(self, temp_db):
        slug, podcast = self._seed(temp_db)
        temp_db.queue_episode_for_processing(slug, 'ep-1', 'https://example.com/1.mp3')
        temp_db.get_connection().execute(
            "INSERT INTO processing_runs (run_id, podcast_id, episode_id, owner_pid, state) "
            "VALUES ('run-2', ?, 'ep-1', 1, 'running')", (podcast['id'],))
        temp_db.get_connection().commit()
        assert temp_db.get_episode_job_states(['ep-1']) == {(slug, 'ep-1'): 'processing'}

    def test_finished_run_and_no_queue_row_report_nothing(self, temp_db):
        slug, podcast = self._seed(temp_db)
        temp_db.get_connection().execute(
            "INSERT INTO processing_runs (run_id, podcast_id, episode_id, owner_pid, state) "
            "VALUES ('run-3', ?, 'ep-1', 1, 'finished')", (podcast['id'],))
        temp_db.get_connection().commit()
        assert temp_db.get_episode_job_states(['ep-1']) == {}


class TestCloseQueueRowsForEpisode:
    """Guards the double-trigger bug where a manual reprocess finished but
    left a pending auto_process_queue row that the background loop then
    re-fired seconds later."""

    def _podcast_id(self, db, slug):
        return db.get_podcast_by_slug(slug)['id']

    def _insert_queue(self, db, podcast_id, episode_id, status):
        conn = db.get_connection()
        conn.execute(
            """INSERT INTO auto_process_queue
               (podcast_id, episode_id, original_url, title, status)
               VALUES (?, ?, ?, ?, ?)""",
            (podcast_id, episode_id, f'https://example.com/{episode_id}.mp3', 'T', status)
        )
        conn.commit()

    def _queue_status(self, db, podcast_id, episode_id):
        conn = db.get_connection()
        row = conn.execute(
            "SELECT status FROM auto_process_queue WHERE podcast_id=? AND episode_id=?",
            (podcast_id, episode_id)
        ).fetchone()
        return row['status'] if row else None

    def test_closes_pending(self, temp_db):
        temp_db.create_podcast('pod', 'https://example.com/feed.xml', 'pod')
        pid = self._podcast_id(temp_db, 'pod')
        self._insert_queue(temp_db, pid, 'ep1', 'pending')

        touched = temp_db.close_queue_rows_for_episode('pod', 'ep1')

        assert touched == 1
        assert self._queue_status(temp_db, pid, 'ep1') == 'completed'

    def test_closes_processing_and_failed(self, temp_db):
        temp_db.create_podcast('pod', 'https://example.com/feed.xml', 'pod')
        pid = self._podcast_id(temp_db, 'pod')
        self._insert_queue(temp_db, pid, 'ep1', 'processing')
        self._insert_queue(temp_db, pid, 'ep2', 'failed')

        assert temp_db.close_queue_rows_for_episode('pod', 'ep1') == 1
        assert temp_db.close_queue_rows_for_episode('pod', 'ep2') == 1
        assert self._queue_status(temp_db, pid, 'ep1') == 'completed'
        assert self._queue_status(temp_db, pid, 'ep2') == 'completed'

    def test_noop_when_already_completed(self, temp_db):
        temp_db.create_podcast('pod', 'https://example.com/feed.xml', 'pod')
        pid = self._podcast_id(temp_db, 'pod')
        self._insert_queue(temp_db, pid, 'ep1', 'completed')

        assert temp_db.close_queue_rows_for_episode('pod', 'ep1') == 0
        assert self._queue_status(temp_db, pid, 'ep1') == 'completed'

    def test_noop_when_no_queue_row(self, temp_db):
        temp_db.create_podcast('pod', 'https://example.com/feed.xml', 'pod')
        assert temp_db.close_queue_rows_for_episode('pod', 'ep-missing') == 0

    def test_scoped_to_slug(self, temp_db):
        temp_db.create_podcast('pod-a', 'https://example.com/a.xml', 'pod-a')
        temp_db.create_podcast('pod-b', 'https://example.com/b.xml', 'pod-b')
        pid_a = self._podcast_id(temp_db, 'pod-a')
        pid_b = self._podcast_id(temp_db, 'pod-b')
        self._insert_queue(temp_db, pid_a, 'shared-id', 'pending')
        self._insert_queue(temp_db, pid_b, 'shared-id', 'pending')

        touched = temp_db.close_queue_rows_for_episode('pod-a', 'shared-id')

        assert touched == 1
        assert self._queue_status(temp_db, pid_a, 'shared-id') == 'completed'
        assert self._queue_status(temp_db, pid_b, 'shared-id') == 'pending'

    def test_close_all_closes_pending_and_claimed_rows_but_not_failed(self, temp_db):
        temp_db.create_podcast('pod-a', 'https://example.com/a.xml', 'pod-a')
        temp_db.create_podcast('pod-b', 'https://example.com/b.xml', 'pod-b')
        pid_a = self._podcast_id(temp_db, 'pod-a')
        pid_b = self._podcast_id(temp_db, 'pod-b')
        self._insert_queue(temp_db, pid_a, 'ep1', 'pending')
        self._insert_queue(temp_db, pid_a, 'ep2', 'processing')
        self._insert_queue(temp_db, pid_b, 'ep3', 'failed')
        self._insert_queue(temp_db, pid_b, 'ep4', 'completed')

        assert temp_db.close_all_queue_rows() == 2
        for pid, ep in ((pid_a, 'ep1'), (pid_a, 'ep2'), (pid_b, 'ep4')):
            assert self._queue_status(temp_db, pid, ep) == 'completed'
        assert self._queue_status(temp_db, pid_b, 'ep3') == 'failed'
        assert temp_db.close_all_queue_rows() == 0


class TestStalePromptRefresh:
    """A prompt row still flagged is_default tracks the shipped text; one the
    user edited is theirs and must survive an upgrade untouched."""

    def _row(self, db, key):
        cur = db.get_connection().execute(
            "SELECT value, is_default FROM settings WHERE key = ?", (key,))
        r = cur.fetchone()
        return (r['value'], r['is_default']) if r else (None, None)

    def test_a_stale_default_prompt_is_refreshed(self, temp_db):
        from utils.constants import DEFAULT_SYSTEM_PROMPT
        conn = temp_db.get_connection()
        conn.execute("INSERT OR REPLACE INTO settings (key, value, is_default)"
                     " VALUES ('system_prompt', 'OLD PROMPT', 1)")
        conn.commit()

        temp_db._refresh_shipped_prompt_defaults(conn)

        value, _ = self._row(temp_db, 'system_prompt')
        assert value == DEFAULT_SYSTEM_PROMPT
        assert 'CATEGORY:' in value

    def test_a_user_edited_prompt_is_left_alone(self, temp_db):
        conn = temp_db.get_connection()
        conn.execute("INSERT OR REPLACE INTO settings (key, value, is_default)"
                     " VALUES ('system_prompt', 'MY CUSTOM PROMPT', 0)")
        conn.commit()

        temp_db._refresh_shipped_prompt_defaults(conn)

        value, is_default = self._row(temp_db, 'system_prompt')
        assert value == 'MY CUSTOM PROMPT'
        assert is_default == 0

    @pytest.mark.parametrize('stored,is_default,expected', [
        ('300', 1, '1800'),
        ('300', 0, '300'),
        ('600', 0, '600'),
    ])
    def test_idle_unload_default_moves_only_when_untouched(self, temp_db, stored, is_default, expected):
        conn = temp_db.get_connection()
        conn.execute("INSERT OR REPLACE INTO settings (key, value, is_default)"
                     " VALUES ('local_model_idle_unload_seconds', ?, ?)", (stored, is_default))
        conn.commit()

        temp_db._refresh_shipped_prompt_defaults(conn)

        assert self._row(temp_db, 'local_model_idle_unload_seconds')[0] == expected

    def test_a_populated_database_still_gets_the_refresh(self, temp_db):
        """The production shape: podcasts present, prompt row stale."""
        from utils.constants import DEFAULT_SYSTEM_PROMPT
        temp_db.create_podcast('a-show', 'https://e.test/f.xml', 'A Show')
        conn = temp_db.get_connection()
        conn.execute("INSERT OR REPLACE INTO settings (key, value, is_default)"
                     " VALUES ('system_prompt', 'OLD PROMPT', 1)")
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM podcasts").fetchone()[0] > 0

        temp_db._refresh_shipped_prompt_defaults(conn)

        assert self._row(temp_db, 'system_prompt')[0] == DEFAULT_SYSTEM_PROMPT


class TestAutoProcessQueueUpsert:
    """Clients poll a busy play request every 60s, and every poll re-upserts
    the queue row. Resetting attempts each time made the retry ladder endless
    for an episode that keeps failing."""

    def _row(self, temp_db, slug, episode_id):
        return temp_db.get_connection().execute(
            """SELECT q.* FROM auto_process_queue q
               JOIN podcasts p ON q.podcast_id = p.id
               WHERE p.slug = ? AND q.episode_id = ?""",
            (slug, episode_id)).fetchone()

    def _queue(self, temp_db, slug='queue-podcast', episode_id='a1b2c3d4e5f6'):
        temp_db.upsert_episode_for_processing(
            slug, episode_id, 'https://example.com/ep.mp3', 'Episode One')

    def test_repeat_play_request_keeps_pending_attempts(self, temp_db):
        temp_db.create_podcast('queue-podcast', 'https://example.com/f.xml', 'Q')
        self._queue(temp_db)
        temp_db.get_connection().execute(
            "UPDATE auto_process_queue SET attempts = 2")
        temp_db.get_connection().commit()

        self._queue(temp_db)

        assert self._row(temp_db, 'queue-podcast', 'a1b2c3d4e5f6')['attempts'] == 2

    def test_upsert_after_a_failure_resets_attempts(self, temp_db):
        temp_db.create_podcast('queue-podcast', 'https://example.com/f.xml', 'Q')
        self._queue(temp_db)
        temp_db.get_connection().execute(
            "UPDATE auto_process_queue SET attempts = 3, status = 'failed'")
        temp_db.get_connection().commit()

        self._queue(temp_db)

        row = self._row(temp_db, 'queue-podcast', 'a1b2c3d4e5f6')
        assert row['attempts'] == 0
        assert row['status'] == 'pending'


class TestChapterPromptCapAdoption:
    """A saved copy of the old exact-count chapter prompt moves to the cap wording once."""

    def _stored(self, db):
        r = db.get_connection().execute(
            "SELECT value, is_default FROM settings WHERE key = 'chapter_prompt'").fetchone()
        return r['value'], r['is_default']

    def _reset_gate(self, conn):
        conn.execute("DELETE FROM schema_migrations WHERE name = 'chapter_prompt_cap_wording_once'")
        conn.commit()

    def test_a_saved_copy_of_the_old_default_is_replaced(self, temp_db):
        from database import DEFAULT_CHAPTER_PROMPT
        from database.schema import _CHAPTER_PROMPT_THROUGH_2_103_3
        conn = temp_db.get_connection()
        conn.execute("INSERT OR REPLACE INTO settings (key, value, is_default)"
                     " VALUES ('chapter_prompt', ?, 0)", (_CHAPTER_PROMPT_THROUGH_2_103_3,))
        self._reset_gate(conn)

        temp_db._adopt_capped_chapter_prompt(conn)

        assert self._stored(temp_db) == (DEFAULT_CHAPTER_PROMPT, 1)

    def test_a_customised_prompt_is_left_alone(self, temp_db):
        from database.schema import _CHAPTER_PROMPT_THROUGH_2_103_3
        custom = _CHAPTER_PROMPT_THROUGH_2_103_3 + '\nPrefer interviews.'
        conn = temp_db.get_connection()
        conn.execute("INSERT OR REPLACE INTO settings (key, value, is_default)"
                     " VALUES ('chapter_prompt', ?, 0)", (custom,))
        self._reset_gate(conn)

        temp_db._adopt_capped_chapter_prompt(conn)

        assert self._stored(temp_db) == (custom, 0)

    def test_it_runs_once(self, temp_db):
        from database.schema import _CHAPTER_PROMPT_THROUGH_2_103_3
        conn = temp_db.get_connection()
        self._reset_gate(conn)
        temp_db._adopt_capped_chapter_prompt(conn)
        conn.execute("INSERT OR REPLACE INTO settings (key, value, is_default)"
                     " VALUES ('chapter_prompt', ?, 0)", (_CHAPTER_PROMPT_THROUGH_2_103_3,))
        conn.commit()

        temp_db._adopt_capped_chapter_prompt(conn)

        assert self._stored(temp_db) == (_CHAPTER_PROMPT_THROUGH_2_103_3, 0)


class TestPatternDurationNonPositive:
    """A non-positive stored average is no learned length; a non-positive observation is ignored."""

    @staticmethod
    def _fields(db, pattern_id):
        return db.get_connection().execute(
            "SELECT avg_duration, duration_samples FROM ad_patterns WHERE id = ?",
            (pattern_id,)).fetchone()

    @staticmethod
    def _store(db, pattern_id, avg, samples):
        conn = db.get_connection()
        conn.execute("UPDATE ad_patterns SET avg_duration = ?, duration_samples = ? WHERE id = ?",
                     (avg, samples, pattern_id))
        conn.commit()

    @pytest.mark.parametrize('value', [0, 0.0, -12.0, float('nan'), float('inf'), None, True, 'x'])
    def test_create_cannot_store_a_non_positive_average(self, temp_db, value):
        pattern_id = temp_db.create_ad_pattern(scope='global', duration=value)
        row = self._fields(temp_db, pattern_id)
        assert (row['avg_duration'], row['duration_samples']) == (None, 0)

    @pytest.mark.parametrize('value', [0.0, -12.0, float('nan'), float('inf'), None])
    def test_update_cannot_store_a_non_positive_average(self, temp_db, value):
        pattern_id = temp_db.create_ad_pattern(scope='global', duration=30.0)
        temp_db.update_ad_pattern(pattern_id, avg_duration=value, duration_samples=1)
        row = self._fields(temp_db, pattern_id)
        assert (row['avg_duration'], row['duration_samples']) == (None, 0)

    def test_update_stores_a_positive_average_and_its_samples(self, temp_db):
        pattern_id = temp_db.create_ad_pattern(scope='global')
        temp_db.update_ad_pattern(pattern_id, avg_duration=42.0, duration_samples=1)
        row = self._fields(temp_db, pattern_id)
        assert (row['avg_duration'], row['duration_samples']) == (42.0, 1)

    def test_community_update_cannot_store_a_non_positive_average(self, temp_db):
        pattern_id = temp_db.create_ad_pattern(scope='global', source='community', duration=30.0)
        temp_db.update_community_pattern(pattern_id, avg_duration=-1.0)
        row = self._fields(temp_db, pattern_id)
        assert (row['avg_duration'], row['duration_samples']) == (None, 0)

    def test_positive_average_keeps_the_running_average(self, temp_db):
        pattern_id = temp_db.create_ad_pattern(scope='global')
        self._store(temp_db, pattern_id, 60.0, 3)
        temp_db.update_pattern_duration(pattern_id, 100.0)
        row = self._fields(temp_db, pattern_id)
        assert (row['avg_duration'], row['duration_samples']) == (70.0, 4)

    @pytest.mark.parametrize('observed', [0.0, -5.0, None, float('nan')])
    def test_non_positive_observation_is_ignored(self, temp_db, observed):
        pattern_id = temp_db.create_ad_pattern(scope='global')
        self._store(temp_db, pattern_id, 60.0, 2)
        assert temp_db.update_pattern_duration(pattern_id, observed) is False
        row = self._fields(temp_db, pattern_id)
        assert (row['avg_duration'], row['duration_samples']) == (60.0, 2)


class TestClearNonPositivePatternDurations:
    GATE = 'clear_non_positive_pattern_durations'

    @staticmethod
    def _raw(db, avg, samples):
        pattern_id = db.create_ad_pattern(scope='global')
        conn = db.get_connection()
        conn.execute("UPDATE ad_patterns SET avg_duration = ?, duration_samples = ? WHERE id = ?",
                     (avg, samples, pattern_id))
        conn.commit()
        return pattern_id

    @staticmethod
    def _state(db):
        return {r['id']: (r['avg_duration'], r['duration_samples']) for r in db.get_connection().execute(
            "SELECT id, avg_duration, duration_samples FROM ad_patterns")}

    def _run(self, db):
        conn = db.get_connection()
        conn.execute("DELETE FROM schema_migrations WHERE name = ?", (self.GATE,))
        conn.commit()
        db._run_clear_non_positive_pattern_durations(conn)

    def test_only_non_positive_averages_are_cleared_and_the_second_run_is_a_no_op(self, temp_db, caplog):
        zero = self._raw(temp_db, 0.0, 3)
        negative = self._raw(temp_db, -4.0, 2)
        infinite = self._raw(temp_db, float('inf'), 1)
        null = self._raw(temp_db, None, 0)
        null_with_samples = self._raw(temp_db, None, 3)
        positive = self._raw(temp_db, 25.0, 5)
        with caplog.at_level('INFO', logger='database'):
            self._run(temp_db)
        state = self._state(temp_db)
        assert [state[i] for i in (zero, negative, infinite, null, null_with_samples)] == [(None, 0)] * 5
        assert state[positive] == (25.0, 5)
        assert f'ids [{zero}, {negative}, {infinite}, {null_with_samples}]' in caplog.text
        late = self._raw(temp_db, -1.0, 1)
        temp_db._run_clear_non_positive_pattern_durations(temp_db.get_connection())
        assert self._state(temp_db)[late] == (-1.0, 1)


@pytest.mark.parametrize('avg, kept', [(0.0, False), (-3.0, False), (float('inf'), False), (None, False), (20.0, True)])
def test_snapshot_reinsert_clears_a_bad_average_with_its_samples(avg, kept):
    from database.community_snapshots import _without_bad_duration
    row = {'id': 1, 'avg_duration': avg, 'duration_samples': 4}
    assert _without_bad_duration(row) == (row if kept else {'id': 1, 'avg_duration': None, 'duration_samples': 0})
