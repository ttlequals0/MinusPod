# Configuration Import / Export

Export global settings and feed configuration as JSON for import into the same or another installation. It does not move the database, episodes, processing history, learned patterns, cue templates, audio, or cached artwork.

The JSON export contains configured provider and SMTP credentials, webhook secrets, the global feed-auth key, and private feed source URLs. Protect the file like a password store. The administrator sign-in password, subscriber keys, encryption salt, runtime state, and media assets are not included. Import re-encrypts provider and SMTP credentials with the destination installation's encryption key. An unreadable source credential or unavailable destination encryption prevents import.

Import offers three scopes: global settings and feeds, global settings only, or feeds only. For feeds only, choose all feeds or a selection. It previews the selected changes before applying them. Import merges selected values, preserves omitted values and destination-only feeds, and never deletes feeds. Feed identity conflicts and invalid settings stop the import. A subscribed feed's source URL is trimmed, and any space, other whitespace or control character left inside it is percent-encoded (`f x.xml` becomes `f%20x.xml`). Everything else, including the host name and existing escapes, is kept as written, so a URL that an older version stored with a space still imports.

The preview becomes stale if a destination setting in the import or selected feed configuration changes, or another import completes. Create a new preview before applying.

The file format is versioned independently of the MinusPod application version. Unknown setting names are shown in preview and skipped. This includes the retired `community_sync_cron`. The AdSieve choice, instance ID, server state and schedule slot belong to the instance and are not exported. Newer unsupported file formats are rejected. Missing settings leave the destination unchanged. Null clears credentials or resets a supported nullable override; it is invalid for other non-nullable settings. Nullable overrides are:

- `verification_model`, `chapters_model`, `secondary_provider`, and `failover_llm_provider`
- `llm_timeout_seconds`, `llm_max_retries`, `secondary_llm_timeout_seconds`, `secondary_llm_max_retries`, `failover_llm_timeout_seconds`, `failover_llm_max_retries`, and `failover_whisper_max_attempts`
- `detection_reasoning_budget` and `detection_reasoning_level`, with corresponding `verification_`, `reviewer_`, `chapter_boundary_`, and `chapter_title_` settings
- `ollama_num_ctx`
- `audio_replacement_sound_enabled` and `audio_mp3_stream_copy_enabled`

System One tuning profiles are imported as partial field updates. Fields absent from an older export keep their destination values, and provider profiles not present in the import are retained. A profile-level null resets that profile to its defaults; nullable threshold or limit fields with null keep their documented inherited or unlimited meaning. Fields for the System One reviewer tuning removed in 2.103.1 are accepted in older exports and ignored. See [System One](system-one.md#independent-tuning-profiles).

`pattern_cleanup_model` has three states: null inherits the detection model, an empty string means the model was explicitly cleared and must be selected before a run, and a nonempty string selects that model. Stage tunables export their effective values, using null only when the effective value is null. Nullable feed overrides can still inherit global defaults. Credentials set through environment variables may remain active after a database credential is cleared.

Configuration import and export do not copy files that a setting may reference, such as locally stored media. Preview and import do not dispatch test webhooks or email notifications.

Audio output choices include their nullable feed overrides. Null resets a global
choice to its default or clears a feed override back to inheritance. Omitted
fields preserve the destination values, including imports from older exports.

Feed duration limits export as `min_duration_seconds` and `max_duration_seconds`, in seconds. Null clears a limit; omitted fields preserve destination values. Import rejects nonfinite, negative, or reversed limits.

YouTube feeds export with feed type `youtube`. Their feed settings are `youtube_source_kind`, `youtube_source_id`, `youtube_include_shorts`, and the overrides `yt_process_delay_minutes_override`, `yt_probe_attempts_override`, `yt_probe_interval_minutes_override`, `yt_llm_fallback_override`, `yt_ceiling_llm_fallback_override`, `yt_llm_on_top_override`, `yt_captions_override`, `yt_hide_private_override` and `yt_transcribe_override`. Import rejects these keys on any other feed type and checks that the source matches the feed's `youtube://` identity. The Settings > YouTube values export like other global settings, and the Data API key follows the same credential rules described above. The proxy URL is not exported because it may carry credentials. The yt-dlp status fields and the cookies file are never exported.

## UI and API

Open Settings > Data and security > Data management > Configuration import and export. Acknowledge that the file contains credentials before downloading it. To restore settings, select a JSON file and scope, review the affected setting names and feeds, then apply the import. Feed-refresh warnings appear after the settings are saved.

| Endpoint | Purpose |
|---|---|
| `GET /api/v1/system/config-backup` | Download runtime configuration, including configured credentials |
| `POST /api/v1/system/config-import/preview` | Validate and preview a document and selected scope |
| `POST /api/v1/system/config-import` | Apply the same document and scope using its preview token |

Both POST requests take `document` and `scope` (`everything`, `global`, or `feeds`). For `feeds`, pass `selectedFeeds` to choose specific feed slugs; omit it to select all feeds in the file. Apply also requires the `previewToken` returned by preview. Requests are limited to 10 MiB and require authentication and the usual CSRF header. An [API token](api-and-webhooks.md#api-tokens) can download the export but cannot preview or apply an import; those need a signed-in session. Export checks that the complete configuration fits an import request, including its selection and preview token. An oversized export fails explicitly; no feeds are omitted.

The existing `/api/v1/system/config-export` endpoint remains a redacted diagnostic export. Its output is not a configuration restore file.
