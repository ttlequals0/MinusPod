# AdSieve (Beta)

[< Docs index](README.md) | [Project README](../README.md)

How a MinusPod instance receives, votes on and submits ad patterns through AdSieve.

---

## Contents

- [What it is](#what-it-is)
- [What is built](#what-is-built)
- [Your choice](#your-choice)
- [What is sent and what is never sent](#what-is-sent-and-what-is-never-sent)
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

MinusPod learns patterns on each instance: ad text and audio fingerprints that
catch a repeat ad without asking a model again. AdSieve (Beta) lets instances
share those patterns. It replaces Community patterns, which were bundled with
the app and are no longer supported. Patterns that come from AdSieve are called
AdSieve patterns. Patterns you made or imported are your own patterns.

As more known ads are contributed, more of the ads in an episode can be matched
from shared patterns instead of being found by a model. That could lower LLM
costs. For feeds whose ads are well covered, it could remove the need for an
LLM entirely, since MinusPod can already run
[without one](llm-providers.md#running-without-an-llm).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/adsieve-overview-dark.svg">
  <img alt="Several MinusPod instances submit approved patterns up to the AdSieve server and sync AdSieve patterns back down, while your own patterns stay on each instance" src="images/adsieve-overview-light.svg">
</picture>

Every pattern on the Patterns page shows its source as a chip: Local, Imported
or AdSieve. The pattern detail dialog shows the AdSieve ID of an AdSieve
pattern. See [On the Patterns page](#on-the-patterns-page).

## What is built

The server side is described under
[The server](#the-server), and its own status is on the
[AdSieve status page](https://github.com/ttlequals0/AdSieve/blob/main/docs/status.md).
The versions are the MinusPod releases that first carried each part.

| Area | What the app does | Since |
|---|---|---|
| Readiness check and sharing safety | Check readiness in the Patterns export dialog sorts your own patterns into ready, ready with warnings and rejected, with the reason. Text and sponsor names from other sources, and from pattern files, pass the character rules before they are stored. Language is resolved per pattern. | 2.103.4 |
| Platform scope and sharing tiers | A pattern can be limited to one ad platform. Each ready pattern lists the tiers it can use (show, network, ad platform, all) and the narrowest that fits. A feed's ad platform can be set by hand. | 2.104.0 |
| Sync guards, sync history and the matching switch | A sync cannot change your own patterns. A copy of the AdSieve patterns is saved before each sync that changes them, with Restore in Settings. Protect from sync keeps one pattern as it is. Use AdSieve patterns to find ads turns matching off without deleting anything. Syncing from the bundled set ended. | 2.104.0 |
| Consent and the Settings card | The first-run prompt asks Receive patterns, Receive and contribute or Neither, and sends nothing before the answer. Settings, AdSieve (Beta) holds the choice, the server URL (HTTPS, confirmed before a change, no redirects followed), the sync schedule, the categories, the instance ID, sync history, the matching switch and Remove all. The prompt links to this page. | 2.104.1 (link in the prompt 2.104.2) |
| Receiving patterns | A delta sync daily or weekly at a random time, Sync now (6 an hour), language, category and tier filters, show lookups by hash prefix, a scope list refresh, removals and takedowns, bounded runs (1000 pages or 30 minutes), retry delays that grow, and skipped patterns that are counted and not retried. The Stats page has an AdSieve section. | 2.104.1 (Statistics 2.104.2) |
| Over-cap patterns | A received pattern with more than 5 variants on one side is kept with the first 5 distinct ones. Patterns skipped earlier for that reason are picked up at the next sync. | 2.104.2 |
| Voting | Upvote and downvote on each AdSieve pattern, a reason for every downvote, an upvote when you confirm a match, and an offered downvote on a false positive. | 2.104.1 |
| Submitting | Two ways to share. The bulk flow (the Share button in the Patterns header, or Export) runs Check readiness, then Submit to AdSieve: catalog refresh, review of the exact fields, the duplicate comparison, a tier choice, optional Review with cleanup, and Send for up to 50 patterns. The Share tab in the pattern editor does the same for one pattern. An edited AdSieve pattern goes as a variant of the original. | 2.104.1 (Share tab and header button 2.104.2) |
| Send queue and rate limit | Votes and submissions wait in a persistent queue, are rechecked against consent and the server before each send, retry at growing delays and stop for a rate limit until the server's reset time. | 2.104.1 |
| Contract version check | MinusPod reads the server's API version at sync time and before a send, at most once an hour, and pauses voting and submitting when the server's major version differs or its minor version is older. A newer minor version and any patch version never pause. | 2.104.1 |
| Instance ID | A random private ID made when you choose Receive and contribute, stored encrypted, revealed on demand to a signed-in session only, replaceable by pasting one. | 2.104.1 |
| Health and Patterns page | System health has an AdSieve row, which expands in 2.104.2. The Patterns page shows a source chip and state badges on each pattern, a Source filter, vote buttons and Protect from sync. A Share button (Share to AdSieve) sits in the page header for the bulk flow, and the pattern editor has a Share tab for one pattern. | 2.104.1 (expandable row, Share button and Share tab 2.104.2) |
| Served feeds | Served feeds and the OPML export send an ETag and answer a matching If-None-Match with 304. This is not specific to AdSieve. | 2.104.1 |

## Your choice

The first time the app loads, it asks what this instance should do with
AdSieve. Nothing is preselected, and nothing is sent to AdSieve before you
answer.

| Choice | What happens |
|---|---|
| Receive patterns | The instance downloads AdSieve patterns without an instance ID. Show lookups send a short hash prefix of the show guid. |
| Receive and contribute | The instance also votes on patterns and submits your own. It makes an instance ID, which needs secret encryption to be set up. |
| Neither | The instance does not contact AdSieve. Patterns already on it keep working. |

Closing the prompt with its close button or Escape counts as Neither, and the
prompt does not return. Clicking outside it does nothing. An instance that already holds AdSieve patterns, or has synced before,
sees a prompt that says AdSieve has a new server.

You can change the choice later under Settings, AdSieve (Beta):

- From Neither, or from no answer, to either receiving choice, the next sync
  downloads every pattern again.
- From Receive and contribute to another choice, votes and submissions that
  have not been sent are discarded. The instance ID is kept.
- To Neither, new requests stop. A request already in progress may finish. Patterns already on the instance stay.

## What is sent and what is never sent

A sync request carries no instance ID and nothing that names your feeds.
MinusPod does not follow redirects from the AdSieve server.

A submission sends the pattern text, its intro and outro variants and its
average duration. It also sends the sponsor with its aliases, the
language, the category, the MinusPod version, and the tier with its network ID,
ad platform ID or show guid. A vote sends the vote and its reason. Submissions and votes carry the
instance ID. The server stores only a hash of it.

These are never sent:

- Feed names and feed URLs.
- Episode IDs.
- Podcast titles, except where one appears inside pattern text you chose to
  submit.
- Local pattern IDs.

A show-tier submission names the show by its guid and ties it to your instance ID.
The review step says this before you send. A show lookup sends only a 4-character
hash prefix of the guid.

Writes also store a salted hash of your IP address. The app never stores or
logs the raw address, though the hosting platform's own request logs can show it
to the server operator.

Text is cleaned on your instance, checked again by the server, and checked a
third time on your instance before an incoming pattern is stored.

## The instance ID

The instance ID is a random private ID. MinusPod makes it when you choose
Receive and contribute and the instance has none. It is stored like the other
secrets, so secret encryption must be set up.

- Settings shows a public ID, which is a hash of the instance ID. Show reveals
  the instance ID itself and Copy copies it.
- To use the same identity on another instance, copy the ID and paste it into
  Use an existing ID on the other instance.
- Pasting replaces the current ID. The old one cannot be recovered unless you
  copied it first. There is no button to make a new random ID.
- API tokens cannot read or set the instance ID. Only a signed-in session can.

Keep the ID private. Anyone who has it can vote and submit as you.

## The server URL

The default is the public AdSieve server. Under Settings, Server URL, you can
point the instance at a self-hosted copy.

- The URL must use HTTPS. Plain HTTP is accepted only for localhost and
  loopback addresses.
- API tokens cannot change it.
- Settings asks you to confirm before it saves a different server.
- MinusPod does not follow redirects from the server, so a redirect is a failed
  request.
- Changing it downloads the patterns again at the next sync. Changing the host
  also discards votes and submissions that have not been sent. Patterns the
  new server does not list are removed at the next sync, except ones you
  protected or edited.

## Receiving patterns

With either receiving choice, the instance syncs daily (the default) or weekly.
Each instance syncs at its own random time, so instances do not all call the
server together. Settings shows the last sync, the next sync and the last
error.

- A failed sync is retried after one hour. After three failures in a row the wait
  grows to 2 hours, then 6 hours, and it never exceeds the sync interval. When the server rate limits the instance, the retry waits for
  the time the server gives. A retry after a pattern failed to apply resumes
  from the saved position instead of reading the whole catalog.
- A pattern the server sends that this MinusPod cannot accept is skipped and
  counted, and does not cause a retry. It is tried again only when the server
  changes it, or when an update of MinusPod changes the rules that refused it.
  The next sync after such an update is a full one.
- A sync stops and counts as failed after 1000 pages or 30 minutes.
- Sync now starts a sync at once. It is limited to 6 an hour.
- A sync fetches changes since its saved position. A delta sync saves progress
  as pages are applied. An interrupted full sync starts again from the beginning.

These make the next sync a full one, which reads the whole catalog and removes
patterns the server no longer lists:

- The first sync, including the first sync after Neither.
- Changing the categories under What to sync.
- A change in the languages of your subscribed feeds.
- Changing the server URL.
- Remove all while receiving is on.
- The server saying the instance's position is too old.
- A full sync that failed.
- A pattern that could not be placed because its network or ad platform is not
  on this instance yet.

A full sync skips removals that would delete more than half of your unprotected
AdSieve patterns.

### The network sponsor list and totals

With either receiving choice, each sync also copies two read-only items from the server. The sponsor list holds each sponsor it has an accepted pattern for (name, aliases, pattern count, built-in seed list flag). The network totals cover patterns, sponsors, shows, active users (or contributors, when the server does not report active users) and patterns added per day. A submitter is any instance that has sent a pattern or a vote; a contributor is a submitter with at least one live pattern; an active user is a submitter with an accepted pattern or a vote the server kept, ever.

- They are for display and for the export check only. Detection, matching, Pattern Cleanup and your known sponsors never read them, and nothing from the list is added to the known sponsors. The list is kept in its own table.
- They are fetched after a sync that completed, on the same schedule. Each is fetched at most once an hour for the same server, so Sync now follows the same window. A failed or cancelled sync does not fetch them, and a fetch that fails is tried again at the next sync. Changing the server URL fetches them again at once. A failure while fetching never fails the sync.
- A new list replaces the old one whole, and only after the answer passes validation: at most 2000 sponsors, names up to 60 characters, up to 20 aliases each. A failed, malformed or oversized answer leaves the previous list in place. Entries are shown as plain text.
- Nothing is requested with Neither, or from a server that has not reported a contract version with these routes. The instance reads the server's version at the start of each sync. A server on an older version is never asked, and a 404 is ignored without a warning. Newer servers need no MinusPod update, since the check accepts any later minor version of that major version.
- Changing the server URL hides the stored list until the next sync fetches it from the new server.
- The Patterns export check uses the list. A sponsor on the network list (by name or alias, ignoring case) is not reported as a new sponsor. When your spelling differs from the network's, or is close to a network name, the warning carries the network's spelling as a suggestion.
- `GET /api/v1/community-patterns/network-sponsors` and `GET /api/v1/community-patterns/network-stats` serve the stored copy. Each returns a `status` of `ok`, `sync_off`, `server_too_old` or `not_fetched`, so a client can tell why there is nothing to show.

### Filters

- Language. The instance keeps patterns in the languages of your subscribed
  feeds. If any feed has no fixed language, or you have no feeds, it keeps every
  language. An existing pattern outside the languages is turned off.
- Categories. Changes under What to sync take effect at the next sync.
  Unchecked categories are turned off without deleting their patterns.
  Checking them again restores them.
- Tier. A pattern is stored only when its network, ad platform or show exists
  on this instance. The instance asks for show patterns by hash prefix, one per
  subscribed show, at each sync and when a show is first added.
- Character rules. Every incoming pattern passes the same text checks as a
  submission before it is stored.
- Size rules. MinusPod keeps the first 5 distinct variants of a side that has
  more, dropping any that is 95 percent similar to one it already kept, and logs
  the counts. Only the kept variants are then checked. These are refused before
  any comparison is done:
  - a side with more than 500 variants
  - a side with more than 35,000 characters in total
  - a variant that is not text or is over 3,500 characters
  - a pattern text over 3,500 characters

### Removals and takedowns

When the server removes a pattern, the instance deletes its copy, with two
exceptions:

- A pattern you protected from sync, or edited, stays, with a badge that says
  AdSieve removed it, and keeps its text.
- A pattern removed as a takedown is always turned off, even when protected.

### Safety

- Your own patterns are never changed by a sync.
- Before a sync that changes anything, MinusPod saves a copy of the AdSieve
  patterns. It keeps the newest three by default. Settings lists the copies
  under Sync history with a Restore button. See
  [Configuration](configuration.md#adsieve-beta).
- A copy saved from a different AdSieve server than the one configured now, or
  saved while a server change was waiting for its first full sync, cannot be
  restored, because that would bring the old server's patterns back under the
  new server. A copy saved before this
  check existed restores unless a server change is waiting.
- Remove all AdSieve patterns deletes every AdSieve pattern, protected ones
  included, and the saved sync history. While receiving is on, the patterns
  download again at the next sync.
- Use AdSieve patterns to find ads turns matching off. The patterns stay and
  are labelled Not used.
- A pattern you edit is marked Edited and keeps your text. A sync records the
  server's version beside it, so the instance can tell an edit from the
  original.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/adsieve-sync-dark.svg">
  <img alt="A sync fetches changes, applies the local-pattern fence, saves a copy, updates AdSieve patterns and feeds matching, with restore as a side path from the saved copy" src="images/adsieve-sync-light.svg">
</picture>

### Episode processing

A server that is down or rate limiting never blocks or delays episode
processing. Syncs, votes and submissions run in the background and a failure
there never reaches the processing queue.

While you receive or contribute, System health shows an AdSieve row. It starts
as a short summary with the mode and any rate limit, version pause or
unreachable server. Expand it to see whether the server was reachable, the last
sync and how many patterns it changed, how many items wait to send, and any
rate limit or version pause. The row is not part of the overall health badge.

The row reflects the server's current state. While the System health panel is
open and the last check is more than 5 minutes old, MinusPod sends one small
request to the server's `/health/ready` (at most once every 5 minutes per worker
process) and shows the result. That route also queries the server's database.
Closing the panel, or collapsing the System status section, stops the checks.
With the System health panel closed nothing re-checks the server. After an
outage the stored state stays "not reachable" until the next successful sync or
send, or until the panel is opened, which checks again.
The status read waits at most 5 seconds for the check. A slower check finishes
in the background, records its result, and the next status read shows it. The
request has one 4 second limit covering connecting, the wait for the
headers and the body. A server that sends its headers a few bytes at a time
therefore cannot hold the check open. A body that arrives in drips can overshoot the limit
by one more 4 second wait, and a DNS lookup has no timeout of its own. No new
check starts until it ends. A sync request waits up to 20 seconds on each socket
operation and up to 60 seconds in all. A slow server can therefore read as timed
out in this panel check and as reachable after a sync.

The panel check is strict. The row reads reachable only when the server answers
200 with status "ready", or when a sync or send completes with a 2xx answer.
No answer, a server error (500 or above) or an answer that is not ready
shows as not reachable with one of these reasons: "could not connect", "timed
out", "the server answered 503" (or another 5xx status), "the server's database
is not answering", "unexpected health response", "the server reports it is not
healthy" or "the server address is not valid". The reason is always written by
MinusPod, never copied from the server. A rejected or rate-limited answer to a
check, sync or send proves the server answers but not that its database does.
It leaves the row and its check time as they were. The hourly contract check
reads the server's `/health` route, which does not query the database, so it can
mark the server not reachable but never marks it reachable.
Nothing is sent before you choose Receive patterns or Receive and contribute, or
while the server has you rate limited; the row then shows the last known state
and the rate limit.

## Voting

Voting needs Receive and contribute. Each AdSieve pattern has an upvote and a
downvote button. Pressing the active one undoes the vote.

- A downvote asks for a reason from a fixed list: false positive, wrong
  sponsor, not an ad, contaminated text or other.
- A downvote turns the pattern off on this instance, and it stays off across
  syncs.
- Confirming an ad match that came from an AdSieve pattern sends an upvote. A
  vote you cast earlier stays as it was.
- A thumbs up on an episode confirms its cut ads, so it upvotes each AdSieve
  pattern that matched them, once per pattern. An ad that was already confirmed,
  or a thumbs up with Confirm all cuts and dismiss held ones unticked, sends no
  vote. A thumbs down sends no vote, and clearing a rating does not withdraw one.
- Marking a match as a false positive offers a downvote. Nothing is sent unless
  you accept.
- API tokens may cast votes with `POST /api/v1/patterns/{id}/vote`.

Votes go through the send queue, so a slow or unreachable server does not make a
vote fail.

## On the Patterns page

- Each pattern shows a source chip: Local, Imported or AdSieve. The Source
  filter lists All, Local, AdSieve and Imported. The desktop table has a Source
  column.
- State badges sit beside the chip: Edited for an AdSieve pattern you changed,
  a removal badge when AdSieve removed a pattern that you protected or edited,
  Submitted or Submitted as a variant, and Rejected by AdSieve. Not used shows
  while the matching switch is off. Waiting for review marks a pattern that
  [Pattern Cleanup](pattern-cleanup.md#fix-new-patterns-automatically) has not
  reviewed yet. Such a pattern is left out of matching and out of sharing until
  its review has run.
- An AdSieve pattern has upvote and downvote buttons and a Protect from sync
  button that turns into Unprotect. On a narrow card the Protect label
  shortens to Protect so the button and the votes stay on one line. Its
  accessible name stays Protect from sync.
- A pattern you protected from sync keeps matching when the matching switch is
  off.
### The Share button

- Looks like: the AdSieve icon, a funnel with bars above and below it, and the
  word Share. Its full name, shown as a tooltip and read by screen readers, is
  Share to AdSieve.
- Where it appears: in the Patterns page header beside Import and Export, and as
  the send button on the Share tab of a pattern's editor.
- Header button: opens the bulk flow, which runs Check readiness at once on the
  patterns in the current filtered list, up to 50, then the review step. On a
  phone the three header buttons share one row and keep the icon and the word
  at every width.
- Share tab button: sends that one pattern. While it sends it reads Sharing...,
  and once the pattern is submitted the button is gone and the tab shows the
  result.
- Who sees it: the header button is always there. With Receive and contribute
  it opens the flow. With Receive patterns, Neither, or before you have chosen,
  it opens a short explanation with a button to Settings, AdSieve (Beta). The
  Share tab appears only with Receive and contribute, for your own patterns and
  AdSieve patterns you edited.
- What it never does: send anything on its own. The header button only checks
  and opens the review, and nothing is sent until you press Send there. The
  Share tab button sends only that pattern, only when you press it, and is off
  while edits on the Details tab are unsaved.

## Statistics

The Stats page has an AdSieve (Beta) section, built from records on this
instance. Nothing is sent to compute it. It ignores the date and podcast
filters. With Neither, or before a choice, it shows one sentence and a link to
Settings. With Receive patterns it hides the vote and contribution numbers and
says that contributing is off.

| Statistic | Source |
|---|---|
| Ads cut by AdSieve patterns, time saved, share of pattern matches, top 5 sponsors | A log of cut ads. Each ad is written once, with the pattern's source and sponsor as they were when it was cut. A later sync, a downvote or a removed pattern does not change or erase it. The time is the length of the cut ads. The share is cut ads that an AdSieve pattern matched, out of cut ads that any pattern matched. |
| Patterns synced, by category, matched here and never matched | The AdSieve patterns held now. Matched since the date means the pattern matched at least once since the date the counts start, the same window as the ad counts. Never matched means no match on record at any date, so a pattern that matched only before that date is in neither count. |
| Upvotes sent, downvotes sent, downvote reasons | A ledger of votes the server accepted. Each send counts once, so these are sends over time and not the current state of your votes: changing an upvote to a downvote adds one downvote and keeps the upvote. Undoing a vote counts nothing. An upvote that counted a duplicate submission is included. |
| Patterns you contributed | The same ledger, split into published, variant, counted as an upvote and rejected. |
| Protected, edited, and removed by the server since | The AdSieve patterns you kept: protected from sync, edited after their last sync, and the ones the server has since removed. |

The ad counts are lifetime totals from the date the counts start, and so is the number of patterns matched. Deleting an episode, its audio, a feed or a pattern, or
retention cleanup, does not lower them. When an episode or feed is deleted its
rows lose the link to it, so the log keeps no feed or episode identifier. A
reprocessed episode keeps its rows until the rerun saves new markers, which are
then matched to the old rows, so the same ad is not counted twice. An episode
whose audio was deleted and is processed again counts its ads again. The log
holds one small row per cut ad, grows with use and is never pruned. The ledger is
kept when you change your choice or the server URL, but the vote and contribution
numbers are shown only while Receive and contribute is on.

The cut log and the ledger start counting when you upgrade to 2.104.2. The
ledger starts from the vote and contribution result each pattern held at that
point, so a vote you changed before the upgrade counts as its last value. A vote
still waiting to send at the upgrade is counted when it sends. Ads cut before
the upgrade are not counted, because earlier cuts did not
record the pattern's source. The Stats page shows the start date. The data comes
from `GET /api/v1/stats/adsieve`.

## Submitting your own patterns

Submitting needs Receive and contribute. Your own patterns, local and imported,
and AdSieve patterns you edited, can be submitted. A pattern that comes from a
local feed is never offered for sharing. The readiness check lists it as not
ready and gives that reason, and a submission for it is refused. Exporting your patterns to a file is unaffected. The readiness preview
on an instance that has not chosen Receive and contribute does not flag local
feeds, because that instance cannot share at all. The feed is the
pattern's own feed or, when none is recorded, the feed of the episode it was
learned from. A global pattern with no recorded feed cannot be traced to
a local feed and stays eligible. Votes and receiving patterns are unaffected.

Two ways to share:

- One pattern: open it on the Patterns page and choose its Share tab. The tab
  checks readiness, shows exactly what would be sent, lets you choose the tier
  and has the Share button.
- Several at once: press the Share button (Share to AdSieve) in the Patterns page header (Export
  reaches the same flow). It runs Check readiness over the patterns in the
  current list, then the review and Send, for up to 50 patterns at a time.

Both use the same readiness rules, the same review of the exact fields, the same
tier choice and the same send queue with its rechecks. Both need Receive and
contribute, and an edited AdSieve pattern goes as a variant of its original in
either. They differ in scope and in where they start: the Share tab handles the
one pattern you opened and checks it when you open the tab, while the header
button works on a selection and runs Check readiness when it opens. The bulk
flow also refreshes the AdSieve catalog before its review.

The Share tab appears with Receive and contribute, for your own patterns and for
AdSieve patterns you edited. It shows Ready, Ready with warnings or Not ready
with the reasons, the exact fields that would be sent, and the tier with the
narrowest preselected. Share queues it the same way as the list below,
and the tab then shows the result. After a pattern is submitted the tab shows its
state and when it was sent, with no Share button. Unsaved edits on the Details
tab disable Share until you save.

An edit of the sponsor or its aliases in the Share tab or the bulk review step
runs the readiness check again with your values, and Share or Send then sends
them. Neither one changes the saved sponsor.

A version pause or a rate limit shows its notice and disables Share in the Share
tab and Send in the bulk review step.

The steps of the bulk flow:

1. The readiness check lists patterns as ready, ready with warnings or rejected. See
   [Configuration](configuration.md#what-the-readiness-check-looks-at). The Ready
   and Ready with warnings groups each have a checkbox, both checked at first.
   Untick one to leave that group out of the review. The dialog shows how many
   ready patterns go to review, and Submit needs at least one group.
2. Submit to AdSieve tries to update the catalog, checks again, then opens the review.
   If the sync fails, the check uses the catalog already on this instance.
3. Review the cleaned text, variants and other fields, the duplicate comparison,
   and the sharing tier. The narrowest tier is preselected. You can edit the sponsor for this
   submission only.
4. Review with cleanup first asks your Pattern Cleanup model to review the selected patterns, up to 1000,
   in consecutive runs of 50 with a progress line. It needs an LLM provider; System One is unsupported. Approve or reject suggestions, then check again before sending.
   See [Pattern Cleanup](pattern-cleanup.md).
5. Confirm each pattern, then press Send, up to 50 patterns at a time.
   Changed fields need confirmation again. A bar above the pattern cards helps
   with a long list: Filter by tier narrows the list, Select all selects every
   listed pattern up to the limit of 50 per send, Clear selection empties the
   selection, and Share all at sets one tier on every listed pattern that allows
   it. Patterns that were selected stay selected after a bulk tier change, and
   their review shows the new tier. A pattern you edit by hand has to be
   confirmed again. Nothing is sent to AdSieve until you press Send.

Results appear on each pattern as they arrive:

| Result | Meaning |
|---|---|
| Published | The pattern is now in AdSieve. |
| Variant published | It was close to an existing pattern and was added as a variant of it. |
| Counted as an upvote | AdSieve already had it, so your copy counted as an upvote. |
| Rejected | AdSieve rejected it. The reasons are shown. |
| Queued | It waits in the send queue. |

MinusPod checks for results for about two minutes. If rows are still waiting
then, the step says the rest are sent in the background, and System health
shows how many wait. If MinusPod cannot check the results, the step says so,
and the rows are still sent.

A pattern sends at most 5 intro and 5 outro variants.

The comparison uses two bands. A match of 95 percent or more with an AdSieve
pattern counts as an upvote instead of a submission. A match of 75 percent or
more is sent as a variant.

An AdSieve pattern you have not edited is never submitted. If you edit one, you
can submit your version as a variant of the original. It keeps the original's
sponsor and language, and an edit too close to the original is refused. A
rejected pattern can be fixed and submitted again.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/adsieve-share-dark.svg">
  <img alt="One pattern goes through the readiness check, tier choice and your approval on your instance, then the server gates, publishing and later moderation" src="images/adsieve-share-light.svg">
</picture>

## The send queue and the rate limit

Submissions and votes wait in a queue. A background sender delivers them one at
a time. Before it sends a submission it reads the catalog changes since the last
sync, one request and no show lookups, and checks the pattern against the newest
catalog. The scheduled sync, Sync now and the first sync still look up shows.

- A failed attempt is retried after 1 minute, 5 minutes, 30 minutes, 2 hours
  and 6 hours, and every 6 hours after that.
- When the server rate limits the instance, the sender stops and holds every
  vote and submission until the time the server gives. The status bar shows an
  AdSieve rate limit message. Dismissing it hides only the message and the hold
  stays. Syncs continue during a hold.
- Send still works during a hold. The submissions are checked as usual, accepted and kept in the
  send queue. Nothing goes to AdSieve until the hold ends or Retry now ends it. Then they are
  sent in the order they were queued. Pressing Send twice for the same pattern keeps one queued
  submission, and an upvote you give during a hold waits the same way. If AdSieve limits the
  instance again after the hold, the rest wait for the next hold.
- Retry now, beside that message in the status bar, Settings, System health and
  the export review step, ends the hold early and sends what is waiting. It
  needs Receive and contribute. If AdSieve still limits the instance, its next
  answer starts the hold again. When the retry succeeds the message and the
  button disappear at once, and the rest of the AdSieve row in System health
  stays visible.
- Finished and failed rows are deleted after 30 days.
- If the server reports an API version this MinusPod cannot work with,
  submitting and voting pause and Settings says why. A different major version
  pauses, and so does a minor version older than the one MinusPod expects. A
  newer minor version only adds to the API and does not pause, and neither
  does a different patch. Patterns still sync.
  MinusPod reads the server's `/health` at sync time and before a send, at most
  once an hour. This MinusPod expects API version 0.16.0. Queued items wait untouched and send again once the versions
  match. A server that reports no version, or cannot be reached, never causes a pause.

## Your own patterns are protected

A sync can only change patterns whose source is AdSieve, and the database
refuses any sync write to your own patterns, learned or imported. Your own patterns and AdSieve patterns are never merged:
deduplication, promotion, merge suggestions, learning and file import keep
them apart. You can also mark an AdSieve pattern Protect from sync, and it
keeps its text and variants. A pattern you submitted that comes back from the
server is skipped, so it never makes a second copy.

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
| All | Sponsor reads that air on any show | Every instance, filtered locally by language |

The readiness check returns, for each ready pattern, the tiers it can use and
the narrowest that fits. Intros, outros, recaps, interactions and self promos
can only use Show, and a cross promo never uses All. A feed with no source
guid has no Show tier. A feed whose network was typed by hand has no Network
tier, and a feed with no listed platform detected or selected has no Ad
platform tier. A pattern with no usable tier is rejected with the reason.
The app starts with its built-in scope lists and refreshes the network and ad
platform lists from the server during a sync. Retired scopes remain valid for incoming patterns but
are not offered for new submissions.

Sponsor tags, podcast tags and the tag vocabulary no longer exist. A received
pattern applies wherever its tier allows, and a tag mismatch no longer excludes
it. Tags stored earlier stay in the database, unused. After the upgrade to
contract 0.16.0, an AdSieve pattern you have not edited is applied again once,
the next time the server sends it, which resets a category, sponsor or scope
you changed on it. Text edits and disabled patterns are kept.

## The server

| Topic | What happens |
|---|---|
| Where it runs | On a hosted server. The address is the Server URL setting, so you can point an instance at a self-hosted copy. |
| A submission | It must pass gates on shape, characters, length, language, category, sponsor name, personal data and duplicates. A pattern that passes is published at once. There is no approval queue. A pattern that fails is rejected with reasons. |
| Duplicates | Your instance compares first. An exact duplicate counts as an upvote instead of a new pattern, and a close one is sent as a variant of the original. Variants are never merged into a live pattern. |
| Votes and strikes | Three counted downvotes remove a pattern. One instance counts once, and instances on one IP address count once. A submitter can withdraw their own pattern. An admin can restore a pattern and lock it against strikes. |
| Retention | Removed patterns are kept so the same text is refused. A takedown deletes the text and keeps a hash. Hidden items from banned submitters are deleted after 90 days. Private backups expire after 30 days. |
| Abuse limits | Daily caps limit submissions and votes per submitter and per IP address. The server can shadowban an instance ID or an IP hash. |
| Public mirror | Active patterns, without writer IDs or IP hashes, are published on a `data` branch of the server repository, replaced on each export. |

The server is open source: [ttlequals0/AdSieve](https://github.com/ttlequals0/AdSieve).
Its own words for the same things, such as community ID, created and show hash,
are in its [glossary](https://github.com/ttlequals0/AdSieve/blob/main/docs/glossary.md).
Its design document is
[docs/design.md](https://github.com/ttlequals0/AdSieve/blob/main/docs/design.md)
and its status is in
[docs/status.md](https://github.com/ttlequals0/AdSieve/blob/main/docs/status.md).
From version 0.3.0 the public server publishes at most 5 variants on a side. A
pattern with more is still read: see Size rules above.

## Retired settings and endpoints

- The `community_sync_cron` setting is retired. The sync schedule is now the
  Sync setting, daily or weekly (`frequency` in the API). A config import that
  carries `community_sync_cron` lists it as skipped and changes nothing.
- `PUT /api/v1/settings/community-sync` refuses `cron` and `enabled`. Use
  `frequency` and `consent`.
- `POST /api/v1/community-patterns/sync` starts a sync. It no longer returns
  410.
- The bundled community pattern files and the tools that built their index are
  removed. AdSieve patterns already in your database stay and keep matching.

The routes and fields are listed in [API & Webhooks](api-and-webhooks.md):
`/settings/community-sync`, `/settings/community-sync/instance-id`,
`/community-patterns/sync`, `sync-status`, `all`, `submit` and `outbox`,
`/patterns/{id}/vote`, the additions to `/patterns/preview-export`, the
`patternIds` field of the cleanup run, `adsieveEditState`, `adsieveVoteOffer`
and `patternServer` on the status routes.

## Feedback

AdSieve is in beta. If something here
is unclear, wrong for your setup or missing, open an issue in the
[MinusPod issue tracker](https://github.com/ttlequals0/MinusPod/issues) and
choose the General feedback form.

---

[< Docs index](README.md) | [Project README](../README.md)
