"""SQL DDL constants for MinusPod database schema.

TABLE_DDL: per-table CREATE TABLE IF NOT EXISTS statements keyed by table name,
the single source of current table shapes. SCHEMA_SQL is composed from them and
SchemaMixin._create_new_tables_only runs a subset on existing databases. Historical
migration blocks that embed an older (pre-ALTER) shape keep their own inline DDL.

SCHEMA_SQL: full initial schema run on fresh databases via conn.executescript.
Import-only (no behavior); re-exported by database.schema.
"""

TABLE_DDL = {}

TABLE_DDL['podcasts'] = """CREATE TABLE IF NOT EXISTS podcasts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT UNIQUE NOT NULL,
    source_url TEXT NOT NULL,
    title TEXT,
    description TEXT,
    artwork_url TEXT,
    artwork_cached INTEGER DEFAULT 0,
    -- Channel-level RSS <link>: the show's website, refreshed with metadata (#521)
    website_url TEXT,
    -- Pass-through (#521): 1 = serve episodes untouched, no processing
    passthrough_enabled INTEGER,
    -- Direct: 1 = list and refresh only, the publisher serves the audio, nothing is processed
    direct_enabled INTEGER DEFAULT 0,
    -- The channel's podcast:person, podroll and funding tags as cleaned JSON, refreshed with the feed
    channel_extras TEXT,
    -- Skip ad detection (#538): 1 = transcribe and generate chapters only,
    -- no LLM ad detection and no cutting
    skip_ad_detection INTEGER,
    -- Per-feed chapter mode (#560): NULL/'auto' = preserve publisher chapters
    -- when enough survive the cut, else generate; 'generate' = always
    -- generate; 'off' = no chapter step
    chapters_mode TEXT,
    -- Chapter list in served descriptions (#720): NULL = global setting,
    -- 'on'/'off' = per-feed override
    chapters_in_notes TEXT,
    -- Review links in served descriptions: NULL = global setting,
    -- 'on'/'off' = per-feed override
    review_links_in_notes TEXT,
    use_publisher_assets TEXT,
    -- Processing summary in served descriptions: NULL = global setting,
    -- 'on'/'off' = per-feed override
    processing_summary_in_notes TEXT,
    -- Ad chapters: NULL = global setting, 'on'/'off' = per-feed override;
    -- the categories override is a JSON category -> bool map layered over global
    ad_chapters_enabled_override TEXT,
    ad_chapter_categories_override TEXT,
    -- Served-feed GUID scheme (#598): NULL/0 = pass upstream GUIDs through,
    -- 1 = serve MinusPod episode ids. New feeds are created with 1.
    own_episode_guids INTEGER,
    last_checked_at TEXT,
    -- Last time a client fetched the served RSS; feeds idle past
    -- dormant_feed_days stop auto-processing until fetched again.
    last_feed_request_at TEXT,
    -- Last refresh attempt, stamped on success and failure alike, so the
    -- staggered scheduler retries a failing feed on the interval rather than
    -- every tick. last_checked_at stays success-only for freshness.
    last_refresh_attempt_at TEXT,
    -- Consecutive refresh-failure tracking (#516); cleared on success.
    -- last_refresh_error_at is the first failure of the current run,
    -- last_refresh_failure_at the most recent counted failure.
    refresh_failure_count INTEGER DEFAULT 0,
    last_refresh_error TEXT,
    last_refresh_error_at TEXT,
    last_refresh_failure_at TEXT,
    -- 1 until the first successful discovery after the feed was added (feed_add_backfill_count).
    backfill_pending INTEGER NOT NULL DEFAULT 0,
    -- Adaptive refresh schedule; hints come from Cache-Control, Retry-After, podcast:updateFrequency, sy:*.
    next_refresh_at TEXT,
    refresh_interval_seconds INTEGER,
    refresh_interval_reason TEXT,
    last_refresh_ok_at TEXT,
    retry_after_until TEXT,
    marker_repair_tried_at TEXT,
    http_hint_seconds INTEGER,
    update_hint_seconds INTEGER,
    feed_complete INTEGER DEFAULT 0,
    last_refresh_error_kind TEXT,
    -- Consecutive unparseable-body tracking; backs off the "304 but RSS
    -- cache stale" forced full fetch so a broken body is not refetched
    -- every cycle. Cleared on the first clean parse.
    parse_failure_count INTEGER DEFAULT 0,
    last_parse_failure_at TEXT,
    network_id TEXT,
    dai_platform TEXT,
    -- Platform found only in feed text; shown, never used for matching or sharing.
    dai_platform_hint TEXT,
    -- Operator-set ad platform id; wins over dai_platform and survives refresh.
    dai_platform_override TEXT,
    -- The source show's podcast:guid (declared upstream or derived from its canonical URL);
    -- NULL with a status (private, self) when it must not be shared.
    source_guid TEXT,
    source_guid_status TEXT,
    network_id_override TEXT,
    audio_analysis_override TEXT,
    auto_process_override TEXT,
    -- 1 keeps the feed out of Audiobookshelf sync.
    abs_sync_excluded INTEGER NOT NULL DEFAULT 0,
    auto_process_max_age_hours_override INTEGER,
    language_override TEXT,
    download_user_agent_override TEXT,
    feed_user_agent_override TEXT,
    title_override TEXT,
    description_override TEXT,
    detection_notes TEXT,
    chapter_notes TEXT,
    -- Description timestamps become the chapters (NULL/1 = on, 0 = off).
    show_notes_chapters INTEGER,
    detection_mode TEXT,
    cue_template_score_override REAL,
    cue_create_from_pairs_override INTEGER,
    cue_cut_matches_override INTEGER,
    cue_pair_min_break_override REAL,
    cue_pair_max_break_override REAL,
    cue_pair_max_break_fraction_override REAL,
    cue_snap_confidence_override REAL,
    cue_snap_lead_override REAL,
    cue_snap_lag_override REAL,
    cue_block_reach_override REAL,
    -- Boundary-snap opt-in flags (NULL/0 = off, 1 = on; no global to inherit)
    silence_snap_enabled INTEGER,
    transition_snap_enabled INTEGER,
    -- Legacy cross-fetch flag retained for API compatibility.
    differential_fetch_enabled INTEGER,
    -- Per-feed cross-fetch mode; NULL means inherit the global mode.
    differential_fetch_mode TEXT,
    -- Phase C held-for-review per-feed settings
    max_ad_duration_override REAL,
    max_ad_duration_reject_override REAL,
    ad_detection_exclude_start_override REAL,
    -- Splice-veto override (NULL = inherit the global, 0 = off, 1 = on)
    splice_veto_enabled INTEGER,
    cue_gated_approval INTEGER DEFAULT 0,
    skip_second_pass INTEGER,
    -- Per-feed opt-out for the upstream-transcript differential (2.98.0).
    -- NULL = inherit the global transcript_differential_enabled setting.
    transcript_differential INTEGER,
    skip_transcription INTEGER,
    cue_only_safety TEXT,
    -- Queue priority (#625): NULL/0 = normal, 10 = high, -10 = low
    queue_priority INTEGER,
    -- Processing order of this feed's queued episodes; NULL = use the global queue_order setting
    queue_order TEXT,
    -- Episode title blacklist: JSON array of case-insensitive glob patterns.
    -- A matching episode is never queued or JIT-processed.
    title_skip_patterns TEXT,
    -- Episode title allowlist: JSON array of glob patterns; when set, a title
    -- matching none of them is filtered like a title skip match.
    title_include_patterns TEXT,
    -- Episode description blacklist (#835): same glob semantics as
    -- title_skip_patterns, matched against the plain-text description.
    description_skip_patterns TEXT,
    -- Chapter title glob and mode ('to_end'/'to_next') for the description trim.
    description_trim_pattern TEXT,
    description_trim_mode TEXT DEFAULT 'to_end',
    -- Served-RSS handling for a blacklisted episode: NULL/'serve_original'
    -- keeps it in the feed untouched, 'hide' drops it from the served feed.
    title_skip_action TEXT,
    min_duration_seconds REAL,
    max_duration_seconds REAL,
    -- Per-feed low-ad-yield action override: NULL = use the global
    -- low_ad_yield_action setting.
    low_ad_yield_action TEXT,
    -- Per-feed episode run log storage (#660): NULL = follow the global
    -- setting, 'on' = store, 'off' = never store.
    episode_logs TEXT,
    -- Per-feed retention override: NULL = follow the global retention_days
    -- setting, 0 = archive (never delete), N = keep for N days.
    retention_days_override INTEGER,
    -- Per-feed pre-cut original audio override: NULL = follow the global
    -- keep_original_audio setting, 0 = never keep, 1 = always keep.
    keep_original_audio_override INTEGER,
    audio_replacement_sound_override INTEGER,
    audio_mp3_stream_copy_override INTEGER,
    audio_normalize_override INTEGER,
    vad_gap_cut_speechless_override INTEGER,
    stream_jit_override INTEGER,
    stream_followup_override INTEGER,
    media_address_override INTEGER,
    max_episodes INTEGER,
    only_expose_processed_episodes INTEGER,
    require_manual_approval INTEGER,
    tags TEXT NOT NULL DEFAULT '[]',
    user_tags TEXT NOT NULL DEFAULT '[]',
    -- 'subscribed' (upstream RSS), 'local' (imported archive), or
    -- 'recents' (the combined feed, #721). Immutable after creation.
    feed_type TEXT NOT NULL DEFAULT 'subscribed',
    p20_channel_json TEXT,
    author TEXT,
    explicit INTEGER,
    categories TEXT,
    youtube_source_kind TEXT,
    title_prefix_author INTEGER DEFAULT 1,
    youtube_source_id TEXT,
    youtube_include_shorts INTEGER,
    yt_process_delay_minutes_override INTEGER,
    yt_probe_attempts_override INTEGER,
    yt_probe_interval_minutes_override INTEGER,
    yt_llm_fallback_override INTEGER,
    yt_ceiling_llm_fallback_override INTEGER,
    yt_llm_on_top_override INTEGER,
    yt_captions_override INTEGER,
    yt_hide_private_override INTEGER,
    yt_transcribe_override INTEGER,
    deletion_requested_at TEXT,
    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
)"""

TABLE_DDL['episodes'] = """CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    podcast_id INTEGER NOT NULL,
    episode_id TEXT NOT NULL,
    original_url TEXT NOT NULL,
    title TEXT,
    description TEXT,
    -- Full show notes from <content:encoded>, served as content:encoded (#969).
    content_encoded TEXT,
    -- Upstream item-level <itunes:summary>, passed through as itunes:summary.
    itunes_summary TEXT,
    status TEXT DEFAULT 'pending' CHECK(status IN ('discovered','pending','processing','processed','failed','permanently_failed','deferred','streamed')),
    retry_count INTEGER DEFAULT 0,
    processed_file TEXT,
    original_file TEXT,
    processed_at TEXT,
    -- Served enclosure length (RSS spec): byte size of processed_file,
    -- stamped on finalize/recut. NULL for a pre-existing row backfilled
    -- lazily on render.
    processed_size_bytes INTEGER,
    -- First client GET of the processed audio; cleared when new audio is produced.
    first_fetched_at TEXT,
    processed_version INTEGER DEFAULT 0,
    original_duration REAL,
    new_duration REAL,
    -- Lifetime time-saved counter dedup (#727): saving already credited
    -- to the total_time_saved stat for this episode's latest cut.
    credited_time_saved REAL,
    -- Duration declared by the feed (itunes:duration), captured at discovery.
    -- Compared against the downloaded copy to expose DAI fill variance (#519).
    rss_duration REAL,
    ads_removed INTEGER DEFAULT 0,
    ads_removed_firstpass INTEGER DEFAULT 0,
    ads_removed_secondpass INTEGER DEFAULT 0,
    pending_review_count INTEGER NOT NULL DEFAULT 0,
    pending_recut_at TEXT,
    author TEXT,
    approval_pending_at TEXT,
    approved_at TEXT,
    error_message TEXT,
    -- Offline queue (#482): when the episode FIRST entered the offline queue
    -- and which service ('llm' or 'whisper') was unreachable. deferred_at
    -- survives re-drive cycles so the TTL bounds total time in the deferred
    -- lifecycle; cleared on success, manual reprocess, and TTL expiry.
    deferred_at TEXT,
    deferred_service TEXT,
    -- First rate-limited failure of the current streak; bounds how long 429s are retried (#1122).
    rate_limited_since TEXT,
    ad_detection_status TEXT DEFAULT NULL CHECK(ad_detection_status IN (NULL, 'success', 'failed')),
    -- Low-ad-yield policy rerun stamp: set once, ever, when the policy
    -- requeues this episode. NULL means it has not fired.
    low_yield_rerun_at TEXT,
    -- Mode the last full run processed the episode in; NULL for rows from before it was recorded.
    processed_mode TEXT,
    -- Provenance of the current reprocess_requested_at stamp: 'jit' for a
    -- play request, NULL for a person or an automatic rerun.
    reprocess_source TEXT,
    artwork_url TEXT,
    episode_number INTEGER,
    -- Upstream podcast:chapters JSON URL, captured at RSS discovery/refresh
    -- (issue #560 follow-up). Auto mode fetches it when the embedded chapter
    -- probe comes up short. NULL when the feed does not publish the tag.
    upstream_chapters_url TEXT,
    -- Upstream podcast:transcript URL + MIME type, captured at RSS discovery/
    -- refresh (2.98.0). The transcript differential stage fetches and diffs
    -- it against the Whisper transcript to locate ads. NULL when the feed
    -- does not publish the tag, or none of its tags is http(s).
    upstream_transcript_url TEXT,
    upstream_transcript_type TEXT,
    -- Chapter regeneration runs in a background thread; the stamp marks it
    -- in flight and the error is the last failure.
    chapters_regen_started_at TEXT,
    chapters_regen_error TEXT,
    season_number INTEGER,
    episode_type TEXT,
    itunes_explicit TEXT,
    item_extras TEXT,
    -- The item's <link>, the publisher's page for the episode; NULL until a refresh sees it
    item_link TEXT,
    p20_item_json TEXT,
    tags TEXT NOT NULL DEFAULT '[]',
    deletion_requested_at TEXT,
    deletion_removes_row INTEGER,
    -- Per-episode pass-through override, issue #746.
    passthrough_enabled INTEGER,
    youtube_video_id TEXT,
    sb_state TEXT,
    sb_next_check_at TEXT,
    sb_attempts INTEGER NOT NULL DEFAULT 0,
    sb_segment_uuids TEXT,
    sb_last_error TEXT,
    sb_note TEXT,
    sb_submissions TEXT,
    sb_votes_cast TEXT,
    sb_seen_uuids TEXT,
    sb_recut_markers TEXT,
    yt_metadata_at TEXT,
    quality_rating INTEGER,
    quality_notes TEXT,
    quality_rated_at TEXT,
    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE,
    UNIQUE(podcast_id, episode_id)
)"""

TABLE_DDL['episode_details'] = """CREATE TABLE IF NOT EXISTS episode_details (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    episode_id INTEGER UNIQUE NOT NULL,
    transcript_text TEXT,
    original_transcript_text TEXT,
    transcript_vtt TEXT,
    chapters_json TEXT,
    ad_markers_json TEXT,
    first_pass_response TEXT,
    first_pass_prompt TEXT,
    second_pass_prompt TEXT,
    second_pass_response TEXT,
    original_segments_json TEXT,
    final_segments_json TEXT,
    applied_cuts_json TEXT,
    repair_holes_json TEXT,
    -- Upstream transcript differential result (2.98.0): status, coverage,
    -- spans. Raw cues are not persisted here; re-fetched on re-detection.
    upstream_transcript_json TEXT,
    -- NULL = MinusPod's own Whisper transcript; 'upstream' = imported from the publisher feed.
    transcript_source TEXT,
    -- Publisher transcript URL the stored 'upstream' segments came from.
    transcript_source_url TEXT,
    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE
)"""

# Cache of the three episode_details fields the feed renderers read, so those
# reads skip the large TEXT columns. Filled lazily; triggers below invalidate it.
TABLE_DDL['episode_feed_details'] = """CREATE TABLE IF NOT EXISTS episode_feed_details (
    episode_id INTEGER PRIMARY KEY,
    chapters_json TEXT,
    applied_cuts_json TEXT,
    has_transcript_vtt INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE
)"""

# Per-episode snap-distance sums read by the addressing stats, so that request skips the
# large TEXT columns. Filled lazily; the triggers below invalidate it.
TABLE_DDL['episode_snap_stats'] = """CREATE TABLE IF NOT EXISTS episode_snap_stats (
    episode_id INTEGER PRIMARY KEY,
    has_llm INTEGER NOT NULL,
    ts_total REAL NOT NULL DEFAULT 0,
    ts_n INTEGER NOT NULL DEFAULT 0,
    seg_total REAL NOT NULL DEFAULT 0,
    seg_n INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE
)"""

# Pattern ids and sponsor names each episode's markers name, so Add audio lookups skip the large
# markers column. Every non-null ad_markers_json write must go through save_episode_details
# (tests/unit/test_marker_writers.py enforces it); the triggers below drop the rows when markers go.
TABLE_DDL['episode_marker_refs'] = """CREATE TABLE IF NOT EXISTS episode_marker_refs (
    episode_pk INTEGER NOT NULL,
    ref_type TEXT NOT NULL CHECK(ref_type IN ('pattern', 'sponsor')),
    ref_value TEXT NOT NULL,
    PRIMARY KEY (ref_type, ref_value, episode_pk),
    FOREIGN KEY (episode_pk) REFERENCES episodes(id) ON DELETE CASCADE
) WITHOUT ROWID"""

EPISODE_MARKER_REFS_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_episode_marker_refs_episode ON episode_marker_refs(episode_pk)")

# Markers per episode for the detections list, so that request skips the large TEXT columns.
# NULL means no usable markers. Filled lazily; the triggers below invalidate it.
TABLE_DDL['episode_detection_markers'] = """CREATE TABLE IF NOT EXISTS episode_detection_markers (
    episode_id INTEGER PRIMARY KEY,
    ad_markers_json TEXT,
    FOREIGN KEY (episode_id) REFERENCES episodes(id) ON DELETE CASCADE
)"""

# Claim state of the upgrade steps that run in the background after startup.
TABLE_DDL['deferred_upgrade_steps'] = """CREATE TABLE IF NOT EXISTS deferred_upgrade_steps (
    name TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'pending' CHECK(state IN ('pending', 'running', 'done')),
    owner TEXT,
    heartbeat_at REAL,
    cursor TEXT,
    rows_done INTEGER NOT NULL DEFAULT 0
)"""

# UPDATE OF (no WHEN clause) so SQLite never loads the old column values.
EPISODE_FEED_DETAILS_TRIGGERS = {
    'episode_feed_details_insert': """CREATE TRIGGER episode_feed_details_insert
AFTER INSERT ON episode_details BEGIN
    DELETE FROM episode_feed_details WHERE episode_id = NEW.episode_id;
END""",
    'episode_feed_details_update': """CREATE TRIGGER episode_feed_details_update
AFTER UPDATE OF episode_id, chapters_json, applied_cuts_json, transcript_vtt ON episode_details BEGIN
    DELETE FROM episode_feed_details WHERE episode_id IN (OLD.episode_id, NEW.episode_id);
END""",
    'episode_feed_details_delete': """CREATE TRIGGER episode_feed_details_delete
AFTER DELETE ON episode_details BEGIN
    DELETE FROM episode_feed_details WHERE episode_id = OLD.episode_id;
END""",
}

EPISODE_SNAP_STATS_TRIGGERS = {
    'episode_snap_stats_insert': """CREATE TRIGGER episode_snap_stats_insert
AFTER INSERT ON episode_details BEGIN
    DELETE FROM episode_snap_stats WHERE episode_id = NEW.episode_id;
END""",
    'episode_snap_stats_update': """CREATE TRIGGER episode_snap_stats_update
AFTER UPDATE OF episode_id, ad_markers_json ON episode_details BEGIN
    DELETE FROM episode_snap_stats WHERE episode_id IN (OLD.episode_id, NEW.episode_id);
END""",
    'episode_snap_stats_delete': """CREATE TRIGGER episode_snap_stats_delete
AFTER DELETE ON episode_details BEGIN
    DELETE FROM episode_snap_stats WHERE episode_id = OLD.episode_id;
END""",
}

EPISODE_DETECTION_MARKERS_TRIGGERS = {
    'episode_detection_markers_insert': """CREATE TRIGGER episode_detection_markers_insert
AFTER INSERT ON episode_details BEGIN
    DELETE FROM episode_detection_markers WHERE episode_id = NEW.episode_id;
END""",
    'episode_detection_markers_update': """CREATE TRIGGER episode_detection_markers_update
AFTER UPDATE OF episode_id, ad_markers_json ON episode_details BEGIN
    DELETE FROM episode_detection_markers WHERE episode_id IN (OLD.episode_id, NEW.episode_id);
END""",
    'episode_detection_markers_delete': """CREATE TRIGGER episode_detection_markers_delete
AFTER DELETE ON episode_details BEGIN
    DELETE FROM episode_detection_markers WHERE episode_id = OLD.episode_id;
END""",
}

EPISODE_MARKER_REFS_TRIGGERS = {
    'episode_marker_refs_update': """CREATE TRIGGER episode_marker_refs_update
AFTER UPDATE OF ad_markers_json ON episode_details WHEN NEW.ad_markers_json IS NULL BEGIN
    DELETE FROM episode_marker_refs WHERE episode_pk = OLD.episode_id;
END""",
    'episode_marker_refs_delete': """CREATE TRIGGER episode_marker_refs_delete
AFTER DELETE ON episode_details BEGIN
    DELETE FROM episode_marker_refs WHERE episode_pk = OLD.episode_id;
END""",
}

TABLE_DDL['settings'] = """CREATE TABLE IF NOT EXISTS settings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key TEXT UNIQUE NOT NULL,
    value TEXT NOT NULL,
    is_default INTEGER DEFAULT 1,
    updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
)"""

TABLE_DDL['stats'] = """CREATE TABLE IF NOT EXISTS stats (
    key TEXT PRIMARY KEY,
    value REAL NOT NULL DEFAULT 0,
    updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
)"""

TABLE_DDL['system_settings'] = """CREATE TABLE IF NOT EXISTS system_settings (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
)"""

TABLE_DDL['ad_patterns'] = """CREATE TABLE IF NOT EXISTS ad_patterns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scope TEXT NOT NULL CHECK(scope IN ('global', 'network', 'podcast', 'platform')),
    network_id TEXT,
    podcast_id TEXT,
    dai_platform TEXT,
    text_template TEXT,
    intro_variants TEXT DEFAULT '[]',
    outro_variants TEXT DEFAULT '[]',
    sponsor_id INTEGER REFERENCES known_sponsors(id),
    confirmation_count INTEGER DEFAULT 0,
    false_positive_count INTEGER DEFAULT 0,
    last_matched_at TEXT,
    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    created_from_episode_id TEXT,
    is_active INTEGER DEFAULT 1,
    disabled_at TEXT,
    disabled_reason TEXT,
    avg_duration REAL,
    duration_samples INTEGER DEFAULT 0,
    created_by TEXT DEFAULT 'auto',
    source TEXT NOT NULL DEFAULT 'local' CHECK(source IN ('local', 'community', 'imported', 'sponsorblock')),
    community_id TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    submitted_app_version TEXT,
    protected_from_sync INTEGER NOT NULL DEFAULT 0,
    source_language TEXT,
    content_hash TEXT,
    category TEXT,
    community_last_confirmed_at TEXT,
    cleanup_reviewed_at TEXT,
    cleanup_reviewed_hash TEXT,
    cleanup_stats_reviewed TEXT,
    cleanup_queued INTEGER,
    cleanup_hard_times TEXT,
    audio_removed INTEGER NOT NULL DEFAULT 0,
    community_vote TEXT,
    community_vote_reason TEXT,
    community_vote_at TEXT,
    community_removal_reason TEXT,
    community_submitted_at TEXT,
    community_submit_result TEXT,
    community_synced_hash TEXT,
    community_synced_sponsor TEXT,
    community_synced_language TEXT,
    community_synced_text TEXT,
    community_variant_id TEXT
)"""

TABLE_DDL['pattern_corrections'] = """CREATE TABLE IF NOT EXISTS pattern_corrections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern_id INTEGER,
    episode_id TEXT,
    podcast_id INTEGER REFERENCES podcasts(id) ON DELETE SET NULL,
    podcast_title TEXT,
    episode_title TEXT,
    correction_type TEXT NOT NULL CHECK(correction_type IN (
        'false_positive', 'boundary_adjustment', 'confirm',
        'promotion', 'auto_promotion', 'create'
    )),
    original_bounds TEXT,
    corrected_bounds TEXT,
    text_snippet TEXT,
    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    sponsor_id INTEGER REFERENCES known_sponsors(id),
    source_hold_reason TEXT,
    fp_suppressed INTEGER DEFAULT 0,
    origin TEXT NOT NULL DEFAULT 'user',
    hold_id TEXT,
    addressing_mode TEXT,
    audio_duration REAL
)"""

TABLE_DDL['processing_runs'] = """CREATE TABLE IF NOT EXISTS processing_runs (
    run_id TEXT PRIMARY KEY,
    podcast_id INTEGER NOT NULL REFERENCES podcasts(id) ON DELETE CASCADE,
    episode_id TEXT NOT NULL,
    owner_pid INTEGER NOT NULL,
    owner_pid_start REAL,
    state TEXT NOT NULL CHECK(state IN ('running', 'cancel_requested', 'finished', 'interrupted')),
    cancel_requested_at TEXT,
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    heartbeat_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    finished_at TEXT,
    route_snapshot_json TEXT,
    lane TEXT NOT NULL DEFAULT 'main'
)"""

TABLE_DDL['upload_reservations'] = """CREATE TABLE IF NOT EXISTS upload_reservations (
    id TEXT PRIMARY KEY CHECK(length(id) = 32),
    podcast_id INTEGER NOT NULL REFERENCES podcasts(id) ON DELETE CASCADE,
    scope TEXT NOT NULL CHECK(scope IN ('episode', 'staging')),
    target_key TEXT NOT NULL,
    operation TEXT NOT NULL CHECK(operation IN ('individual', 'import', 'staging')),
    season_number INTEGER,
    episode_number INTEGER,
    owner_pid INTEGER NOT NULL,
    owner_pid_start REAL,
    state TEXT NOT NULL CHECK(state IN ('reserved', 'prepared', 'publishing', 'published', 'failed', 'released')),
    temp_name TEXT,
    backup_name TEXT,
    backup_target_name TEXT,
    recovery_state TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT
)"""

TABLE_DDL['listening_progress'] = """CREATE TABLE IF NOT EXISTS listening_progress (
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    podcast_id INTEGER NOT NULL REFERENCES podcasts(id) ON DELETE CASCADE,
    episode_id TEXT NOT NULL,
    position_seconds REAL NOT NULL DEFAULT 0,
    duration_seconds REAL,
    played INTEGER NOT NULL DEFAULT 0,
    processed_version INTEGER,
    changed_at INTEGER NOT NULL,
    device_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    deleted INTEGER NOT NULL DEFAULT 0,
    original_position_seconds REAL,
    audio TEXT,
    chapter_original_start REAL,
    PRIMARY KEY (profile_id, podcast_id, episode_id)
)"""

TABLE_DDL['listening_up_next'] = """CREATE TABLE IF NOT EXISTS listening_up_next (
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    podcast_id INTEGER NOT NULL REFERENCES podcasts(id) ON DELETE CASCADE,
    episode_id TEXT NOT NULL,
    PRIMARY KEY (profile_id, position)
)"""

TABLE_DDL['listening_up_next_state'] = """CREATE TABLE IF NOT EXISTS listening_up_next_state (
    profile_id INTEGER NOT NULL PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
    changed_at INTEGER NOT NULL,
    device_id TEXT NOT NULL,
    seq INTEGER NOT NULL
)"""

TABLE_DDL['listening_statistics'] = """CREATE TABLE IF NOT EXISTS listening_statistics (
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    device_id TEXT NOT NULL,
    day TEXT NOT NULL,
    slug TEXT NOT NULL,
    listened INTEGER NOT NULL DEFAULT 0,
    saved_by_speed INTEGER NOT NULL DEFAULT 0,
    saved_by_trimming INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    saved_by_ad_cuts INTEGER NOT NULL DEFAULT 0,
    seq INTEGER NOT NULL,
    PRIMARY KEY (profile_id, device_id, day, slug)
)"""

TABLE_DDL['listening_items'] = """CREATE TABLE IF NOT EXISTS listening_items (
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    value TEXT,
    changed_at INTEGER NOT NULL,
    device_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    PRIMARY KEY (profile_id, kind, id)
)"""

TABLE_DDL['listening_totals'] = """CREATE TABLE IF NOT EXISTS listening_totals (
    profile_id INTEGER NOT NULL PRIMARY KEY REFERENCES profiles(id) ON DELETE CASCADE,
    live_items INTEGER NOT NULL DEFAULT 0,
    live_bytes INTEGER NOT NULL DEFAULT 0,
    total_items INTEGER NOT NULL DEFAULT 0,
    stats_rows INTEGER NOT NULL DEFAULT 0,
    session_rows INTEGER NOT NULL DEFAULT 0,
    counters_closed INTEGER NOT NULL DEFAULT 0,
    stats_version INTEGER NOT NULL DEFAULT 0
)"""

# No foreign key to podcasts or episodes: sessions outlive the feed and the episode.
TABLE_DDL['listening_sessions'] = """CREATE TABLE IF NOT EXISTS listening_sessions (
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    device_id TEXT NOT NULL,
    slug TEXT NOT NULL,
    show_key TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    show_title TEXT,
    episode_title TEXT,
    media_version INTEGER,
    audio TEXT NOT NULL DEFAULT 'clean',
    started_at INTEGER NOT NULL,
    utc_offset_minutes INTEGER NOT NULL DEFAULT 0,
    wall_seconds REAL NOT NULL,
    from_position REAL NOT NULL,
    to_position REAL NOT NULL,
    original_from REAL,
    original_to REAL,
    speed REAL NOT NULL DEFAULT 1,
    trim_saved_seconds REAL NOT NULL DEFAULT 0,
    skipped_seconds REAL NOT NULL DEFAULT 0,
    ad_seconds_saved REAL NOT NULL DEFAULT 0,
    end_reason TEXT NOT NULL DEFAULT 'paused' CHECK(end_reason IN ('paused','finished','skipped','switched')),
    import_id TEXT,
    PRIMARY KEY (profile_id, session_id)
)"""

TABLE_DDL['listening_session_parts'] = """CREATE TABLE IF NOT EXISTS listening_session_parts (
    profile_id INTEGER NOT NULL,
    session_id TEXT NOT NULL,
    part INTEGER NOT NULL,
    day TEXT NOT NULL,
    hour INTEGER NOT NULL,
    show_key TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    listened_ms INTEGER NOT NULL DEFAULT 0,
    saved_by_speed_ms INTEGER NOT NULL DEFAULT 0,
    saved_by_trimming_ms INTEGER NOT NULL DEFAULT 0,
    skipped_ms INTEGER NOT NULL DEFAULT 0,
    saved_by_ad_cuts_ms INTEGER NOT NULL DEFAULT 0,
    sessions INTEGER NOT NULL DEFAULT 0,
    episodes_finished INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (profile_id, session_id, part),
    FOREIGN KEY (profile_id, session_id) REFERENCES listening_sessions(profile_id, session_id) ON DELETE CASCADE
)"""

TABLE_DDL['listening_rollups'] = """CREATE TABLE IF NOT EXISTS listening_rollups (
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    show_key TEXT NOT NULL DEFAULT '',
    month TEXT NOT NULL,
    import_id TEXT NOT NULL DEFAULT '',
    show_title TEXT,
    listened_ms INTEGER NOT NULL DEFAULT 0,
    saved_by_speed_ms INTEGER NOT NULL DEFAULT 0,
    saved_by_trimming_ms INTEGER NOT NULL DEFAULT 0,
    skipped_ms INTEGER NOT NULL DEFAULT 0,
    saved_by_ad_cuts_ms INTEGER NOT NULL DEFAULT 0,
    sessions INTEGER NOT NULL DEFAULT 0,
    episodes_finished INTEGER NOT NULL DEFAULT 0,
    days_mask INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (profile_id, show_key, month, import_id)
)"""

TABLE_DDL['listening_rolled_ids'] = """CREATE TABLE IF NOT EXISTS listening_rolled_ids (
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL,
    PRIMARY KEY (profile_id, session_id)
) WITHOUT ROWID"""

TABLE_DDL['listening_wraps'] = """CREATE TABLE IF NOT EXISTS listening_wraps (
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    year INTEGER NOT NULL,
    version INTEGER NOT NULL DEFAULT -1,
    body TEXT,
    announced INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (profile_id, year)
)"""

# No OR IGNORE: an outer UPSERT overrides a trigger statement's conflict clause, so each trigger checks for the totals row.
LISTENING_TOTALS_TRIGGERS = {
    'listening_totals_items_insert': (
        "CREATE TRIGGER IF NOT EXISTS listening_totals_items_insert "
        "AFTER INSERT ON listening_items BEGIN "
        "INSERT INTO listening_totals (profile_id) SELECT NEW.profile_id "
        "WHERE NOT EXISTS (SELECT 1 FROM listening_totals WHERE profile_id = NEW.profile_id); "
        "UPDATE listening_totals SET "
        "live_items = live_items + (NEW.value IS NOT NULL), "
        "live_bytes = live_bytes + COALESCE(length(CAST(NEW.value AS BLOB)), 0), "
        "total_items = total_items + 1 "
        "WHERE profile_id = NEW.profile_id; "
        "END"
    ),
    'listening_totals_items_update': (
        "CREATE TRIGGER IF NOT EXISTS listening_totals_items_update "
        "AFTER UPDATE OF value ON listening_items BEGIN "
        "INSERT INTO listening_totals (profile_id) SELECT NEW.profile_id "
        "WHERE NOT EXISTS (SELECT 1 FROM listening_totals WHERE profile_id = NEW.profile_id); "
        "UPDATE listening_totals SET "
        "live_items = live_items + (NEW.value IS NOT NULL) - (OLD.value IS NOT NULL), "
        "live_bytes = live_bytes + COALESCE(length(CAST(NEW.value AS BLOB)), 0) "
        "- COALESCE(length(CAST(OLD.value AS BLOB)), 0) "
        "WHERE profile_id = NEW.profile_id; "
        "END"
    ),
    'listening_totals_items_delete': (
        "CREATE TRIGGER IF NOT EXISTS listening_totals_items_delete "
        "AFTER DELETE ON listening_items BEGIN "
        "INSERT INTO listening_totals (profile_id) SELECT OLD.profile_id "
        "WHERE NOT EXISTS (SELECT 1 FROM listening_totals WHERE profile_id = OLD.profile_id); "
        "UPDATE listening_totals SET "
        "live_items = live_items - (OLD.value IS NOT NULL), "
        "live_bytes = live_bytes - COALESCE(length(CAST(OLD.value AS BLOB)), 0), "
        "total_items = total_items - 1 "
        "WHERE profile_id = OLD.profile_id; "
        "END"
    ),
    'listening_totals_stats_insert': (
        "CREATE TRIGGER IF NOT EXISTS listening_totals_stats_insert "
        "AFTER INSERT ON listening_statistics BEGIN "
        "INSERT INTO listening_totals (profile_id) SELECT NEW.profile_id "
        "WHERE NOT EXISTS (SELECT 1 FROM listening_totals WHERE profile_id = NEW.profile_id); "
        "UPDATE listening_totals SET stats_rows = stats_rows + 1 WHERE profile_id = NEW.profile_id; "
        "END"
    ),
    'listening_totals_stats_delete': (
        "CREATE TRIGGER IF NOT EXISTS listening_totals_stats_delete "
        "AFTER DELETE ON listening_statistics BEGIN "
        "INSERT INTO listening_totals (profile_id) SELECT OLD.profile_id "
        "WHERE NOT EXISTS (SELECT 1 FROM listening_totals WHERE profile_id = OLD.profile_id); "
        "UPDATE listening_totals SET stats_rows = stats_rows - 1 WHERE profile_id = OLD.profile_id; "
        "END"
    ),
    'listening_totals_sessions_insert': (
        "CREATE TRIGGER IF NOT EXISTS listening_totals_sessions_insert "
        "AFTER INSERT ON listening_sessions BEGIN "
        "INSERT INTO listening_totals (profile_id) SELECT NEW.profile_id "
        "WHERE NOT EXISTS (SELECT 1 FROM listening_totals WHERE profile_id = NEW.profile_id); "
        "UPDATE listening_totals SET session_rows = session_rows + 1 WHERE profile_id = NEW.profile_id; "
        "END"
    ),
    'listening_totals_sessions_delete': (
        "CREATE TRIGGER IF NOT EXISTS listening_totals_sessions_delete "
        "AFTER DELETE ON listening_sessions BEGIN "
        "INSERT INTO listening_totals (profile_id) SELECT OLD.profile_id "
        "WHERE NOT EXISTS (SELECT 1 FROM listening_totals WHERE profile_id = OLD.profile_id); "
        "UPDATE listening_totals SET session_rows = session_rows - 1 WHERE profile_id = OLD.profile_id; "
        "END"
    ),
}

LISTENING_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_listening_progress_seq ON listening_progress(profile_id, seq)",
    "CREATE INDEX IF NOT EXISTS idx_listening_progress_episode ON listening_progress(podcast_id, episode_id)",
    "CREATE INDEX IF NOT EXISTS idx_listening_statistics_seq ON listening_statistics(profile_id, seq)",
    "CREATE INDEX IF NOT EXISTS idx_listening_items_seq ON listening_items(profile_id, seq)",
    "CREATE INDEX IF NOT EXISTS idx_listening_up_next_episode ON listening_up_next(podcast_id, episode_id)",
    "CREATE INDEX IF NOT EXISTS idx_listening_sessions_seq ON listening_sessions(profile_id, seq)",
    "CREATE INDEX IF NOT EXISTS idx_listening_sessions_started ON listening_sessions(profile_id, started_at, session_id)",
    "CREATE INDEX IF NOT EXISTS idx_listening_sessions_show ON listening_sessions(profile_id, show_key)",
    "CREATE INDEX IF NOT EXISTS idx_listening_parts_day ON listening_session_parts(profile_id, day)",
    "CREATE INDEX IF NOT EXISTS idx_listening_parts_show_day ON listening_session_parts(profile_id, show_key, day)",
)

TABLE_DDL['feed_subscriber_keys'] = """CREATE TABLE IF NOT EXISTS feed_subscriber_keys (
    id TEXT PRIMARY KEY CHECK(length(id) = 16),
    podcast_id INTEGER NOT NULL REFERENCES podcasts(id) ON DELETE CASCADE,
    secret_hash TEXT NOT NULL CHECK(length(secret_hash) = 64),
    label TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
)"""

TABLE_DDL['api_tokens'] = """CREATE TABLE IF NOT EXISTS api_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE CHECK(length(token_hash) = 64),
    token_prefix TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_used_at TEXT,
    revoked_at TEXT
)"""

TABLE_DDL['profiles'] = """CREATE TABLE IF NOT EXISTS profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    display_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    listening_library_id TEXT,
    listening_purged_seq INTEGER NOT NULL DEFAULT 0,
    listening_items_purged_seq INTEGER NOT NULL DEFAULT 0,
    requests_reset_at TEXT,
    match_allowance_remaining INTEGER NOT NULL DEFAULT 500,
    match_lease_until TEXT
)"""

TABLE_DDL['device_tokens'] = """CREATE TABLE IF NOT EXISTS device_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    device_id TEXT NOT NULL,
    device_name TEXT NOT NULL,
    app_id TEXT NOT NULL,
    app_version TEXT,
    token_hash TEXT NOT NULL UNIQUE,
    token_prefix TEXT NOT NULL,
    feed_key_id TEXT NOT NULL UNIQUE,
    feed_key_hash TEXT NOT NULL,
    feed_key_secret_enc TEXT,
    paired_via TEXT NOT NULL CHECK(paired_via IN ('web', 'device')),
    paired_by_device_id TEXT,
    created_at TEXT NOT NULL,
    last_seen_at TEXT,
    revoked_at TEXT
)"""

TABLE_DDL['pairing_codes'] = """CREATE TABLE IF NOT EXISTS pairing_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    pin_salt TEXT NOT NULL,
    pin_hash TEXT NOT NULL,
    qr_token_hash TEXT NOT NULL UNIQUE,
    created_by_device_id TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    used_at TEXT,
    voided_at TEXT
)"""

TABLE_DDL['client_processing_requests'] = """CREATE TABLE IF NOT EXISTS client_processing_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    device_id INTEGER REFERENCES device_tokens(id) ON DELETE SET NULL,
    podcast_id INTEGER NOT NULL REFERENCES podcasts(id) ON DELETE CASCADE,
    episode_id TEXT NOT NULL,
    source TEXT NOT NULL CHECK(source IN ('prepare', 'audio')),
    requested_at TEXT NOT NULL,
    day TEXT NOT NULL,
    counted INTEGER NOT NULL DEFAULT 1 CHECK(counted IN (0, 1))
)"""

TABLE_DDL['client_events'] = """CREATE TABLE IF NOT EXISTS client_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    type TEXT NOT NULL,
    at INTEGER NOT NULL,
    podcast_id INTEGER REFERENCES podcasts(id) ON DELETE CASCADE,
    episode_id TEXT,
    profile_id INTEGER REFERENCES profiles(id) ON DELETE CASCADE,
    covers_event_id INTEGER,
    previous_version INTEGER,
    current_version INTEGER,
    year INTEGER,
    announced_ready INTEGER
)"""

TABLE_DDL['profile_follows'] = """CREATE TABLE IF NOT EXISTS profile_follows (
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    podcast_id INTEGER NOT NULL REFERENCES podcasts(id) ON DELETE CASCADE,
    route TEXT NOT NULL CHECK(route IN ('direct', 'minuspod')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (profile_id, podcast_id)
)"""

TABLE_DDL['client_feed_additions'] = """CREATE TABLE IF NOT EXISTS client_feed_additions (
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    day TEXT NOT NULL,
    added INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (profile_id, day)
)"""

CLIENT_IDENTITY_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_profile_follows_podcast ON profile_follows(podcast_id)",
    "CREATE INDEX IF NOT EXISTS idx_client_events_profile ON client_events(profile_id, id)",
    "CREATE INDEX IF NOT EXISTS idx_client_events_covers ON client_events(covers_event_id) WHERE covers_event_id IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_client_events_episode ON client_events(podcast_id, episode_id, type)",
    "CREATE INDEX IF NOT EXISTS idx_client_events_at ON client_events(at)",
    "CREATE INDEX IF NOT EXISTS idx_client_requests_profile_day ON client_processing_requests(profile_id, day, counted)",
    "CREATE INDEX IF NOT EXISTS idx_client_requests_episode ON client_processing_requests(podcast_id, episode_id)",
    "CREATE INDEX IF NOT EXISTS idx_client_requests_requested ON client_processing_requests(requested_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_device_tokens_active_device "
    "ON device_tokens(profile_id, device_id) WHERE revoked_at IS NULL",
    "CREATE INDEX IF NOT EXISTS idx_device_tokens_profile ON device_tokens(profile_id, revoked_at)",
    "CREATE INDEX IF NOT EXISTS idx_pairing_codes_profile ON pairing_codes(profile_id, used_at, voided_at)",
)

TABLE_DDL['episode_downloads'] = """CREATE TABLE IF NOT EXISTS episode_downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    podcast_id INTEGER NOT NULL REFERENCES podcasts(id) ON DELETE CASCADE,
    episode_id TEXT NOT NULL,
    subscriber_key_id TEXT REFERENCES feed_subscriber_keys(id) ON DELETE SET NULL,
    device_id INTEGER REFERENCES device_tokens(id) ON DELETE SET NULL,
    client_ip TEXT NOT NULL,
    user_agent TEXT NOT NULL DEFAULT '',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 1,
    last_request_line TEXT,
    last_request_headers TEXT
)"""

TABLE_DDL['ip_geo_cache'] = """CREATE TABLE IF NOT EXISTS ip_geo_cache (
    ip TEXT PRIMARY KEY,
    country TEXT,
    region TEXT,
    city TEXT,
    looked_up_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('ok', 'private', 'failed', 'unresolvable'))
)"""

DOWNLOAD_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_episode_downloads_seen "
    "ON episode_downloads(last_seen_at)",
    "CREATE INDEX IF NOT EXISTS idx_episode_downloads_dedupe "
    "ON episode_downloads(podcast_id, episode_id, client_ip, user_agent, last_seen_at)",
    "CREATE INDEX IF NOT EXISTS idx_episode_downloads_client_ip "
    "ON episode_downloads(client_ip)",
    "CREATE INDEX IF NOT EXISTS idx_episode_downloads_podcast "
    "ON episode_downloads(podcast_id, last_seen_at)",
    "CREATE INDEX IF NOT EXISTS idx_episode_downloads_subscriber "
    "ON episode_downloads(subscriber_key_id)",
)

TABLE_DDL['provider_spend_reservations'] = """CREATE TABLE IF NOT EXISTS provider_spend_reservations (
    id TEXT PRIMARY KEY CHECK(length(id) = 32),
    provider TEXT NOT NULL,
    run_id TEXT,
    reserved_microusd INTEGER NOT NULL CHECK(reserved_microusd >= 0),
    actual_microusd INTEGER CHECK(actual_microusd IS NULL OR actual_microusd >= 0),
    status TEXT NOT NULL CHECK(status IN ('reserved', 'uncertain', 'reconciled', 'released')),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
)"""

TABLE_DDL['failover_events'] = """CREATE TABLE IF NOT EXISTS failover_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    target TEXT NOT NULL,
    action TEXT NOT NULL,
    source TEXT NOT NULL,
    reason TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
)"""

TABLE_DDL['pattern_cleanup_runs'] = """CREATE TABLE IF NOT EXISTS pattern_cleanup_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    finished_at TEXT,
    status TEXT NOT NULL DEFAULT 'running' CHECK(status IN ('running', 'completed', 'failed')),
    forced INTEGER NOT NULL DEFAULT 0,
    trigger TEXT,
    model TEXT,
    provider TEXT,
    credential_slot TEXT,
    reviewed_count INTEGER NOT NULL DEFAULT 0,
    suggested_count INTEGER NOT NULL DEFAULT 0,
    skipped_count INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    accounting_version INTEGER,
    error TEXT
)"""

TABLE_DDL['pattern_cleanup_suggestions'] = """CREATE TABLE IF NOT EXISTS pattern_cleanup_suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER REFERENCES pattern_cleanup_runs(id) ON DELETE SET NULL,
    pattern_id INTEGER NOT NULL REFERENCES ad_patterns(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('trim', 'split', 'rename', 'retire', 'flag', 'category', 'unnamed_sponsor')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'approved', 'rejected', 'undone')),
    confidence REAL,
    reasons TEXT NOT NULL DEFAULT '[]',
    payload TEXT NOT NULL DEFAULT '{}',
    before TEXT,
    applied TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    reviewed_at TEXT,
    superseded_at TEXT,
    pattern_scope TEXT,
    podcast_slug TEXT
)"""

# Sponsor-name proposals of Pattern Cleanup; same states and JSON fields as pattern_cleanup_suggestions.
TABLE_DDL['sponsor_cleanup_suggestions'] = """CREATE TABLE IF NOT EXISTS sponsor_cleanup_suggestions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER REFERENCES pattern_cleanup_runs(id) ON DELETE SET NULL,
    sponsor_id INTEGER NOT NULL REFERENCES known_sponsors(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('sponsor_rename', 'sponsor_merge', 'sponsor_not_sponsor')),
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending', 'approved', 'rejected', 'undone')),
    confidence REAL,
    reasons TEXT NOT NULL DEFAULT '[]',
    payload TEXT NOT NULL DEFAULT '{}',
    before TEXT,
    applied TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    reviewed_at TEXT,
    superseded_at TEXT
)"""
SPONSOR_CLEANUP_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_sponsor_cleanup_status "
    "ON sponsor_cleanup_suggestions(status, created_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_sponsor_cleanup_pending "
    "ON sponsor_cleanup_suggestions(sponsor_id, kind) WHERE status = 'pending' AND superseded_at IS NULL",
)

TABLE_DDL['pattern_cleanup_checks'] = """CREATE TABLE IF NOT EXISTS pattern_cleanup_checks (
    run_id INTEGER NOT NULL REFERENCES pattern_cleanup_runs(id) ON DELETE CASCADE,
    pattern_id INTEGER NOT NULL,
    pattern_scope TEXT NOT NULL,
    podcast_slug TEXT,
    stats_checked INTEGER NOT NULL DEFAULT 0,
    model_status TEXT,
    PRIMARY KEY (run_id, pattern_id)
)"""

TABLE_DDL['pattern_cleanup_deleted_actions'] = """CREATE TABLE IF NOT EXISTS pattern_cleanup_deleted_actions (
    suggestion_id INTEGER PRIMARY KEY,
    run_id INTEGER REFERENCES pattern_cleanup_runs(id) ON DELETE SET NULL,
    pattern_id INTEGER NOT NULL,
    pattern_scope TEXT,
    podcast_slug TEXT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL
)"""

# One pending suggestion per (pattern, kind); a later run replaces it.
CLEANUP_PATTERN_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_cleanup_suggestions_pattern "
    "ON pattern_cleanup_suggestions(pattern_id)")
CLEANUP_STATUS_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_cleanup_suggestions_status "
    "ON pattern_cleanup_suggestions(status, created_at)")
CLEANUP_PENDING_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_cleanup_suggestions_pending "
    "ON pattern_cleanup_suggestions(pattern_id, kind) WHERE status = 'pending'")
# Pending index as the accounting migration leaves it: superseded rows are excluded.
CLEANUP_PENDING_ACTIVE_INDEX = (
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_cleanup_suggestions_pending "
    "ON pattern_cleanup_suggestions(pattern_id, kind) "
    "WHERE status = 'pending' AND superseded_at IS NULL")
PATTERN_CLEANUP_INDEXES = (CLEANUP_PATTERN_INDEX, CLEANUP_STATUS_INDEX, CLEANUP_PENDING_INDEX)

TABLE_DDL['audio_fingerprints'] = """CREATE TABLE IF NOT EXISTS audio_fingerprints (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern_id INTEGER UNIQUE REFERENCES ad_patterns(id) ON DELETE CASCADE,
    fingerprint BLOB,
    duration REAL,
    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    enabled INTEGER NOT NULL DEFAULT 1,
    source_podcast_slug TEXT,
    source_episode_id TEXT,
    source_start REAL,
    source_end REAL
)"""

TABLE_DDL['audio_fingerprint_matches'] = """CREATE TABLE IF NOT EXISTS audio_fingerprint_matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern_id INTEGER NOT NULL REFERENCES ad_patterns(id) ON DELETE CASCADE,
    episode_id TEXT NOT NULL,
    podcast_slug TEXT NOT NULL,
    match_start REAL NOT NULL,
    match_end REAL NOT NULL,
    similarity REAL,
    coverage REAL,
    in_scope INTEGER NOT NULL DEFAULT 1,
    audio_only INTEGER,
    rejected INTEGER NOT NULL DEFAULT 0,
    rejected_at TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
)"""

FINGERPRINT_MATCH_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_fp_matches_pattern "
    "ON audio_fingerprint_matches(pattern_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_fp_matches_episode "
    "ON audio_fingerprint_matches(podcast_slug, episode_id)",
    "CREATE INDEX IF NOT EXISTS idx_fp_matches_created "
    "ON audio_fingerprint_matches(created_at)",
    "CREATE INDEX IF NOT EXISTS idx_fp_matches_rejected_at "
    "ON audio_fingerprint_matches(rejected_at) WHERE rejected = 1",
)

TABLE_DDL['known_sponsors'] = """CREATE TABLE IF NOT EXISTS known_sponsors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT UNIQUE NOT NULL,
    aliases TEXT DEFAULT '[]',
    category TEXT,
    segment_category TEXT,
    common_ctas TEXT DEFAULT '[]',
    is_active INTEGER DEFAULT 1,
    tags TEXT NOT NULL DEFAULT '[]',
    origin TEXT,
    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    cleanup_name_reviewed_at TEXT,
    cleanup_name_reviewed_hash TEXT
)"""

TABLE_DDL['sponsor_normalizations'] = """CREATE TABLE IF NOT EXISTS sponsor_normalizations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern TEXT UNIQUE NOT NULL,
    replacement TEXT NOT NULL,
    category TEXT CHECK(category IN ('sponsor', 'url', 'number', 'phrase')),
    is_active INTEGER DEFAULT 1,
    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
)"""

TABLE_DDL['processing_history'] = """CREATE TABLE IF NOT EXISTS processing_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    podcast_id INTEGER NOT NULL,
    podcast_slug TEXT NOT NULL,
    podcast_title TEXT,
    episode_id TEXT NOT NULL,
    episode_title TEXT,
    processed_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    processing_duration_seconds REAL,
    status TEXT NOT NULL CHECK(status IN ('completed', 'failed')),
    ads_detected INTEGER DEFAULT 0,
    error_message TEXT,
    reprocess_number INTEGER DEFAULT 1,
    input_tokens INTEGER DEFAULT 0,
    output_tokens INTEGER DEFAULT 0,
    llm_cost REAL DEFAULT 0.0,
    audio_cues_detected INTEGER DEFAULT 0,
    -- Per-run pipeline stats (#519): JSON blob assembled by process_episode
    -- (downloaded duration, windows, stage hits, marker buckets, verification).
    processing_stats_json TEXT,
    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    -- MinusPod version that produced this run (2.78.4); NULL for rows
    -- recorded before this release.
    app_version TEXT,
    -- Run log pointer (#660): path relative to the data dir. NULL when the
    -- run stored no log or the sweep pruned it.
    log_file TEXT,
    -- Ledger correlation key: links to llm_call_usage.run_id for this run's
    -- phase-cost breakdown. NULL for runs recorded before this column
    -- existed and for runs outside a bound run context (recuts).
    run_id TEXT,
    -- Stream preview runs: real columns, so totals skip them without parsing the stats blob
    is_stream INTEGER NOT NULL DEFAULT 0,
    stream_outcome TEXT,
    stream_speed REAL,
    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
)"""

TABLE_DDL['auto_process_queue'] = """CREATE TABLE IF NOT EXISTS auto_process_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    podcast_id INTEGER NOT NULL,
    episode_id TEXT NOT NULL,
    original_url TEXT NOT NULL,
    title TEXT,
    status TEXT DEFAULT 'pending' CHECK(status IN ('pending','processing','completed','failed')),
    attempts INTEGER DEFAULT 0,
    error_message TEXT,
    -- Dequeue priority (#625): higher runs first, ties by the feed's queue_order (created_at when queued)
    priority INTEGER DEFAULT 0,
    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    slot_created_at TEXT,
    slot_id INTEGER,
    -- Lane that claims the row; NULL decides at claim time (main or light)
    lane TEXT,
    updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE,
    UNIQUE(podcast_id, episode_id)
)"""

TABLE_DDL['model_pricing'] = """CREATE TABLE IF NOT EXISTS model_pricing (
    model_id TEXT PRIMARY KEY,
    match_key TEXT,
    raw_model_id TEXT,
    display_name TEXT NOT NULL,
    input_cost_per_mtok REAL NOT NULL,
    output_cost_per_mtok REAL NOT NULL,
    cache_read_cost_per_mtok REAL,
    source TEXT DEFAULT 'legacy',
    updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
)"""

TABLE_DDL['token_usage'] = """CREATE TABLE IF NOT EXISTS token_usage (
    model_id TEXT PRIMARY KEY,
    match_key TEXT,
    total_input_tokens INTEGER NOT NULL DEFAULT 0,
    total_output_tokens INTEGER NOT NULL DEFAULT 0,
    total_cost REAL NOT NULL DEFAULT 0.0,
    call_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
)"""

TABLE_DDL['ad_reviewer_log'] = """CREATE TABLE IF NOT EXISTS ad_reviewer_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    episode_id TEXT NOT NULL,
    podcast_id TEXT,
    pass INTEGER NOT NULL,
    pool TEXT NOT NULL,
    original_start REAL NOT NULL,
    original_end REAL NOT NULL,
    verdict TEXT NOT NULL,
    adjusted_start REAL,
    adjusted_end REAL,
    reasoning TEXT,
    confidence REAL,
    model_used TEXT NOT NULL,
    latency_ms INTEGER,
    success INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    addressing_mode TEXT
)"""

TABLE_DDL['audio_cue_templates'] = """CREATE TABLE IF NOT EXISTS audio_cue_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    podcast_id INTEGER NOT NULL,
    label TEXT NOT NULL,
    source_episode_id TEXT,
    source_offset_s REAL NOT NULL,
    duration_s REAL NOT NULL,
    sample_rate INTEGER NOT NULL,
    n_coeffs INTEGER NOT NULL,
    mfcc_blob BLOB NOT NULL,
    pcm_blob BLOB,
    pcm_sample_rate INTEGER,
    scope TEXT NOT NULL DEFAULT 'podcast' CHECK(scope IN ('network', 'podcast')),
    network_id TEXT,
    -- No CHECK: config.AUDIO_CUE_TYPES + the API are the source of truth for the
    -- allowed set, so a new type (#350 content_transition) needs no table rebuild.
    cue_type TEXT NOT NULL DEFAULT 'ad_break_boundary',
    enabled INTEGER NOT NULL DEFAULT 1,
    score_threshold REAL,
    remove_with_ad INTEGER NOT NULL DEFAULT 1,
    cut_matches INTEGER,
    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    created_by TEXT DEFAULT 'user',
    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
)"""

TABLE_DDL['cue_detections'] = """CREATE TABLE IF NOT EXISTS cue_detections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    podcast_id INTEGER NOT NULL,
    episode_id TEXT NOT NULL,
    template_id INTEGER,
    label TEXT,
    cue_type TEXT,
    role TEXT,
    source TEXT NOT NULL DEFAULT 'template',
    start_s REAL NOT NULL,
    end_s REAL NOT NULL,
    match_score REAL,
    confidence REAL,
    -- no CHECK: outcomes validated in app code (_VALID_OUTCOMES).
    outcome TEXT NOT NULL DEFAULT 'none',
    verdict TEXT NOT NULL DEFAULT 'pending' CHECK(verdict IN ('pending', 'confirmed', 'rejected')),
    -- Signed distance from an above-threshold cue to the nearest pre-snap LLM
    -- ad edge on its eligible side; NULL for advisory (non_ad) cues (#350 Ph6).
    edge_distance_s REAL,
    -- Taxonomy explaining an outcome='none' (covered / out_of_reach /
    -- below_snap_confidence / advisory_role / unpaired / pair-skip reason).
    unused_reason TEXT,
    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
)"""

TABLE_DDL['cue_candidate_scans'] = """CREATE TABLE IF NOT EXISTS cue_candidate_scans (
    podcast_id INTEGER NOT NULL,
    episode_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'scanning' CHECK(status IN ('scanning', 'ready', 'error')),
    candidates_json TEXT,
    error TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    claim_epoch INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (podcast_id, episode_id),
    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
)"""

TABLE_DDL['cue_threshold_scans'] = """CREATE TABLE IF NOT EXISTS cue_threshold_scans (
    podcast_id INTEGER NOT NULL,
    episode_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'scanning' CHECK(status IN ('scanning', 'ready', 'error')),
    result_json TEXT,
    error TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    claim_epoch INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (podcast_id, episode_id),
    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
)"""

TABLE_DDL['cue_candidate_dismissals'] = """CREATE TABLE IF NOT EXISTS cue_candidate_dismissals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    podcast_id INTEGER NOT NULL,
    source_episode_id TEXT NOT NULL,
    start_s REAL NOT NULL,
    end_s REAL NOT NULL,
    label TEXT,
    fingerprint TEXT NOT NULL,
    created_at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
)"""

TABLE_DDL['cue_cross_episode_scans'] = """CREATE TABLE IF NOT EXISTS cue_cross_episode_scans (
    podcast_id INTEGER NOT NULL,
    episode_set_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'scanning' CHECK(status IN ('scanning', 'ready', 'error')),
    result_json TEXT,
    error TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    claim_epoch INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (podcast_id, episode_set_hash),
    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
)"""

TABLE_DDL['cue_window_optimize_scans'] = """CREATE TABLE IF NOT EXISTS cue_window_optimize_scans (
    template_id INTEGER NOT NULL PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'scanning' CHECK(status IN ('scanning', 'ready', 'error')),
    result_json TEXT,
    error TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    claim_epoch INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (template_id) REFERENCES audio_cue_templates(id) ON DELETE CASCADE
)"""

TABLE_DDL['podping_hosts'] = """CREATE TABLE IF NOT EXISTS podping_hosts (
    domain TEXT PRIMARY KEY,
    first_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    last_seen_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    ping_count INTEGER NOT NULL DEFAULT 0
)"""

# Network and DAI platform lists. signatures is a JSON array of lowercase substrings; position
# keeps first-match order; a retired row stays so a later sync can upsert it by id.
# Whole-row copies of the community rows taken before a sync writes, so a bad sync can be rolled back.
TABLE_DDL['community_pattern_snapshots'] = """CREATE TABLE IF NOT EXISTS community_pattern_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    taken_at TEXT NOT NULL,
    cursor TEXT,
    pattern_count INTEGER NOT NULL,
    rows_z BLOB NOT NULL,
    dependents_z BLOB,
    server_origin TEXT
)"""

# Submissions and votes waiting for the pattern server; body is the exact JSON to send and never holds the instance ID.
TABLE_DDL['community_outbox'] = """CREATE TABLE IF NOT EXISTS community_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('submit', 'vote')),
    pattern_id INTEGER,
    community_id TEXT,
    body TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sending', 'done', 'failed')),
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    last_error TEXT,
    result TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
)"""
COMMUNITY_OUTBOX_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_community_outbox_due ON community_outbox(status, next_attempt_at)")

# One row per open stream response; the run reads the aggregate, whichever worker holds the response.
TABLE_DDL['stream_listeners'] = """CREATE TABLE IF NOT EXISTS stream_listeners (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    connected_at REAL NOT NULL,
    last_read_at REAL,
    read_offset INTEGER NOT NULL DEFAULT 0,
    wanted_offset INTEGER NOT NULL DEFAULT 0,
    updated_at REAL NOT NULL
)"""
STREAM_LISTENERS_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_stream_listeners_episode ON stream_listeners(slug, episode_id)",
    "CREATE INDEX IF NOT EXISTS idx_stream_listeners_updated ON stream_listeners(updated_at)",
)

# One row per episode that has or had a stream: the scalar state every reader and transition goes through.
TABLE_DDL['stream_runs'] = """CREATE TABLE IF NOT EXISTS stream_runs (
    podcast_id INTEGER NOT NULL,
    episode_id TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'fetching'
        CHECK(state IN ('fetching','streaming','waiting','paused','done','error','cancelled')),
    retired INTEGER NOT NULL DEFAULT 0,
    no_resume INTEGER NOT NULL DEFAULT 0,
    prior_status TEXT,
    error TEXT,
    declared_size INTEGER,
    source_length INTEGER,
    output_seconds REAL,
    duration_seconds REAL,
    ads_removed INTEGER,
    ads_seconds REAL,
    stream_format TEXT,
    idle_since REAL,
    started_at TEXT,
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    ended_at TEXT,
    PRIMARY KEY (podcast_id, episode_id),
    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
)"""
STREAM_RUNS_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_stream_runs_state ON stream_runs(state)",
    "CREATE INDEX IF NOT EXISTS idx_stream_runs_updated ON stream_runs(updated_at DESC)",
)

# What was sent to a gPodder server, per target device; the diff compares on url.
TABLE_DDL['gpodder_pushed'] = """CREATE TABLE IF NOT EXISTS gpodder_pushed (
    device_id TEXT NOT NULL,
    url TEXT NOT NULL,
    server_url TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('served', 'upstream_removed')),
    slug TEXT,
    pushed_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    UNIQUE (device_id, url, kind)
)"""

# Audiobookshelf sync: the podcast created per feed, and the episodes already handed over.
# max_episodes_to_keep is the limit last sent to the existing podcast, NULL when none was.
TABLE_DDL['abs_podcasts'] = """CREATE TABLE IF NOT EXISTS abs_podcasts (
    slug TEXT PRIMARY KEY,
    library_item_id TEXT NOT NULL,
    library_id TEXT NOT NULL,
    feed_url TEXT NOT NULL,
    created_at TEXT NOT NULL,
    max_episodes_to_keep INTEGER
)"""
TABLE_DDL['abs_pushed'] = """CREATE TABLE IF NOT EXISTS abs_pushed (
    slug TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    pushed_at TEXT NOT NULL,
    sent_slug TEXT,
    PRIMARY KEY (slug, episode_id)
)"""
# Podcasts whose episode limit is still to be applied; episode_ids is the JSON list of episodes delivered since the last time.
TABLE_DDL['abs_pending_trims'] = """CREATE TABLE IF NOT EXISTS abs_pending_trims (
    slug TEXT PRIMARY KEY,
    episode_ids TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    last_error TEXT
)"""

# Cut ads a pattern matched, written once with the source at cut time; slug and episode are NULL after a delete.
TABLE_DDL['pattern_cut_log'] = """CREATE TABLE IF NOT EXISTS pattern_cut_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    podcast_slug TEXT,
    episode_id TEXT,
    start_s REAL NOT NULL,
    end_s REAL NOT NULL,
    duration_s REAL NOT NULL,
    source TEXT NOT NULL,
    pattern_id INTEGER,
    community_id TEXT,
    sponsor TEXT,
    category TEXT,
    recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
)"""
PATTERN_CUT_LOG_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_pattern_cut_log_episode ON pattern_cut_log(podcast_slug, episode_id)",
)

# One row per vote sent or contribution outcome; outlives the outbox and the pattern.
TABLE_DDL['community_activity'] = """CREATE TABLE IF NOT EXISTS community_activity (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    detail TEXT,
    recorded_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now'))
)"""
COMMUNITY_ACTIVITY_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS idx_community_activity_kind ON community_activity(kind)",
)

# The AdSieve server's sponsor list, display only: replaced whole by a sync and never read by detection or matching.
TABLE_DDL['community_sponsors'] = """CREATE TABLE IF NOT EXISTS community_sponsors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    aliases TEXT NOT NULL DEFAULT '[]',
    patterns INTEGER NOT NULL DEFAULT 0,
    seed INTEGER NOT NULL DEFAULT 0,
    keys TEXT NOT NULL DEFAULT '[]',
    fetched_at TEXT NOT NULL
)"""

TABLE_DDL['ad_scope_networks'] = """CREATE TABLE IF NOT EXISTS ad_scope_networks (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    signatures TEXT NOT NULL DEFAULT '[]',
    position INTEGER NOT NULL DEFAULT 0,
    added_in_version TEXT,
    retired INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'builtin' CHECK (source IN ('builtin', 'server'))
)"""

TABLE_DDL['ad_scope_platforms'] = """CREATE TABLE IF NOT EXISTS ad_scope_platforms (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    signatures TEXT NOT NULL DEFAULT '[]',
    position INTEGER NOT NULL DEFAULT 0,
    added_in_version TEXT,
    retired INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'builtin' CHECK (source IN ('builtin', 'server'))
)"""

# addressing_log: one row per detection/verification pass that judged a window,
# recording whether the effective addressing mode's contract was honored (random
# addressing mode A/B tracking). No FK on podcast_slug, as with ad_reviewer_log
# (see delete_podcast): it is an analytics trail that must not vanish or move to
# a different show when a slug is reused.
TABLE_DDL['addressing_log'] = """CREATE TABLE IF NOT EXISTS addressing_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    podcast_slug TEXT NOT NULL,
    episode_id TEXT NOT NULL,
    pass_name TEXT NOT NULL,
    configured_mode TEXT NOT NULL,
    effective_mode TEXT NOT NULL,
    windows_judged INTEGER NOT NULL,
    windows_compliant INTEGER NOT NULL,
    -- Yield and waste per pass (nullable: NULL = row predates yield
    -- recording, 0 = genuinely nothing). ads_proposed counts what the
    -- model returned before filtering; ads_kept is what survived; the
    -- three drop counters say why the rest were discarded.
    -- ads_dropped_invalid_ref is segment_ids-only by construction: an
    -- invented segment id is detectable, an invented timestamp is not.
    ads_proposed INTEGER,
    ads_kept INTEGER,
    ads_dropped_invalid_ref INTEGER,
    ads_dropped_out_of_window INTEGER,
    ads_dropped_too_long INTEGER
)"""

TABLE_DDL['llm_call_usage'] = """CREATE TABLE IF NOT EXISTS llm_call_usage (
    attempt_id TEXT PRIMARY KEY,
    logical_call_id TEXT,
    run_id TEXT,
    cleanup_run_id INTEGER,
    cleanup_pattern_id INTEGER,
    podcast_id INTEGER,
    episode_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    finalized_at TEXT,
    phase_key TEXT NOT NULL,
    invoking_pass INTEGER,
    window_label TEXT,
    provider_key TEXT NOT NULL,
    -- Account slot for per-account rate accounting; NULL reads as 'primary'.
    credential_slot TEXT,
    configured_model TEXT NOT NULL,
    returned_model TEXT,
    dispatch_latency_ms INTEGER,
    call_latency_ms INTEGER,
    input_tokens INTEGER,
    output_tokens INTEGER,
    cache_read_tokens INTEGER,
    cache_write_tokens INTEGER,
    reasoning_tokens INTEGER,
    cost_usd TEXT,
    cost_source TEXT,
    rate_snapshot TEXT,
    pricing_revision TEXT,
    state TEXT NOT NULL DEFAULT 'in_flight',
    -- SDK dispatches this attempt made, compatibility retries included, so
    -- manual request caps count outbound requests rather than ledger rows.
    dispatch_count INTEGER NOT NULL DEFAULT 1,
    -- Tokens reserved at dispatch (prompt estimate + max_tokens); the TPM
    -- cap reads this while the row is in flight and actual usage after.
    reserved_tokens INTEGER,
    -- Exception class name of a failed call; never a message.
    error_class TEXT
)"""

TABLE_DDL['systemone_call_diagnostics'] = """CREATE TABLE IF NOT EXISTS systemone_call_diagnostics (
    logical_call_id TEXT PRIMARY KEY,
    run_id TEXT,
    podcast_id INTEGER,
    episode_id TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ', 'now')),
    provider_key TEXT NOT NULL,
    credential_slot TEXT,
    configured_model TEXT NOT NULL,
    phase_key TEXT NOT NULL,
    window_label TEXT,
    logical_latency_ms INTEGER,
    outcome TEXT NOT NULL,
    reason TEXT,
    stage TEXT,
    diagnostics_json TEXT,
    FOREIGN KEY (podcast_id) REFERENCES podcasts(id) ON DELETE CASCADE
)"""

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

-- podcasts table (replaces config/feeds.json)
""" + TABLE_DDL['podcasts'] + """;

-- episodes table (replaces data/{slug}/data.json)
""" + TABLE_DDL['episodes'] + """;

-- episode_details table (transcript and ad data)
""" + TABLE_DDL['episode_details'] + """;

""" + TABLE_DDL['episode_feed_details'] + """;

""" + TABLE_DDL['episode_snap_stats'] + """;

""" + TABLE_DDL['episode_detection_markers'] + """;

""" + TABLE_DDL['episode_marker_refs'] + """;
""" + EPISODE_MARKER_REFS_INDEX_SQL + """;

""" + TABLE_DDL['deferred_upgrade_steps'] + """;

-- settings table (ad detection config, retention)
""" + TABLE_DDL['settings'] + """;

-- cumulative stats table (persists even after episodes are deleted)
""" + TABLE_DDL['stats'] + """;

-- system_settings table (for schema versioning and configurable settings)
""" + TABLE_DDL['system_settings'] + """;

-- ad_patterns table (learned ad patterns - NO FK to podcasts, survives content deletion)
""" + TABLE_DDL['ad_patterns'] + """;

-- pattern_corrections table (user corrections; conflicting entries cleaned up on reversal)
""" + TABLE_DDL['pattern_corrections'] + """;

""" + TABLE_DDL['processing_runs'] + """;
CREATE UNIQUE INDEX IF NOT EXISTS idx_processing_runs_active_episode
    ON processing_runs(podcast_id, episode_id)
    WHERE state IN ('running', 'cancel_requested');
CREATE INDEX IF NOT EXISTS idx_processing_runs_owner
    ON processing_runs(owner_pid, owner_pid_start)
    WHERE state IN ('running', 'cancel_requested');

""" + TABLE_DDL['upload_reservations'] + """;
CREATE UNIQUE INDEX IF NOT EXISTS idx_upload_reservations_active_target
    ON upload_reservations(podcast_id, scope, target_key)
    WHERE state IN ('reserved', 'prepared', 'publishing');
CREATE INDEX IF NOT EXISTS idx_upload_reservations_owner
    ON upload_reservations(owner_pid, owner_pid_start, state);

""" + TABLE_DDL['feed_subscriber_keys'] + """;
CREATE INDEX IF NOT EXISTS idx_feed_subscriber_keys_podcast
    ON feed_subscriber_keys(podcast_id, revoked_at);

""" + TABLE_DDL['api_tokens'] + """;

""" + TABLE_DDL['profiles'] + """;
""" + TABLE_DDL['device_tokens'] + """;
""" + TABLE_DDL['pairing_codes'] + """;
""" + TABLE_DDL['client_processing_requests'] + """;
""" + TABLE_DDL['client_events'] + """;
""" + TABLE_DDL['profile_follows'] + """;
""" + TABLE_DDL['client_feed_additions'] + """;
""" + ";\n".join(CLIENT_IDENTITY_INDEX_SQL) + """;

""" + TABLE_DDL['episode_downloads'] + """;
CREATE INDEX IF NOT EXISTS idx_episode_downloads_seen
    ON episode_downloads(last_seen_at);
CREATE INDEX IF NOT EXISTS idx_episode_downloads_dedupe
    ON episode_downloads(podcast_id, episode_id, client_ip, user_agent, last_seen_at);
CREATE INDEX IF NOT EXISTS idx_episode_downloads_client_ip
    ON episode_downloads(client_ip);
CREATE INDEX IF NOT EXISTS idx_episode_downloads_podcast
    ON episode_downloads(podcast_id, last_seen_at);
CREATE INDEX IF NOT EXISTS idx_episode_downloads_subscriber
    ON episode_downloads(subscriber_key_id);

""" + TABLE_DDL['ip_geo_cache'] + """;

""" + TABLE_DDL['provider_spend_reservations'] + """;
CREATE INDEX IF NOT EXISTS idx_provider_spend_provider_day
    ON provider_spend_reservations(provider, created_at, status);
CREATE INDEX IF NOT EXISTS idx_provider_spend_run
    ON provider_spend_reservations(run_id, status);

-- failover_events table (#806): audit log of provider failover triggers/cancels
""" + TABLE_DDL['failover_events'] + """;
CREATE INDEX IF NOT EXISTS idx_failover_events_created
    ON failover_events(created_at DESC);

-- pattern cleanup: LLM review runs and their suggestions for learned patterns
""" + TABLE_DDL['pattern_cleanup_runs'] + """;
""" + TABLE_DDL['pattern_cleanup_suggestions'] + """;
""" + TABLE_DDL['pattern_cleanup_checks'] + """;
""" + TABLE_DDL['pattern_cleanup_deleted_actions'] + """;
""" + TABLE_DDL['sponsor_cleanup_suggestions'] + """;
""" + ';\n'.join(PATTERN_CLEANUP_INDEXES + SPONSOR_CLEANUP_INDEXES) + """;

-- audio_fingerprints table (Chromaprint hashes for DAI-inserted ads)
""" + TABLE_DDL['audio_fingerprints'] + """;
""" + TABLE_DDL['audio_fingerprint_matches'] + """;
""" + ';\n'.join(FINGERPRINT_MATCH_INDEXES) + """;

-- known_sponsors table (master sponsor list - single source of truth)
""" + TABLE_DDL['known_sponsors'] + """;

-- sponsor_normalizations table (Whisper transcription fixes)
""" + TABLE_DDL['sponsor_normalizations'] + """;

-- processing_history table (audit log of all processing attempts)
""" + TABLE_DDL['processing_history'] + """;

CREATE INDEX IF NOT EXISTS idx_history_processed_at ON processing_history(processed_at DESC);
CREATE INDEX IF NOT EXISTS idx_history_podcast_episode ON processing_history(podcast_id, episode_id);
CREATE INDEX IF NOT EXISTS idx_history_podcast_episode_status ON processing_history(podcast_id, episode_id, status);
CREATE INDEX IF NOT EXISTS idx_history_episode_podcast ON processing_history(episode_id, podcast_id);
CREATE INDEX IF NOT EXISTS idx_history_status ON processing_history(status);
CREATE INDEX IF NOT EXISTS idx_history_is_stream ON processing_history(is_stream, processed_at DESC);

-- auto_process_queue table (queue for automatic episode processing)
""" + TABLE_DDL['auto_process_queue'] + """;

CREATE INDEX IF NOT EXISTS idx_queue_status ON auto_process_queue(status);
CREATE INDEX IF NOT EXISTS idx_queue_created ON auto_process_queue(created_at);
CREATE INDEX IF NOT EXISTS idx_queue_status_created ON auto_process_queue(status, created_at);
CREATE INDEX IF NOT EXISTS idx_queue_status_priority ON auto_process_queue(status, priority DESC, created_at);
CREATE INDEX IF NOT EXISTS idx_queue_status_updated ON auto_process_queue(status, updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_queue_pending_lane ON auto_process_queue(status, lane) WHERE lane IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_podcasts_slug ON podcasts(slug);
CREATE INDEX IF NOT EXISTS idx_podcasts_source_guid ON podcasts(lower(source_guid));
CREATE INDEX IF NOT EXISTS idx_podcasts_source_url ON podcasts(source_url);
CREATE INDEX IF NOT EXISTS idx_episodes_original_url ON episodes(original_url);
CREATE INDEX IF NOT EXISTS idx_episodes_podcast_id ON episodes(podcast_id);
CREATE INDEX IF NOT EXISTS idx_episodes_episode_id ON episodes(episode_id);
CREATE INDEX IF NOT EXISTS idx_episodes_podcast_episode ON episodes(podcast_id, episode_id);
CREATE INDEX IF NOT EXISTS idx_episodes_status ON episodes(status);
CREATE INDEX IF NOT EXISTS idx_episodes_created_at ON episodes(created_at);
-- Covers the feeds list counts, so they read the index and not every episode row
CREATE INDEX IF NOT EXISTS idx_episodes_feed_counts ON episodes(podcast_id, status, created_at, approval_pending_at);
CREATE INDEX IF NOT EXISTS idx_episodes_sb_next_check ON episodes(sb_next_check_at) WHERE sb_next_check_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_episodes_sb_waiting ON episodes(sb_state) WHERE sb_state IN ('waiting','probing');
CREATE INDEX IF NOT EXISTS idx_episodes_youtube_video_id ON episodes(youtube_video_id) WHERE youtube_video_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_episodes_approval_pending ON episodes(approval_pending_at) WHERE approval_pending_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_episodes_pending_recut ON episodes(pending_recut_at) WHERE pending_recut_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_episodes_activity_at ON episodes(COALESCE(processed_at, updated_at));
-- Covering indexes for the Add audio lookups over episodes that keep their original
CREATE INDEX IF NOT EXISTS idx_episodes_retained_by_processed ON episodes(processed_at, id, podcast_id, episode_id) WHERE original_file IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_episodes_retained_by_id ON episodes(id, podcast_id, processed_at, episode_id) WHERE original_file IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_episodes_retained_by_feed ON episodes(podcast_id, processed_at, id, episode_id) WHERE original_file IS NOT NULL;

-- Cross-episode training indexes (indexes on new columns created in migrations)
CREATE INDEX IF NOT EXISTS idx_patterns_sponsor_id ON ad_patterns(sponsor_id) WHERE is_active = 1;
CREATE INDEX IF NOT EXISTS idx_patterns_source ON ad_patterns(source, is_active);
CREATE INDEX IF NOT EXISTS idx_patterns_community_id ON ad_patterns(community_id) WHERE community_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_patterns_scope ON ad_patterns(scope, network_id, podcast_id) WHERE is_active = 1;
CREATE INDEX IF NOT EXISTS idx_patterns_cleanup_queued ON ad_patterns(cleanup_queued) WHERE cleanup_queued IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_fingerprints_pattern ON audio_fingerprints(pattern_id);
CREATE INDEX IF NOT EXISTS idx_corrections_pattern ON pattern_corrections(pattern_id);
CREATE INDEX IF NOT EXISTS idx_corrections_podcast_episode
    ON pattern_corrections(podcast_id, episode_id);
CREATE INDEX IF NOT EXISTS idx_sponsors_name ON known_sponsors(name) WHERE is_active = 1;
CREATE INDEX IF NOT EXISTS idx_normalizations_pattern ON sponsor_normalizations(pattern) WHERE is_active = 1;

-- model_pricing table (LLM model cost rates)
""" + TABLE_DDL['model_pricing'] + """;

CREATE UNIQUE INDEX IF NOT EXISTS idx_model_pricing_match_key ON model_pricing(match_key);

-- token_usage table (per-model cumulative LLM token usage)
""" + TABLE_DDL['token_usage'] + """;

""" + TABLE_DDL['ad_reviewer_log'] + """;
CREATE INDEX IF NOT EXISTS idx_ad_reviewer_log_episode ON ad_reviewer_log(episode_id);
CREATE INDEX IF NOT EXISTS idx_ad_reviewer_log_podcast ON ad_reviewer_log(podcast_id);

-- audio_cue_templates (per-feed user-defined ding/stinger templates, #350)
-- mfcc_blob: float32 little-endian, shape (n_frames, n_coeffs) row-major.
--   Frames are 25 ms / 10 ms hop @ sample_rate Hz. n_coeffs stored separately.
-- pcm_blob: raw captured window, int16 little-endian mono @ pcm_sample_rate.
--   Source of truth so a template can be re-derived if MFCC params change or
--   exported as a lossless WAV. Nullable for rows imported without raw PCM.
-- scope: 'podcast' (this feed) or 'network' (all feeds sharing network_id).
--   No 'global' tier -- a cue only matches a show using the exact same sound.
""" + TABLE_DDL['audio_cue_templates'] + """;
CREATE INDEX IF NOT EXISTS idx_cue_templates_feed ON audio_cue_templates(podcast_id, enabled);
CREATE INDEX IF NOT EXISTS idx_cue_templates_scope ON audio_cue_templates(scope, network_id, podcast_id) WHERE enabled = 1;

-- cue_detections (per-cue telemetry, #350 follow-up). One row per template cue
-- the matcher surfaced for an episode, with the match score and how detection
-- used it (snap / pair / none) plus the user's review verdict. Advisory only:
-- nothing here changes the cut list; it lets the user judge a feed's cues and
-- tune thresholds. Rows for an episode are replaced on reprocess.
""" + TABLE_DDL['cue_detections'] + """;
CREATE INDEX IF NOT EXISTS idx_cue_detections_episode ON cue_detections(episode_id);
CREATE INDEX IF NOT EXISTS idx_cue_detections_feed ON cue_detections(podcast_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_cue_detections_template ON cue_detections(template_id);

-- Cached result of the on-demand "find recurring sounds" scan (#350 follow-up).
-- The scan decodes the whole episode and is slow (90s+ on a long show), so it
-- runs in a background thread and the API polls this row instead of blocking
-- the request past the proxy timeout. One row per (feed, episode).
""" + TABLE_DDL['cue_candidate_scans'] + """;

-- cue_threshold_scans: cached result of the on-demand threshold-suggest sweep.
-- Mirrors cue_candidate_scans but stores a suggestion dict instead of candidates.
-- The sweep runs in a background thread; the API polls this row.
""" + TABLE_DDL['cue_threshold_scans'] + """;

-- cue_candidate_dismissals (2.44.0). Feed-wide "not a cue" feedback: one row
-- per dismissed sound. fingerprint stores a JSON array of fpcalc -raw ints for
-- the dismissed span; the candidate scan suppresses matching candidates.
""" + TABLE_DDL['cue_candidate_dismissals'] + """;
CREATE INDEX IF NOT EXISTS idx_cue_dismissals_podcast
    ON cue_candidate_dismissals(podcast_id);

-- cue_cross_episode_scans: cached result of the cross-episode body scan (D1b, #350).
-- Keyed by (podcast_id, episode_set_hash) where episode_set_hash is the sha256
-- of the sorted episode-id list (hex). Stores candidates in target-episode
-- coordinates plus an echo of the episode set so the UI can seed the template flow.
""" + TABLE_DDL['cue_cross_episode_scans'] + """;

-- cue_window_optimize_scans: cached result of the per-template window optimizer (D2a, #350).
-- Keyed by template_id alone (the optimizer is per-template, not per-episode). Stores the
-- proposed window and per-episode peak scores so the UI can offer a one-click apply.
""" + TABLE_DDL['cue_window_optimize_scans'] + """;

-- podping_hosts (2.80.0): every feed-URL domain seen sending a Podping on the
-- Hive chain, not only domains matching a local feed. Lets a feed report
-- whether its host pings at all, which a bundled list would get wrong as
-- hosts adopt Podping over time (#579).
""" + TABLE_DDL['podping_hosts'] + """;
CREATE INDEX IF NOT EXISTS idx_podping_hosts_last_seen
    ON podping_hosts(last_seen_at DESC);

-- llm_call_usage: append-only per-provider-attempt LLM call ledger.
-- Downstream checkpoints write one row per attempt and derive counters
-- from it in the same transaction.
""" + TABLE_DDL['llm_call_usage'] + """;
""" + TABLE_DDL['systemone_call_diagnostics'] + """;
CREATE INDEX IF NOT EXISTS idx_systemone_call_diagnostics_created
    ON systemone_call_diagnostics(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_systemone_call_diagnostics_episode
    ON systemone_call_diagnostics(podcast_id, episode_id);
CREATE INDEX IF NOT EXISTS idx_llm_call_usage_run ON llm_call_usage(run_id);
CREATE INDEX IF NOT EXISTS idx_llm_call_usage_episode ON llm_call_usage(podcast_id, episode_id);
CREATE INDEX IF NOT EXISTS idx_llm_call_usage_provider_model ON llm_call_usage(provider_key, configured_model);
CREATE INDEX IF NOT EXISTS idx_llm_call_usage_created ON llm_call_usage(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_llm_call_usage_state ON llm_call_usage(state);
CREATE INDEX IF NOT EXISTS idx_llm_call_usage_provider_slot_created ON llm_call_usage(provider_key, credential_slot, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_llm_call_usage_logical ON llm_call_usage(logical_call_id);

-- addressing_log: per-pass addressing-mode compliance samples (random
-- addressing mode A/B tracking). Aggregated per effective_mode by
-- Database.get_addressing_stats for the Stats page.
""" + TABLE_DDL['addressing_log'] + """;
CREATE INDEX IF NOT EXISTS idx_addressing_log_episode ON addressing_log(episode_id);
CREATE INDEX IF NOT EXISTS idx_addressing_log_podcast ON addressing_log(podcast_slug);

""" + TABLE_DDL['ad_scope_networks'] + """;
""" + TABLE_DDL['ad_scope_platforms'] + """;
""" + TABLE_DDL['community_pattern_snapshots'] + """;
""" + TABLE_DDL['community_outbox'] + """;
""" + COMMUNITY_OUTBOX_INDEX_SQL + """;
""" + TABLE_DDL['pattern_cut_log'] + """;
""" + ";\n".join(PATTERN_CUT_LOG_INDEX_SQL) + """;
""" + TABLE_DDL['community_activity'] + """;
""" + ";\n".join(COMMUNITY_ACTIVITY_INDEX_SQL) + """;
""" + TABLE_DDL['community_sponsors'] + """;
""" + TABLE_DDL['gpodder_pushed'] + """;
""" + TABLE_DDL['abs_podcasts'] + """;
""" + TABLE_DDL['abs_pushed'] + """;
""" + TABLE_DDL['abs_pending_trims'] + """;
""" + TABLE_DDL['stream_listeners'] + """;
""" + ";\n".join(STREAM_LISTENERS_INDEX_SQL) + """;
""" + TABLE_DDL['stream_runs'] + """;
""" + ";\n".join(STREAM_RUNS_INDEX_SQL) + """;
""" + TABLE_DDL['listening_progress'] + """;
""" + TABLE_DDL['listening_statistics'] + """;
""" + TABLE_DDL['listening_items'] + """;
""" + TABLE_DDL['listening_totals'] + """;
""" + TABLE_DDL['listening_sessions'] + """;
""" + TABLE_DDL['listening_session_parts'] + """;
""" + TABLE_DDL['listening_rollups'] + """;
""" + TABLE_DDL['listening_rolled_ids'] + """;
""" + TABLE_DDL['listening_wraps'] + """;
""" + TABLE_DDL['listening_up_next'] + """;
""" + TABLE_DDL['listening_up_next_state'] + """;
""" + ";\n".join(LISTENING_INDEX_SQL) + """;
"""
