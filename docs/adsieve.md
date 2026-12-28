# AdSieve (Beta)

[< Docs index](README.md) | [Project README](../README.md)

How a MinusPod instance receives, votes on, and submits ad patterns through AdSieve.

---

## Contents

- [What it is](#what-it-is)
- [Your choice](#your-choice)
- [What is sent and what is never sent](#what-is-sent-and-what-is-never-sent)
- [Privacy and retention](#privacy-and-retention)
- [The instance ID](#the-instance-id)
- [The server URL](#the-server-url)
- [Receiving patterns](#receiving-patterns)
- [Voting](#voting)
- [On the Patterns page](#on-the-patterns-page)
- [Statistics](#statistics)
- [Submitting your own patterns](#submitting-your-own-patterns)
- [The send queue and the rate limit](#the-send-queue-and-the-rate-limit)
- [Your own patterns are protected](#your-own-patterns-are-protected)
- [Sharing tiers](#sharing-tiers)
- [The server](#the-server)
- [Retired settings and endpoints](#retired-settings-and-endpoints)
- [Feedback](#feedback)

## What it is

MinusPod learns patterns for each instance: ad text and audio fingerprints that
detect repeat ads without asking a model again. AdSieve (Beta) lets instances
share these patterns. It replaces Community patterns, which were bundled with the app and
are no longer supported.

Patterns from AdSieve are AdSieve patterns. Patterns you created or imported are
your own patterns. More shared patterns can lower LLM costs, and MinusPod can run
[without an LLM](llm-providers.md#running-without-an-llm).

AdSieve is a separate project with its own server and data. It is not affiliated with, endorsed by, or connected to SponsorBlock, and it does not use or contribute to SponsorBlock's database. MinusPod's SponsorBlock support for YouTube feeds is a separate feature that communicates directly with the SponsorBlock server.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/adsieve-overview-dark.svg">
  <img alt="Several MinusPod instances submit approved patterns up to the AdSieve server and sync AdSieve patterns back down, while your own patterns stay on each instance" src="images/adsieve-overview-light.svg">
</picture>

Each pattern shows its source as a chip: see [On the Patterns page](#on-the-patterns-page).

Watch the choice, voting, Protect from sync, sharing, and the statistics. The portrait cut and the file are in [Videos](videos/README.md).

https://github.com/user-attachments/assets/c1a6ef71-b01b-4ba0-ac44-57a8b2269aa7

## Your choice

The first time the app loads, it prompts you to choose what this instance should do with
AdSieve. Nothing is preselected, and nothing is sent until you answer.

| Choice | What happens |
|---|---|
| Receive patterns | The instance downloads AdSieve patterns without an instance ID. Show lookups send a short hash prefix of the show GUID. |
| Receive and contribute | The instance also votes on patterns and submits your own. It generates an instance ID, which requires secret encryption to be set up. |
| Neither | The instance does not contact AdSieve. Patterns already on it continue to work. |

Closing the prompt with its close button or Escape counts as Neither, and it
does not return. Clicking outside it does nothing. An instance that already
contains AdSieve patterns, or has synced before, sees a prompt that explains that AdSieve has a
new server.

You can change the choice later under Settings, AdSieve:

- From Neither, or from no answer, to either receiving choice, the next sync
  downloads every pattern again.
- From Receive and contribute to another choice, votes and submissions that
  have not been sent are discarded. The instance ID is retained.
- To Neither, new requests stop, and a request in progress may finish. Patterns on the instance remain.

## What is sent and what is never sent

A sync request includes no instance ID and nothing that names your feeds.
MinusPod does not follow redirects from the AdSieve server.

- A submission sends the pattern text, intro and outro variants, average
  duration, sponsor with aliases, language, category, MinusPod version, and the
  tier with its network ID, ad platform ID, or show GUID.
- A vote sends the vote and its reason.
- Submissions and votes include the instance ID.

The following are never sent:

- Feed names and feed URLs.
- Episode IDs.
- Podcast titles, except where one appears inside pattern text you chose to
  submit.
- Local pattern IDs.
- Patterns learned from SponsorBlock data (source `sponsorblock`). That data is licensed CC BY-NC-SA 4.0, so the readiness check rejects these patterns. They are never queued, and the sender fails one that reaches it anyway. Pattern Cleanup sends their text to the LLM provider you configured, not to AdSieve.

Text is cleaned on your instance, checked again by the server, and checked a
third time on your instance before an incoming pattern is stored.

## Privacy and retention

What the server sees and retains, from the server's own
[privacy page](https://github.com/ttlequals0/AdSieve/blob/main/docs/privacy.md).

| Topic | What happens |
|---|---|
| IP address | The server sees your instance's IP address on every write (submit, vote) and on the quota read. It stores only a salted hash, first truncating the IPv6 address to its /48. One network counts once for strikes and daily caps. The app never stores or logs the raw address. |
| Reads | Sync, show lookups, the sponsor list, and stats include no instance ID. A show lookup sends a 4-character hash prefix of the show GUID. |
| Instance ID | Writes include it. The server stores only a hash of it. |
| Show tier | A show-tier submission names the show by its GUID and ties it to your instance ID. The review step confirms this before you send. |
| Active patterns | Kept, with their hashed IDs, until removed. |
| Removed patterns | Kept, including the text, so the same text cannot be submitted again. A withdrawn pattern is kept too, and its text can be submitted again. |
| Hidden items | Writes from a shadowbanned submitter are stored hidden and deleted after 90 days. |
| Backups | Private, kept for 30 days. |
| Takedown | Deletes the text and keeps only a hash, so the same text is still rejected. Cached sync pages can serve the text for up to 5 minutes. An instance that already synced it retains it until its next sync. |
| Public mirror | Active patterns, without writer IDs or IP hashes, are published on a `data` branch and replaced on each export. |

## The instance ID

The instance ID is a random private ID, generated when you choose Receive and
contribute and the instance has none. It is stored like the other secrets, so
secret encryption must be set up. The server retains only a hash of it (see
[Privacy and retention](#privacy-and-retention)).

- Settings shows a public ID, which is a hash of the instance ID. Show reveals
  the instance ID itself, and Copy copies it.
- To use the same identity on another instance, copy the ID and paste it into
  Use an existing ID on the other instance.
- Pasting replaces the current ID, and the old ID cannot be recovered unless you
  copied it first. There is no button to generate a new random ID.
- API tokens cannot read or set the instance ID. Only a signed-in session can.

Keep the ID private. Anyone who has it can vote and submit as you.

## The server URL

The Server URL points to the public AdSieve server (Default). In Settings, Server URL, you can
point the instance to a self-hosted copy.

- The URL must use HTTPS. Plain HTTP is accepted only for localhost and
  loopback addresses.
- API tokens cannot change it.
- Settings prompts you to confirm before saving a different server.
- A redirect from the server is treated as a failed request.
- Changing it downloads the patterns again at the next sync. Patterns the
  new server does not list are removed then, except those you protected or
  edited.
- Changing the host also discards votes and submissions that have not been sent
  and clears the instance ID. It drops Receive and contribute to Receive only,
  so nothing is submitted to the new server under the old identity. Choosing
  Receive and contribute again creates a new ID.

## Receiving patterns

With either receiving choice, the instance syncs daily (Default) or weekly,
at its own random time. Settings shows the last sync, the next sync, and the last
error.

- A failed sync is retried after one hour. After three failures in a row, the wait
  increases to 2 hours, then 6 hours, and never exceeds the sync interval.
- After a rate limit, the retry waits for the time the server specifies.
- A retry after a pattern failed to apply resumes from the saved position.
- A pattern that this MinusPod cannot accept is skipped and counted, without a retry.
  It is tried again only when the server changes it or a MinusPod update changes
  the rules that rejected it. The next sync after such an update is a full one.
- A sync stops and counts as failed after 1000 pages or 30 minutes.
- Sync now starts a sync immediately. It is limited to 6 per hour.
- A delta sync fetches changes since its saved position and saves progress as
  pages are applied. An interrupted full sync starts again from the beginning.

A full sync reads the entire catalog and removes patterns that the server no longer
lists. The following trigger one:

- The first sync, including the first sync after Neither.
- Changing the categories under What to sync.
- A change in the languages of your subscribed feeds.
- Changing the server URL.
- Remove all while receiving is enabled.
- The server indicating that the instance's position is too old.
- A full sync that failed.
- A pattern that could not be placed because its network or ad platform is not
  yet on this instance.

A full sync skips removals that would delete more than half of your unprotected
AdSieve patterns.

### The network sponsor list and totals

With either receiving choice, each sync also copies two read-only items:

- The sponsor list contains each sponsor the server has an accepted pattern for (name, aliases, pattern count, built-in seed list flag).
- The network totals cover patterns, sponsors, shows, active users, and patterns added per day. A submitter is any instance that has sent a pattern or a vote. An active user is a submitter who has, or ever had, an accepted pattern or a kept vote.

Rules:

- They are for display and the export check only. Detection, matching, Pattern Cleanup, and your known sponsors never read them.
- They are fetched after a completed sync, at most once per hour per server, so Sync now follows the same window. A failed or canceled sync does not fetch them, and a failed fetch is retried at the next sync without failing the sync. Changing the server URL hides the stored copy until the next sync fetches from the new server.
- A new list replaces the old list in full only after it passes validation: at most 2000 sponsors, names up to 60 characters, up to 20 aliases each. A failed, malformed, or oversized response leaves the previous list in place.
- Nothing is requested with Neither. The per-day list in the totals covers the server's last seven UTC days, oldest first; a response with a malformed day is not stored.
- The Patterns export check uses the list. A sponsor on it (by name or alias, ignoring case) is not reported as new. When your spelling is close to the network's, the warning suggests the network's spelling.
- `GET /api/v1/community-patterns/network-sponsors` and `GET /api/v1/community-patterns/network-stats` serve the stored copy. Each returns a `status` of `ok`, `sync_off`, or `not_fetched`.

### Filters

- Language. Patterns are retained in the languages of your subscribed feeds, or every
  language if any feed has no fixed language or you have no feeds. An existing
  pattern outside them is disabled.
- Categories. Changes under What to sync take effect at the next sync.
  Unchecked categories are disabled without deleting their patterns.
  Checking them again restores them.
- Tier. A pattern is stored only when its network, ad platform, or show exists
  on this instance. Show patterns are requested by hash prefix at each sync and
  when a show is first added.
- Character rules. Incoming patterns pass the same text checks as a submission.
- Size rules. MinusPod retains the first 5 distinct variants of a side, dropping any
  variant that is 95 percent similar to one already kept, then checks only those. The following are
  rejected first:
  - a side with more than 500 variants
  - a side with more than 35,000 characters in total
  - a variant that is not text or is over 3,500 characters
  - a pattern text over 3,500 characters

### Removals and takedowns

When the server removes a pattern, the instance deletes its copy, with two
exceptions:

- A pattern you protected from sync or edited remains with its text and a badge
  that says AdSieve removed it.
- A pattern removed as a takedown is always disabled, even if protected.

### Safety

- Your own patterns are never changed by a sync.
- Before a sync that changes anything, MinusPod saves a copy of the AdSieve
  patterns, retaining the latest three (Default: 3). Settings lists them under Sync
  history with a Restore button. See
  [Configuration](configuration.md#adsieve-beta).
- A copy saved from a different server than the one currently configured, or while a
  server change was waiting for its first full sync, cannot be restored. A copy saved before
  this check existed restores unless a server change is waiting.
- Remove all AdSieve patterns deletes every AdSieve pattern, including protected ones,
  and the saved sync history. While receiving is enabled, the patterns
  download again at the next sync.
- Use AdSieve patterns to find ads disables matching. The patterns remain and
  are labeled Not used.
- A pattern you edit is marked Edited and retains your text. A sync records the
  server's version beside it.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/adsieve-sync-dark.svg">
  <img alt="A sync fetches changes, applies the local-pattern fence, saves a copy, updates AdSieve patterns and feeds matching, with restore as a side path from the saved copy" src="images/adsieve-sync-light.svg">
</picture>

### Episode processing

A server that is down or rate limiting never blocks or delays episode
processing. Syncs, votes, and submissions run in the background.

When you receive or contribute, System health shows an AdSieve row with the mode
and any rate limit, version pause, or unreachable server. Expand it for
reachability, the last sync and its changes, and how many items wait to send. The
row is not part of the overall health badge.

- When the System health panel is open and the last check is over 5 minutes old,
  MinusPod sends a single request to the server's `/health/ready` (at most once
  every 5 minutes per worker process). That route also queries the server's
  database. Closing the panel or collapsing System status stops the checks.
- After an outage, the state remains "not reachable" until the next successful sync
  or send, or until the panel is opened.
- The status read waits at most 5 seconds. A slower check finishes in the
  background, and the next read shows it. The check allows 4 seconds for connecting,
  headers, and body. A body that arrives in drips can overshoot by one more 4
  seconds, and a DNS lookup has no timeout of its own. A sync request waits
  up to 20 seconds per socket operation and 60 seconds in total, so a slow server
  can read as timed out here and reachable after a sync.
- The row reads reachable only when the server returns 200 with status "ready",
  or when a sync or send completes with a 2xx response. No response, a 5xx, or a
  response that is not ready shows as not reachable, with one of the following reasons:
  "could not connect", "timed out", "the server answered 503" (or another 5xx
  status), "the server's database is not answering", "unexpected health
  response", "the server reports it is not healthy", or "the server address is not
  valid". MinusPod writes the reason, never the server.
- A rejected or rate-limited response leaves the row and its check time unchanged.
  The hourly contract check can mark the server not reachable but never reachable.
- Nothing is sent before you choose a receiving option or while the server has
  you rate-limited. The row then shows the last known state.

## Voting

Voting requires Receive and contribute. Each AdSieve pattern has an upvote and a
downvote button. Pressing the active one undoes the vote.

- A downvote prompts for a reason from a fixed list: false positive, wrong
  sponsor, not an ad, contaminated text, or other.
- A downvote disables the pattern on this instance, and it remains disabled across
  syncs.
- Confirming an ad match that came from an AdSieve pattern sends an upvote. A
  vote that you cast earlier remains as it was.
- A thumbs-up on an episode confirms its cut ads and upvotes each AdSieve
  pattern that matched them, once per pattern. The following send no vote: an ad already
  confirmed, a thumbs-up with Confirm all cuts and dismiss held ones deselected, a
  thumbs-down, and clearing a rating.
- Marking a match as a false positive offers a downvote, sent only if you accept.
- API tokens may cast votes with `POST /api/v1/patterns/{id}/vote`.

Votes go through the [send queue](#the-send-queue-and-the-rate-limit), so a slow
or unreachable server does not fail a vote.

## On the Patterns page

- Each pattern shows a source chip: Local, Imported, SponsorBlock, or AdSieve. The Source filter lists All, Local, AdSieve, Imported, and SponsorBlock. A SponsorBlock pattern has no Share or vote controls, and bulk Share skips it and counts it as not ready. The desktop table has a Source column.
- State badges sit beside the chip: Edited for an AdSieve pattern you changed, a removal badge when AdSieve removed a pattern you protected or edited, Submitted or Submitted as a variant, and Rejected by AdSieve. Not used appears while the matching switch is off. Waiting for review marks a pattern that [Pattern Cleanup](pattern-cleanup.md#fix-new-patterns-automatically) has not yet reviewed; it is excluded from matching and sharing until the review has run.
- An AdSieve pattern has upvote and downvote buttons and a Protect from sync button that turns into Unprotect. On a narrow card, the label shortens to Protect; the accessible name remains Protect from sync.
- A pattern you protected from sync continues to match when the matching switch is off.

### The Share button

- Looks like: the AdSieve icon and the word Share. Its full name, shown as a tooltip and read by screen readers, is Share to AdSieve.
- Where: the Patterns page header beside Import and Export, and the send button on the Share tab of a pattern's editor.
- Header button: runs Check readiness on the patterns in the current filtered list, then opens the review step (the bulk flow).
- Share tab button: sends that one pattern and reads Sharing... in the meantime. After submission, the button is gone and the tab shows the result.
- Header button by choice: with Receive and contribute, it opens the flow. With Receive patterns, Neither, or no answer yet, it opens a short explanation with a button to Settings, AdSieve.
- The Share tab appears only with Receive and contribute, for your own patterns and AdSieve patterns you edited.
- Nothing is sent automatically. The header button only checks and opens the review; nothing is sent until you press Send there. The Share tab button sends only that pattern, only when you press it, and is disabled while Details edits are unsaved.

## Statistics

The Stats page has an AdSieve section that uses records on this
instance. Nothing is sent to compute it, and it ignores the date and podcast
filters.

- With Neither, or before a choice, it shows a single sentence and a link to Settings.
- With Receive patterns, it hides the vote and contribution numbers and indicates
  that contributing is disabled.

| Statistic | Source |
|---|---|
| Ads cut by AdSieve patterns, time saved, share of pattern matches, top 5 sponsors | A log of cut ads. Each ad is recorded once, with the pattern's source and sponsor as they were when it was cut. A subsequent sync, downvote, or removal of the pattern does not change it. The time is the length of the cut ads. The share is the number of cut ads matched by an AdSieve pattern, out of the total cut ads matched by any pattern. |
| Patterns synced, by category, matched here and never matched | The AdSieve patterns currently held. Matched means at least one match since the date the counts start. Never matched means no match on record at any date, so a pattern that matched only before that date is in neither count. |
| Upvotes sent, downvotes sent, downvote reasons | A ledger of votes that the server accepted. Each send counts once, so these are sends over time, not the current state: changing an upvote to a downvote adds one downvote and keeps the upvote. Undoing a vote counts nothing. An upvote that counted a duplicate submission is included. |
| Patterns you contributed | The same ledger, split into published, variant, counted as an upvote, and rejected. |
| Protected, edited, and removed by the server since | The AdSieve patterns you kept: protected from sync, edited after their last sync, and the ones the server has since removed. |

The ad counts and the number of patterns matched are lifetime totals from the
date the counts start:

- Deleting an episode, its audio, a feed, or a pattern, or performing retention cleanup, does
  not lower them. A deleted episode's or feed's rows lose the link to it, so the
  log retains no feed or episode identifier.
- A reprocessed episode retains its rows until the rerun saves new markers, which
  are matched to the old rows, so the same ad is not counted twice. If an episode's
  audio was deleted and the episode is processed again, its ads are counted again.
- The log contains one small row per cut ad and is never pruned.
- The ledger is retained when you change your choice or the server URL, but vote and
  contribution numbers show only while Receive and contribute is selected.

Counting starts at the upgrade to 2.104.2. The ledger starts from the vote and
contribution result that each pattern held then, so a vote changed before the upgrade
counts as its last value, and a vote still waiting to send counts when it sends.
Ads cut earlier are not counted because those cuts did not record the pattern's
source. The Stats page shows the start date. The data comes from
`GET /api/v1/stats/adsieve`.

## Submitting your own patterns

Submitting requires Receive and contribute. Your own patterns, both local and imported,
and AdSieve patterns you edited can be submitted.

A pattern from a local feed is never offered for sharing: the readiness check lists it as not ready, and a submission for it is rejected. The feed is the pattern's own feed, or, when none is recorded, the feed of the episode it was learned from. A global pattern with no recorded feed remains eligible. Exporting to a file, votes, and receiving are unaffected. The readiness preview on an instance without Receive and contribute does not flag local feeds.

Two ways to share:

- One pattern: open it on the Patterns page and choose its Share tab. It checks readiness when you open it, shows exactly what would be sent, preselects the narrowest tier, and enables the Share button. After submission, the tab shows the state and when it was sent. Unsaved edits on the Details tab disable Share until you save.
- Several at once: press Share (Share to AdSieve) in the Patterns page header (Export reaches the same flow). It runs Check readiness over the patterns in the current list, refreshes the AdSieve catalog, then opens the review and Send. Send takes up to 50 patterns at a time.

Both use the same readiness rules, review of the exact fields, tier choice, and send queue, and both send an edited AdSieve pattern as a variant of its original.

- Editing the sponsor or its aliases in the Share tab or the review step reruns the readiness check with your values, and Share or Send sends them. The saved sponsor does not change.
- A version pause or a rate limit shows its notice and disables Share in the tab and Send in the review step.

Steps of the bulk flow:

1. The readiness check lists patterns as ready, ready with warnings, or rejected. See
   [Configuration](configuration.md#what-the-readiness-check-looks-at). The Ready
   and Ready with warnings groups each have a checkbox, both checked at first.
   Deselect one to omit it from the review. Submit requires at least one group.
2. Submit to AdSieve tries to update the catalog, checks again, then opens the
   review. If the sync fails, the check uses the catalog already on this instance.
3. Review the cleaned text, variants, other fields, duplicate comparison, and
   sharing tier. The narrowest tier is preselected. You can edit the sponsor for
   this submission only. A match with an AdSieve pattern at 95 percent or more (a
   duplicate, counted as an upvote) or 75 to 94 percent (a variant) shows the
   matched pattern's sponsor, a short excerpt, the similarity, and a View pattern
   link.
4. Review with cleanup first asks your Pattern Cleanup model to review the
   listed patterns, up to 1000, in consecutive runs of 50 with a progress line.
   It requires an LLM provider; System One is unsupported. Approve or reject
   suggestions, then check again before sending. An approved suggestion remains
   listed with an Undo button. See [Pattern Cleanup](pattern-cleanup.md).
5. Confirm each pattern, then press Send, up to 50 at a time. Changed fields and
   hand edits require confirmation again. For a long list, a bar above the cards has:
   - Filter by tier, which narrows the list.
   - Select all, which selects every listed pattern up to the 50 per send.
   - Clear selection.
   - Share all at, which sets one tier on every listed pattern that allows it.
     Selected patterns remain selected.

Results appear for each pattern as they arrive:

| Result | Meaning |
|---|---|
| Published | The pattern is now in AdSieve. |
| Variant published | It was close to an existing pattern and was added as a variant. If AdSieve did not keep some of your variants, the result lists them as "N variants not kept by AdSieve". Each is listed with its side, position, and a reason. Reasons include an exact copy of another variant, too short to match on, no words, too few words, or no words in common with the pattern text. |
| Counted as an upvote | AdSieve already had it, so your copy counted as an upvote. |
| Rejected | AdSieve rejected it. The reasons are shown. |
| Queued | It waits in the send queue. |

MinusPod checks for results for about two minutes. Rows still waiting are then sent in the background, and System health shows how many are waiting. If MinusPod cannot check the results, the step indicates this, and the rows are still sent.

- A pattern sends at most 5 intro and 5 outro variants.
- An AdSieve pattern that you have not edited is never submitted.
- An edited AdSieve pattern can be submitted as a variant of the original, keeping its sponsor and language. An edit too close to the original is rejected.
- A rejected pattern can be fixed and submitted again.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/adsieve-share-dark.svg">
  <img alt="One pattern goes through the readiness check, tier choice and your approval on your instance, then the server gates, publishing and later moderation" src="images/adsieve-share-light.svg">
</picture>

## The send queue and the rate limit

Submissions and votes wait in a queue and are delivered one at a time by a background sender. Before sending a submission, it reads the catalog changes since the last sync (one request, no show lookups) and checks the pattern against the latest catalog.

- A failed attempt is retried after 1 minute, 5 minutes, 30 minutes, 2 hours,
  and 6 hours, and every 6 hours after that.
- When the server rate limits the instance, the sender holds every vote and
  submission until the time the server specifies. The status bar shows an AdSieve
  rate limit message; dismissing it hides only the message. Syncs continue.
- Send still works during a hold: submissions are checked as usual, queued, and
  sent in order when the hold ends or Retry now ends it. Pressing Send twice for
  a pattern keeps one queued submission, and an upvote given during a hold waits
  the same way. If AdSieve limits the instance again, the rest wait for the next
  hold.
- Retry now, beside that message in the status bar, Settings, System health, and
  the export review step, ends the hold early and sends what is waiting. It requires
  Receive and contribute. If AdSieve still limits the instance, its next response
  restarts the hold.
- Finished and failed rows are deleted after 30 days.
- MinusPod reads the server's `/health` at sync time and before a send, at most
  once per hour. This MinusPod expects API version 0.19.0.
  - A different major version, or a minor version older than expected, pauses
    submitting and voting, and Settings explains why. Patterns still sync. Queued
    items wait untouched and send once the versions match.
  - A newer minor version, any patch version, a server that reports no version,
    and an unreachable server never pause.

## Your own patterns are protected

A sync can change only patterns whose source is AdSieve, and the database rejects
any sync write to your own patterns, whether learned, imported, or learned from SponsorBlock. The two are never
merged: deduplication, promotion, merge suggestions, learning, and file import keep
them separate. Protect from sync preserves an AdSieve pattern's text and variants. A
pattern you submitted that comes back from the server is skipped, so it never
creates a second copy.

## Sharing tiers

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/adsieve-tiers-dark.svg">
  <img alt="The four sharing tiers from narrowest to widest: show, network, ad platform and all" src="images/adsieve-tiers-light.svg">
</picture>

| Tier | Holds | Reaches |
|---|---|---|
| Show | Intros, outros, recaps, self promo, and host reads for one show | Instances with that show |
| Network | Patterns for one publisher's shows | Feeds from that network |
| Ad platform | Patterns for one ad-insertion service | Feeds on that platform |
| All | Sponsor reads that air on any show | Every instance, filtered locally by language |

The readiness check returns, for each ready pattern, the tiers it can use and
the narrowest that fits:

- Intros, outros, recaps, interactions, and self promos can use only Show.
- A cross promo never uses All.
- A feed with no source GUID has no Show tier.
- A feed whose network was typed by hand has no Network tier.
- A feed with no listed platform detected or selected has no Ad platform tier.
- A pattern with no usable tier is rejected with the reason.

The app starts with built-in scope lists and refreshes the network and ad platform
lists during a sync. Retired scopes remain valid for incoming patterns but are not
offered for new submissions.

Sponsor tags, podcast tags, and the tag vocabulary no longer exist. A received
pattern applies wherever its tier allows. Tags stored earlier remain in the
database, unused. After the upgrade to contract 0.16.0, an AdSieve pattern you
have not edited is reapplied once the next time the server sends it, which
resets a category, sponsor, or scope you changed on it. Text edits and disabled
patterns are preserved.

## The server

| Topic | What happens |
|---|---|
| Where it runs | On a hosted server. The address is the Server URL setting, so you can point an instance to a self-hosted copy. |
| A submission | It must pass gates on shape, characters, length, language, category, sponsor name, personal data, and duplicates. A pattern that passes is published immediately. There is no approval queue. A pattern that fails is rejected with reasons. |
| Duplicates | Your instance compares first. An exact duplicate counts as an upvote, and a close one is sent as a variant of the original. Variants are never merged into a live pattern. |
| Votes and strikes | Three counted downvotes remove a pattern. One instance counts once, and instances on one network (an IPv4 address or an IPv6 /48) count once. A submitter can withdraw their own pattern. An admin can restore a pattern and lock it against strikes. |
| Retention | See [Privacy and retention](#privacy-and-retention). |
| Abuse limits | Daily caps limit submissions and votes per submitter and per network. The server can shadowban an instance ID or an IP hash. |

The server is open source: [ttlequals0/AdSieve](https://github.com/ttlequals0/AdSieve).
Its terms (community ID, created, show hash) are in its
[glossary](https://github.com/ttlequals0/AdSieve/blob/main/docs/glossary.md), its
design in
[docs/design.md](https://github.com/ttlequals0/AdSieve/blob/main/docs/design.md),
and its status in
[docs/status.md](https://github.com/ttlequals0/AdSieve/blob/main/docs/status.md).
From version 0.3.0, the public server publishes at most 5 variants on a side. A
pattern with more is still read (see Size rules).

## Retired settings and endpoints

- The `community_sync_cron` setting is retired. The sync schedule is the
  Sync setting, daily or weekly (`frequency` in the API). A config import that
  contains `community_sync_cron` lists it as skipped and changes nothing.
- `PUT /api/v1/settings/community-sync` rejects `cron` and `enabled`. Use
  `frequency` and `consent`.
- `POST /api/v1/community-patterns/sync` starts a sync.
- The bundled community pattern files and the tools that built their index are
  removed. AdSieve patterns already in your database remain and continue to match.

The routes and fields are listed in [API & Webhooks](api-and-webhooks.md):
`/settings/community-sync`, `/settings/community-sync/instance-id`,
`/community-patterns/sync`, `sync-status`, `all`, `submit`, and `outbox`,
`/patterns/{id}/vote`, the additions to `/patterns/preview-export`, the
`patternIds` field of the cleanup run, `adsieveEditState`, `adsieveVoteOffer`,
and `patternServer` on the status routes.

## Feedback

AdSieve is in beta. If something here is unclear, incorrect, or missing, open an issue in the
[MinusPod issue tracker](https://github.com/ttlequals0/MinusPod/issues) and
choose the General feedback form.

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
