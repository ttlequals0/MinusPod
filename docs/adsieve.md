# AdSieve (Beta)

[< Docs index](README.md) | [Project README](../README.md)

How MinusPod instances will share and receive ad patterns through AdSieve, and
what already works in 2.104.

---

## Contents

- [What it is and its status](#what-it-is-and-its-status)
- [How it works for you](#how-it-works-for-you)
- [What is shared](#what-is-shared)
- [Sharing tiers](#sharing-tiers)
- [The server](#the-server)
- [Feedback](#feedback)

## What it is and its status

MinusPod learns patterns on each instance: ad text and audio fingerprints that
catch a repeat ad without asking a model again. AdSieve (Beta) is the feature
that lets instances share those patterns. It replaces Community patterns, which
are deprecated and no longer supported. The shared patterns are called AdSieve
patterns. AdSieve sync is the service MinusPod will use to send and receive
them.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/adsieve-overview-dark.svg">
  <img alt="Several MinusPod instances share approved patterns up to the AdSieve server and sync AdSieve patterns back down, while local patterns stay on each instance" src="images/adsieve-overview-light.svg">
</picture>

Status in MinusPod 2.104:

- Syncing from the old bundled community set has ended.
- The AdSieve sync client is not in the app yet. It comes in a later release.
- Patterns already on your instance keep working.
- 2.104 ships the groundwork: the readiness check with sharing tiers,
  protection for your own patterns, sync history and restore, the Use AdSieve
  patterns to find ads switch, and the rule that your own patterns and AdSieve
  patterns are never merged.

Feedback on the design is welcome before it ships. See [Feedback](#feedback).

## How it works for you

### In 2.104

Your own patterns are protected, both learned and imported. A sync can only
change patterns whose source is AdSieve, and the database refuses any sync
write to the rest. Your own patterns and AdSieve patterns are never merged:
deduplication, promotion, merge suggestions, learning and file import keep
them apart. You can also mark an AdSieve pattern
Protect from sync, and it keeps its text and variants.

Matching can be turned off. Switch off Use AdSieve patterns to find ads and
AdSieve patterns stop being used for text matching, audio matching and the
known-sponsor hint. They stay on your instance and are labelled Not used. A
pattern you protected from sync keeps matching. The change applies from the
next episode.

Sync history and restore are ready. Before a sync that changes anything,
MinusPod saves a copy of the AdSieve patterns. It keeps the newest three by
default, and the number is a setting from 1 to 3. Settings lists the copies
under Sync history with a Restore button. Restore brings back removed
patterns, undoes edits and removes patterns the sync added. Restored patterns
keep their ids when those ids are still available.
See [Configuration](configuration.md#adsieve-beta).

Remove all AdSieve patterns deletes every AdSieve pattern, protected ones
included, and the saved sync history too, so Restore cannot bring them back.

The readiness check works today. On the Patterns page, open Export and pick
Check readiness. MinusPod lists which patterns are ready, which are ready with
warnings and which are rejected, with reasons, and shows the tiers each ready
pattern can use. It sends nothing and writes no file. The endpoint is
`POST /api/v1/patterns/preview-export` in [API & Webhooks](api-and-webhooks.md).
Ready means the pattern passed local checks. Submission and server validation
are not connected yet.

### Planned

Getting patterns. The first time you use the feature the app asks you to
choose: receive only, receive and contribute, or neither. Nothing is
preselected, and no request goes to the server before you answer. AdSieve sync
then fetches changes since the last sync, daily or weekly. Reads carry no ID.
A pattern the server removes is deleted locally unless you protected it.

Sharing your own. After the readiness check you choose a tier for each pattern
and confirm each pattern one by one. Nothing is sent until you do. An optional
cleanup pass can review the selection first when an LLM provider is set up.

Voting. You can upvote or downvote an AdSieve pattern. A downvote also turns
the pattern off on your instance and keeps it off across syncs.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/adsieve-share-dark.svg">
  <img alt="One pattern goes through the readiness check, tier choice and your approval on your instance, then the server gates, publishing and later moderation" src="images/adsieve-share-light.svg">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/adsieve-sync-dark.svg">
  <img alt="A sync fetches changes, applies the local-pattern fence, saves a copy, updates AdSieve patterns and feeds matching, with restore as a side path from the saved copy" src="images/adsieve-sync-light.svg">
</picture>

## What is shared

Shared: the pattern text, its intro and outro variants, its average duration,
the sponsor with its aliases and tags, the language and the category. The tier
goes with its network id, ad platform id or show guid.

Feed names, feed URLs, episode ids and local pattern ids are not included as
metadata. Show names can appear in pattern text or sponsor names. Your
subscription list and local matching settings stay on your instance.

Identity, as designed:

- If you choose receive and contribute, your instance makes a random private
  ID. The server stores only its SHA-256 hash.
- Reads send no ID.
- Writes also store a salted hash of your IP address. The raw address is never
  stored or logged by the app, though the hosting platform's own request logs
  can show it to the server operator.
- A show-tier submission names the show, so the server knows your instance
  processes it.
- Text is cleaned on your instance, checked again by the server, and checked a
  third time on your instance before an incoming pattern is stored.

## Sharing tiers

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/adsieve-tiers-dark.svg">
  <img alt="The four sharing tiers from narrowest to widest: show, network, ad platform and all" src="images/adsieve-tiers-light.svg">
</picture>

| Tier | Holds | Reaches |
|---|---|---|
| Show | Intros, outros, recaps, self promo and host reads for one show | Instances with that show |
| Network | Patterns for one publisher's shows | Feeds from that network |
| Ad platform | Patterns for one ad-insertion service | Feeds on that platform |
| All | Sponsor reads that air on any show | Every instance, filtered locally by tags and language |

The readiness check returns, for each ready pattern, the tiers it can use and
the narrowest that fits. Intros, outros, recaps, interactions and self promos
can only use Show, and a cross promo never uses All. A feed with no source
guid has no Show tier. A feed whose network was typed by hand has no Network
tier, and a feed with no listed platform detected or selected has no Ad
platform tier. A pattern with no usable tier is rejected with the reason.
The app starts with its built-in scope lists. The planned client will refresh
them from the server. Retired scopes remain valid for incoming patterns but
are not offered for new submissions.

## The server

| Topic | What happens |
|---|---|
| Where it runs | On a hosted server. The address will be a MinusPod setting, so you can point an instance at a self-hosted copy. |
| A submission | It must pass gates on shape, characters, length, language, category, tags, sponsor name, personal data and duplicates. A pattern that passes is published at once. There is no approval queue. A pattern that fails is rejected with reasons. |
| Duplicates | Your instance compares first. An exact duplicate counts as an upvote instead of a new pattern, and a close one is sent as a variant of the original. Variants are never merged into a live pattern. |
| Votes and strikes | Three counted downvotes remove a pattern. One instance counts once, and instances on one IP address count once. A submitter can withdraw their own pattern. An admin can restore a pattern and lock it against strikes. |
| Retention | Removed patterns are kept so the same text is refused. A takedown deletes the text and keeps a hash. Hidden items from banned submitters are deleted after 90 days. Private backups expire after 30 days. |
| Abuse limits | Daily caps limit submissions and votes per submitter and per IP address. The server can shadowban an instance ID or an IP hash. |
| Public mirror | Active patterns, without writer IDs or IP hashes, are published on a `data` branch of the server repository, replaced on each export. |

The server is open source: [ttlequals0/AdSieve](https://github.com/ttlequals0/AdSieve).
Its design document is
[docs/design.md](https://github.com/ttlequals0/AdSieve/blob/main/docs/design.md).

## Feedback

AdSieve is a beta design, and the app side is not finished. If something here
is unclear, wrong for your setup or missing, open an issue in the
[MinusPod issue tracker](https://github.com/ttlequals0/MinusPod/issues) and
choose the General feedback form.

---

[< Docs index](README.md) | [Project README](../README.md)
