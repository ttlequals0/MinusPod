# Configuration Import / Export

Export global settings and feed configuration as JSON for import into the same or another installation. It does not move the database, episodes, processing history, learned patterns, cue templates, audio, or cached artwork.

The JSON export includes configured provider and SMTP credentials, webhook secrets, the global feed-auth key, and private feed source URLs. Protect the file like a password store.

Listening data synced by playback apps is included per profile, in a `listening` section that holds one entry for each username. Importing a 2.x export, which has a single listening section, adds that data to the first profile. If the file would exceed 10 MiB, the export omits shared items, then statistics if it is still too large. It lists them under `omitted` and omits `libraryId`, so the apps resend their data to the server that imports the file.

Not included: the administrator sign-in password, subscriber keys, encryption salt, runtime state, and media assets. The AdSieve choice, instance ID, server state, and schedule slot belong to the instance and are not exported. Neither are the [Culvert](culvert.md) settings: the on/off switch, the relay server, the address values, and any pending secret rotation. An import never enables Culvert or moves an address between installs. Files that a setting may reference, such as locally stored media, are not copied. The [media address](security-and-storage.md#media-address-and-feed-keys), the switch that sends it feed keys, and the origin that the switch was enabled for belong to this instance's delivery layer. An export omits them, and an import never sets them. A feed's `mediaAddressOverride` is exported and imported with the feed. The secret of a device feed key is never exported.

Import re-encrypts provider and SMTP credentials with the destination installation's encryption key. An unreadable source credential or unavailable destination encryption prevents import.

Import offers three scopes: global settings and feeds, global settings only, or feeds only. For feeds only, choose all feeds or a selection. The selected changes are previewed before they are applied. Preview and import do not dispatch test webhooks or email notifications.

- Import merges selected values, preserves omitted values and destination-only feeds, and never deletes feeds.
- Feed identity conflicts and invalid settings stop the import.
- A subscribed feed's source URL is trimmed, and any space, other whitespace, or control character left inside it is percent-encoded (`f x.xml` becomes `f%20x.xml`). Everything else, including the host name and existing escapes, is kept as written. A URL that an older version stored with a space still imports.
- The preview becomes stale if a destination setting in the import or selected feed configuration changes, or another import completes. Create a new preview before applying.

gPodder sync and Audiobookshelf sync are always disabled, and a warning is shown if the file had one enabled. If the imported gPodder server or username differs from the destination and the file contains no password, the saved gPodder password is removed with a warning. The same applies to the Audiobookshelf server and API key. Audiobookshelf's per-feed exclude switch is part of each feed's configuration.

An import can move a provider, Whisper, System One, or SMTP server, or the AdSieve server, to a different host. Without a new key for it, the import removes the saved key and returns a warning. A host differs in scheme, host name, or port; a path-only change does not count. The preview marks each such setting with `clearsCredential: true`, and the UI shows "stored key will be cleared". For the AdSieve server, the saved instance ID is removed, and contribute consent drops to receive only.

A key that comes from an environment variable cannot be removed. When such a key would follow the move (`OPENAI_API_KEY`, `OLLAMA_API_KEY`, `SYSTEMONE_API_KEY`, or `WHISPER_API_KEY`) and the file does not supply its own, the server setting is left as it was. A warning is shown. The preview marks it with `blockedByEnvCredential: true`. A server that comes from an environment variable is compared as it is in use, so an import of the same host changes nothing.

The file format is versioned independently of the MinusPod application version. Newer unsupported file formats are rejected. Unknown setting names are shown in the preview and skipped, including the retired `community_sync_cron`.

Missing settings leave the destination unchanged. Null clears credentials or resets a supported nullable override; it is invalid for other non-nullable settings. Nullable overrides are:

- `verification_model`, `chapters_model`, `secondary_provider`, and `failover_llm_provider`
- `llm_timeout_seconds`, `llm_max_retries`, `secondary_llm_timeout_seconds`, `secondary_llm_max_retries`, `failover_llm_timeout_seconds`, `failover_llm_max_retries`, and `failover_whisper_max_attempts`
- `detection_reasoning_budget` and `detection_reasoning_level`, with corresponding `verification_`, `reviewer_`, `chapter_boundary_`, and `chapter_title_` settings
- `ollama_num_ctx`
- `audio_replacement_sound_enabled` and `audio_mp3_stream_copy_enabled`

Credentials set through environment variables may remain active after a database credential is cleared.

- Audio output choices include their nullable feed overrides. Null resets a global choice to its default or clears a feed override back to inheritance. Omitted fields preserve destination values, including in older exports.
- Feed duration limits export as `min_duration_seconds` and `max_duration_seconds`, in seconds. Null clears a limit. Import rejects nonfinite, negative, or reversed limits.
- `pattern_cleanup_model`: null inherits the detection model, an empty string means the model was explicitly cleared and must be selected before a run, and a nonempty string selects that model.
- Stage tunables export their effective values, using null only when the effective value is null. Nullable feed overrides can still inherit global defaults.

System One tuning profiles are imported as partial field updates.

- Fields absent from an older export retain their destination values, and provider profiles not present in the import are retained.
- A profile-level null resets that profile to its defaults. Nullable threshold or limit fields with null retain their documented inherited or unlimited meaning.
- Fields for the System One reviewer tuning removed in 2.103.1 are accepted in older exports and ignored.

See [System One](system-one.md#independent-tuning-profiles).

Each feed exports its processing mode flags, including `direct_enabled` for [Direct mode](workflows.md#processing-modes), and `device_added`, the marker of a feed that a paired device added. `added_by_profile_id` is not exported, and neither are follows.

- Import sets `direct_enabled` like the other mode flags. Only a subscribed feed can be direct, and any other feed type stops the import.
- A feed with `device_added` set is created with the marker, so it retains the public-only fetch rules. See [Feeds that a paired device adds](security-and-storage.md#feeds-that-a-paired-device-adds).
- An export without `device_added`, including a file from 2.x, imports as a feed that an administrator added.
- An import never removes the marker from a feed that has it. An administrator lifts it by changing the feed's source address.
- A feed that an import adds is followed by the first profile, as a feed added in the web UI is.

YouTube feeds export with feed type `youtube`. Their feed settings are `youtube_source_kind`, `youtube_source_id`, and `youtube_include_shorts`, along with the overrides `yt_process_delay_minutes_override`, `yt_probe_attempts_override`, `yt_probe_interval_minutes_override`, `yt_llm_fallback_override`, `yt_ceiling_llm_fallback_override`, `yt_llm_on_top_override`, `yt_captions_override`, `yt_hide_private_override`, and `yt_transcribe_override`.

- Import rejects these keys on any other feed type and verifies that the source matches the feed's `youtube://` identity.
- The Settings > YouTube values export like other global settings, and the Data API key follows the credential rules above.
- The proxy URL is not exported because it may contain credentials. The yt-dlp status fields and the cookies file are never exported.

## UI and API

Open Settings > Data and security > Data management > Configuration import and export. Acknowledge that the file contains credentials before downloading it. To restore settings, select a JSON file and scope, review the affected setting names and feeds, then apply the import. Feed-refresh warnings appear after the settings are saved.

| Endpoint | Purpose |
|---|---|
| `GET /api/v1/system/config-backup` | Download runtime configuration, including configured credentials |
| `POST /api/v1/system/config-import/preview` | Validate and preview a document and selected scope |
| `POST /api/v1/system/config-import` | Apply the same document and scope using its preview token |

Both POST requests take `document` and `scope` (`everything`, `global`, or `feeds`). For `feeds`, pass `selectedFeeds` to choose specific feed slugs; omit it to select all feeds in the file. Apply also requires the `previewToken` returned by preview. Requests are limited to 10 MiB and require authentication and the usual CSRF header.

An [API token](api-and-webhooks.md#api-tokens) can download the export but cannot preview or apply an import; those require a signed-in session. Export checks that the complete configuration fits an import request, including its selection and preview token. An oversized export fails explicitly and omits no feeds.

`/api/v1/system/config-export` remains a redacted diagnostic export and is not a configuration restore file.
