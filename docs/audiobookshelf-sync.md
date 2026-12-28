# Audiobookshelf sync

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)

Send your MinusPod feeds to an Audiobookshelf podcast library.

---

## Contents

- [What it does](#what-it-does)
- [Requirements](#requirements)
- [Set it up](#set-it-up)
- [Server URL rules](#server-url-rules)
- [Excluding a feed](#excluding-a-feed)
- [What gets sent and what is skipped](#what-gets-sent-and-what-is-skipped)
- [The episode limit](#the-episode-limit)
- [When it runs](#when-it-runs)
- [Changing the feed address or key](#changing-the-feed-address-or-key)
- [Local or remote addresses](#local-or-remote-addresses)
- [Changing the episode limit](#changing-the-episode-limit)
- [Deleting a feed](#deleting-a-feed)
- [Podcasts that already exist](#podcasts-that-already-exist)
- [Changing the server or library](#changing-the-server-or-library)
- [Status and troubleshooting](#status-and-troubleshooting)
- [Security](#security)
- [API](#api)
- [Limits](#limits)

## What it does

Sync runs one way, from MinusPod to Audiobookshelf, and is disabled by default (Default: off).

- The first time an episode of a feed finishes processing after you enable sync, MinusPod creates that feed as a podcast in the library that you chose. The podcast is created with Audiobookshelf's auto-download enabled, and its feed URL is the MinusPod feed URL.
- MinusPod then asks Audiobookshelf to download each finished episode from MinusPod.
- Audiobookshelf also checks the feed on its own schedule, like any podcast app. The podcast is set to check hourly, and Audiobookshelf automatically downloads at most 3 new episodes per check.
- Episodes processed before you enabled sync are not sent.

The settings and actions are also available in the REST API; see [API](#api).

## Requirements

- An Audiobookshelf API key that belongs to an admin user. **Test connection** reports a key whose user is not an admin.
- A feed address that Audiobookshelf can reach. Sync is blocked when the feed address is unset or points to `localhost`, a loopback address, or `0.0.0.0`. Set it to the public or LAN address of this instance in the setup screen, in Settings, or with `BASE_URL`. See [Environment Variables](environment-variables.md). A saved address applies without a restart; after changing `BASE_URL` in `.env`, run `docker compose up -d`. The panel always shows the reason for a blocked feed address. A background pass records it only when there is something to send.
- If MinusPod is at a private address, Audiobookshelf's SSRF filter must allow the MinusPod host, or Audiobookshelf cannot fetch the feed or the audio. See [Audiobookshelf in Finding Feeds & Usage](feeds-and-usage.md#audiobookshelf).
- A server URL that follows the [URL rules](#server-url-rules).

## Set it up

1. Make sure the feed address is set (see [Requirements](#requirements)).
2. In Audiobookshelf, create an API key for an admin user.
3. Open Settings, General, Integrations, Audiobookshelf sync.
4. Enter the **Server URL** (for example, `https://abs.example.com`) and the **API key**.
5. Select **Save**. The **Test connection** and library list use the saved values, so save before you test.
6. Select **Test connection**. A successful result reads "Connected. The server accepted the API token and has N podcast libraries."
7. Under **Library**, choose the **Podcast library**. When the library has more than one folder, choose the **Folder** as well. A library with a single folder is filled in for you.
8. Under **Feeds to sync**, select the types to send: **Subscribed** (Default: on), **YouTube** (Default: on), and **Local** (Default: off). A recents feed is never sent.
9. Set **Max episodes to keep in Audiobookshelf**, 0 to 1000 (Default: 0). 0 keeps all episodes. MinusPod sends this limit when it creates a podcast, but Audiobookshelf 2.18 and later (up to 3.0, the latest checked) ignore it there and create the podcast without a limit. To send it to existing podcasts, use the next option. Audiobookshelf applies a limit only to episodes it finds with its own feed check, not to episodes sync sends.
10. Decide on **Update the limit on existing podcasts** (Default: off). See [Changing the episode limit](#changing-the-episode-limit).
11. Enable **Apply the episode limit to synced episodes** (Default: off) if synced episodes should count as well. This deletes files in Audiobookshelf. Only confirmed deliveries count. See [The episode limit](#the-episode-limit).
12. Decide on **Remove from Audiobookshelf when a feed is deleted** (Default: off). See [Deleting a feed](#deleting-a-feed).
13. Turn on **Enable Audiobookshelf sync** (Default: off) and select **Save**. Enabling sync records the start time; only episodes that finish after it are sent.

Disabling and re-enabling sync records a new start time. Episodes that finished while sync was disabled are not sent.

**Clear API key** removes the saved key. Select **Sync now** to run a pass immediately; it is available once sync is enabled and set up, with no unsaved changes.

## Server URL rules

- HTTPS is accepted for any host.
- Plain HTTP is accepted only for `localhost`, a literal private or loopback IP address such as `http://192.168.1.20:13378`, or a host name that resolves only to private addresses. The form warns when the URL starts with `http://` because the API key is transmitted unencrypted.
- The URL must not include a username or password, a query string, or a fragment.
- Redirects are not followed. If a server redirects, for example from http to https, it is reported. Enter the final URL.
- Changing the server URL requires re-entering the API key in the same save, so a saved key is never sent to a different server.

## Excluding a feed

When sync is enabled, each feed's settings include an **Audiobookshelf** row with the **Exclude from sync** switch. An excluded feed is not created in Audiobookshelf, and none of its episodes are sent. The same switch is the `audiobookshelfSyncExcluded` field of the feed API.

## What gets sent and what is skipped

An episode is sent when all of the following conditions hold:

- Its feed is one you selected under **Feeds to sync**, is not excluded, and is not awaiting deletion.
- The episode is processed, its processed audio file exists, and it finished after sync was enabled.
- It is not awaiting approval.
- It is not hidden by the feed's title filters.
- Audiobookshelf neither has it nor has it queued for download. MinusPod compares the enclosure URL of each episode in the podcast with the MinusPod episode address.
- MinusPod has not handed it over before.

A skipped episode is picked up on a subsequent pass when it stops being skipped, for example after you approve it.

An episode that Audiobookshelf later deletes, for instance under **Max episodes to keep in Audiobookshelf**, or that MinusPod deletes to apply that limit, is not sent again because MinusPod remembers what it handed over.

The podcast is created with the feed title (or your title override), author, description, language, artwork, and feed URL. Its folder under the chosen library folder is named after the feed title. Characters that a file system rejects are replaced, and the name is truncated to 100 characters. If Audiobookshelf rejects that name, MinusPod retries with the feed slug added in parentheses.

## The episode limit

Audiobookshelf applies a podcast's episode limit only when its scheduled feed check downloads an episode. Synced episodes never trigger it, so a podcast can exceed its limit.

With **Apply the episode limit to synced episodes** enabled (Default: off), MinusPod applies the limit after the episodes that it sent have arrived in Audiobookshelf. It deletes the oldest episodes over the limit, along with their audio files, as Audiobookshelf does. Only episodes that MinusPod sent count toward the limit and are deleted.

- Each podcast's limit in Audiobookshelf counts, not the number in MinusPod. Set it in the podcast's settings in Audiobookshelf. A podcast without a limit there, or with 0, keeps everything.
- The limit applies to synced podcasts while their feed and feed type are enabled. Only confirmed deliveries count. Existing and queued episodes remain unchanged.
- Earlier versions counted existing episodes and deliveries together. MinusPod skips those records when applying the limit. It still remembers them to prevent duplicate uploads.
- Episodes are sorted by publish date, with the oldest first. Episodes without a publish date are neither counted nor deleted. Listening progress is ignored.
- Episodes that sync has just delivered are not deleted, even if they are older than the rest. All episodes delivered since the limit was last applied to the podcast are protected together. The next delivery ends that protection.
- The podcast's latest episode is never deleted because Audiobookshelf's feed check would download it again.
- Protected episodes can leave a podcast above its limit until the next delivery, for example, when more episodes arrive at once than the limit allows.
- MinusPod waits while the podcast has queued or running downloads and checks again on the next pass. At most 50 episodes per podcast are deleted in one pass; the rest follow on the next.
- Enabling the option deletes nothing immediately. A podcast already over its limit is brought down the next time sync delivers an episode to it.
- The user of the API key needs the delete permission in Audiobookshelf.
- Each deleted episode is written to the MinusPod log.

If a podcast cannot be fully read, nothing is deleted from it. A failure delays only that podcast, with the [retry delays](#status-and-troubleshooting) of the sync. Other podcasts and new episodes continue as usual.

## When it runs

An enabled instance runs a pass about once a minute on the leader worker. A pass with nothing to do makes no requests to Audiobookshelf and does not take the lock. **Sync now** runs a pass immediately and ignores the retry delay.

A pass:

1. Removes or updates podcasts for deleted feeds, changed feed URLs, and, when you enabled that, a changed episode limit.
2. Creates missing podcasts and sends episodes that Audiobookshelf does not have. The library's podcast list is fetched at most once per pass.
3. With **Apply the episode limit to synced episodes** enabled, applies the limit to podcasts whose sent episodes have arrived. While such a podcast still has downloads, each pass asks Audiobookshelf about it once.

The result of a manual run reads, for example, "Synced: 2 podcasts added, 5 episodes sent, 1 podcast updated." or "Nothing to sync."

## Changing the feed address or key

When the feed address (`BASE_URL` or the saved address) or the feed key changes, the feed URL of every podcast that MinusPod created changes. The same happens when authenticated feeds are enabled or disabled. The next pass rewrites the feed URL in Audiobookshelf to the new URL. You do not need to change anything in Audiobookshelf. With authenticated feeds enabled, each feed URL in Audiobookshelf contains your feed key, and the section shows a warning.

## Local or remote addresses

Under **Feed addresses**, **Addresses to send to Audiobookshelf** is **Local addresses** (Default) or **Remote addresses (Culvert)**. The remote choice appears only while [Culvert](culvert.md) is on. With remote addresses, the feed and episode URLs handed to Audiobookshelf are the Culvert ones, and sync does not require a feed address to be set. Audiobookshelf must be able to reach the relay.

- Changing the choice updates the feed URL of podcasts already created at the next pass.
- When Culvert is off or has no usable address, a target set to remote creates, fixes, and removes nothing, and shows a warning. It does not fall back to local addresses. Turn Culvert on, or choose local addresses.

## Changing the episode limit

**Update the limit on existing podcasts** (Default: off) sends **Max episodes to keep in Audiobookshelf** to the podcast sync manager for both created and adopted podcasts. Without it, MinusPod sends the number only in the request that creates a podcast. Audiobookshelf 3.0.0 ignores it there and starts every new podcast without a limit, so enable this option if you want the number to take effect.

- MinusPod remembers the number it last sent to each existing podcast and sends the current one when the two differ. Turning the switch on therefore updates every podcast that has never received the number, and a newly created or adopted podcast is updated on the next pass. 0 is sent as well and removes the limit.
- **Sending a number overwrites a limit you set for that podcast in Audiobookshelf.** MinusPod does not check the value in between, so a limit you change in Audiobookshelf afterward remains until you change the number in MinusPod.
- Turning the switch off stops the updates and leaves the limits in Audiobookshelf as they are. If you change the number while it is off, the new number is sent when you turn it on again.
- Excluded feeds, feeds of a type that is not selected, and feeds waiting for deletion are skipped. They are updated if they are synced again.

The limit does not remove episodes immediately. Audiobookshelf 3.0.0 checks it only after downloading an episode that its own scheduled feed check found, and then removes the oldest episode. An episode sent by MinusPod does not trigger that cleanup. To apply the limit to synced episodes, see [The episode limit](#the-episode-limit).

## Deleting a feed

- With **Remove from Audiobookshelf when a feed is deleted** disabled (Default: off), deleting a feed in MinusPod leaves its podcast in Audiobookshelf unchanged. MinusPod forgets that it created the podcast.
- With **Remove from Audiobookshelf when a feed is deleted** enabled, the next pass removes the podcast's library entry. Downloaded files are never deleted.
- A feed that was never created in Audiobookshelf, for example one that was excluded or of a type that was not selected, has no entry to remove. A feed that is excluded when it is deleted keeps its entry, even if its podcast was created earlier. A feed whose type was deselected after its podcast was created still has the entry removed.

## Podcasts that already exist

Before creating a podcast, MinusPod checks the chosen library for one with the same feed URL. It compares the URL, ignoring the scheme and host case, a trailing slash, and the `key` value. If a match is found, it is adopted rather than duplicated. Episodes the podcast already has are not sent again.

If you delete a podcast in Audiobookshelf, it is recreated, and its eligible episodes are sent the next time one of the feed's episodes finishes. Episodes that MinusPod already handed over are not sent again.

## Changing the server or library

MinusPod remembers which podcasts it created, the episode limit it sent to them, and which episodes it handed over. Changing the server URL or the library clears that memory. The old server and library remain unchanged. On the next pass, MinusPod treats everything as new. It adopts a podcast with the same feed URL in the new library, creates the rest, then sends episodes that finished after sync was enabled. Changing only the folder does not clear it.

## Status and troubleshooting

The status line under the settings shows the last result. It reads "Never synced", "Last sync 3m ago: 4 podcasts, 40 episodes" (the counts are what MinusPod handed over), or the last error. In the API, the state is one of:

| State | Meaning |
|---|---|
| off | Sync is not enabled. |
| blocked | A setting is missing or invalid. A reason is shown. |
| error | The last pass failed. |
| pending | Enabled and set up, with no completed pass yet. The page refreshes every 5 seconds. |
| idle | The last pass finished without error. |

Reasons shown when blocked:

| Message | Fix |
|---|---|
| Enter the server URL and API key and choose a library. | Complete and save the form. |
| The server URL is not valid. | Correct the URL. See the [URL rules](#server-url-rules). |
| Set BASE_URL to the public address of this server. | Set the feed address. See [Requirements](#requirements). |
| The saved API key cannot be read. Enter it again. | The stored key cannot be decrypted, for example after the secret key changed. Enter the key again and save. |

Errors shown after a failed pass:

| Message | Cause | Fix |
|---|---|---|
| Audiobookshelf refused the API key. | The key is wrong, revoked, or its user is not an admin. | Create a key for an admin user, enter it, and save. |
| Could not reach the server. Retrying. | Network error, timeout, or a 429 or 5xx response. | Check the server and URL. MinusPod retries. |
| The server redirected the request. Use its final URL. | The server responded with a redirect. | Save the final URL. |
| The server rejected the request. | Audiobookshelf responded with 400, for example when creating the podcast folder. | Check the library folder and the Audiobookshelf log. |
| Audiobookshelf could not find the item. Retrying. | An item vanished mid-pass. | None. The next pass recovers. |
| The library no longer exists. Choose another. | The library or folder was removed in Audiobookshelf. | Choose a library again and save. |
| Could not apply the episode limit to a podcast. Retrying. | A podcast could not be read, or an episode could not be deleted. Sending episodes is not affected. | None at first. If it persists, check the Audiobookshelf log. |
| Audiobookshelf refused to delete an episode. The API key user needs the delete permission. | The user of the API key may not delete. | Give the user the delete permission in Audiobookshelf, then select **Sync now**. |
| A sync is already running. | **Sync now** while another pass holds the lock. | Wait and try again. |

An error for one feed does not stop the others. It is recorded as the error code followed by the feed slug, and the status shows the message above.

Retries:

- After an unreachable server or a server error, MinusPod retries with an increasing delay, regardless of whether anything else changed. The delays are 1 minute, 5 minutes, 30 minutes, 2 hours, then every 6 hours. A pass with no error resets the delay.
- A refused key, a redirect, an unreadable saved key, and a missing library stop the schedule. Saving the settings clears the error and lets it run again. **Sync now** runs a pass immediately.

**Test connection** has its own messages:

- "The server URL is not valid."
- "The server does not offer the Audiobookshelf API. Check the server URL."
- "Could not reach the server. Check the URL and that the server is running."
- "The server returned HTTP N."

Test connection requires the saved server URL and API key, or the values in the request. A saved key is not sent to a changed server.

## Security

- The API key is stored encrypted and is not written to logs. No API response contains it; responses report only `apiKeyConfigured`. The key cannot be stored while secret encryption is unavailable.
- A configuration export includes the key like the other saved credentials, so keep the file private. A configuration import always arrives with sync disabled, and the saved key is removed when the imported server differs and the file contains no key. See [Configuration Import / Export](configuration-import-export.md).
- The key is sent only to the configured server, as a bearer token on each request.
- An [API token](api-and-webhooks.md#api-tokens) can read and change these settings and run a sync.
- With authenticated feeds enabled, the feed key is part of each feed URL stored in Audiobookshelf and of each episode URL sent.

## API

| Route | Use |
|---|---|
| `GET /api/v1/settings/audiobookshelf` | Read the settings, `status`, and `defaults`. |
| `PUT /api/v1/settings/audiobookshelf` | Update settings. `apiKey` is write-only. |
| `POST /api/v1/settings/audiobookshelf/test` | Test the server and key. Always 200; read `ok`. |
| `GET /api/v1/settings/audiobookshelf/libraries` | List podcast libraries and their folders. |
| `POST /api/v1/settings/audiobookshelf/sync` | Run a pass now. |

Details are covered in [API & Webhooks](api-and-webhooks.md). A feed's `audiobookshelfSyncExcluded` is part of the feed's GET and PATCH.

## Limits

- The project has not tested this against every Audiobookshelf version. It uses Audiobookshelf's library, podcast, and item APIs, so changes there may break it.
- Sync is one-way. MinusPod does not bring listening progress or anything else back from Audiobookshelf.
- The recents feed is not synced because its episodes belong to their own feeds.
- Episodes that Audiobookshelf already has are identified by the enclosure URL. An episode stored under a different URL is treated as new.
- Timing: MinusPod checks for work about once a minute, and Audiobookshelf downloads from its own queue, so an episode may take longer than that to appear.
