# Troubleshooting by symptom

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [An ad was not removed](#an-ad-was-not-removed)
- [Show content was cut](#show-content-was-cut)
- [An episode is held for review and nothing was cut](#an-episode-is-held-for-review-and-nothing-was-cut)
- [An episode is stuck or failed](#an-episode-is-stuck-or-failed)
- [Processing is slow](#processing-is-slow)
- [New episodes are not appearing](#new-episodes-are-not-appearing)
- [The podcast app shows old notes or audio](#the-podcast-app-shows-old-notes-or-audio)
- [The feed URL returns 401](#the-feed-url-returns-401)

What MinusPod does not do is in [Limitations](limitations.md). Install, GPU, memory and proxy problems are in [Deployment > Common issues](DEPLOYMENT.md#common-issues), [Docker Desktop](docker-desktop.md#troubleshooting), [gPodder sync](gpodder-sync.md#troubleshooting) and [YouTube feeds](youtube-feeds.md#troubleshooting).

---

## An ad was not removed

| Cause | Check | Fix |
|---|---|---|
| Feed Processing mode skips detection | Feed Settings > Processing mode: Pass-through or Skip ad detection cut nothing. | Switch to Standard. See [Processing modes](workflows.md#processing-modes). |
| LLM provider is None | Settings > AI and transcription > LLM provider. Only saved patterns and fingerprints cut. | Pick a provider, or mark ads by hand. See [Running without an LLM](workflows.md#running-without-an-llm). |
| Detection fell below the cut threshold | Settings > Detection > Ad detection > Minimum confidence threshold (`minCutConfidence`, default 80%). | Lower it in small steps, then Reprocess. |
| The ad is held | "N held" chip on the episode, Held for review section. | See [held for review](#an-episode-is-held-for-review-and-nothing-was-cut). |
| Dynamic ad insertion: each download carries different ads | The "Low ad yield" badge in the episode header, and Audio length in the Processing tab. | Set Settings > General > Global defaults > When an episode detects fewer ads than usual (Do nothing, Redetect ads, Reprocess, Full analysis). See [Processing stats](web-interface.md#processing-stats). |
| Nothing known matches it | The ad is not in the Detected Ads list. | Use `+ Add new ad` on the episode page. It creates a pattern that matches later episodes. See [Adding a new ad](web-interface.md#adding-a-new-ad). |

---

## Show content was cut

| Cause | Check | Fix |
|---|---|---|
| A bad learned pattern | The cut's Detected Ads row on the episode page shows its detection stage. | Press Not ad on the cut, then Recut now on the episode page. Turn off or fix the pattern on the Patterns page, or use [Pattern Cleanup](pattern-cleanup.md). |
| Many unsupported cuts together | Held reason "Large share of episode". | Adjust Settings > Detection > Ad detection > Cut share limit (`maxUncorroboratedCutShare`, default 50%, 0 turns it off). See [Cut share limit](configuration.md#cut-share-limit). |
| You want to review cuts before they publish | Require manual approval is off by default. | Turn it on in Settings > General > Global defaults or Feed Settings. The episode stays out of the feed until Approve and publish. Approve several at once in Queue > Episode review > Awaiting approval. |

Recut needs the retained original; see Settings > Data and security > Storage and retention.

---

## An episode is held for review and nothing was cut

Held ads stay in the audio and the episode publishes intact. Open the episode page, find the Held for review section, and press Confirm to cut a row or Not ad to keep it. Reasons are in [How It Works > Held for Review](how-it-works.md#held-for-review).

- **Stop holding.** Turn off Hold uncertain detections for review (`holdForReview`; per feed in Feed Settings). Holds are then closed at the end of the next run or recut and stay in the audio. See [Holding uncertain detections](configuration.md#holding-uncertain-detections-for-review).
- **Clear a backlog.** On the Patterns page Ad review tab, Close all needing review closes open holds on feeds where holding is off.
- **Find episodes with held ads.** Queue > Episode review lists them.

---

## An episode is stuck or failed

| Cause | Check | Fix |
|---|---|---|
| A run is live but not moving | Queue > In progress. | Cancel it from the Queue page; API steps in [Deployment](DEPLOYMENT.md#episode-stuck-in-processing). |
| Run exceeded the hard timeout | Error "Processing stopped at the hard timeout" (default 120 minutes). | Raise it in Settings > AI and transcription > Transcription. See [Processing timeouts](transcription.md#processing-timeouts). |
| Provider 429 | The status bar shows "Provider rate limit" and when it resumes. | Turn on the rate-limit hold in Queue > Queue control. A rate-limited episode is given up after 48 hours. See [Rate-Limit Hold](configuration.md#rate-limit-hold). |
| Model or Whisper endpoint offline | Failure message on the episode. | Turn on the offline queue (Queue > Queue control), or set a standby. See [Failover](failover.md#what-triggers-it). |
| New work is paused | Queue page > Processing queue: the button reads Resume new work. | Press it. The processing schedule also holds work outside its window. |

Failure reasons show on the history page and in the episode header; see [Episode actions and job state](web-interface.md#episode-actions-and-job-state).

---

## Processing is slow

| Cause | Check | Fix |
|---|---|---|
| One episode at a time (the default) | Others show queued. | With a remote Whisper backend, turn on the Whisper pool and raise Episodes at once (`WHISPER_POOL_MAX_EPISODES`, default 1). See [Whisper Pool](configuration.md#whisper-pool). |
| Several pass-through or recut jobs | They wait for each other. | Expected: the light lane runs one job at a time. See [Processing Queue](how-it-works.md#processing-queue). |
| Schedule window closed | The Queue page shows "Processing is outside its schedule". | Change Queue > Queue control > Processing schedule. See [Processing Schedule](configuration.md#processing-schedule). |
| Backlog ahead of it | Queue page order. | Set the feed's Queue priority, or use the row -/+ buttons. See [Queue priority](configuration.md#queue-priority). |

---

## New episodes are not appearing

| Cause | Check | Fix |
|---|---|---|
| Hide unprocessed hides it | Feed Settings > Hide unprocessed, or Settings > General > Global defaults > Only expose processed episodes in feed. | Set Off, or process the episode. See [When episodes appear in the feed](feeds-and-usage.md#when-episodes-appear-in-the-feed). |
| Feed is dormant | Dormant label on the feed list. | A podcast app fetching the feed wakes it. Or set Pause auto-process for unrequested feeds to 0. See [Dormant feeds](configuration.md#dormant-feeds). |
| Not refreshed yet | Feed refresh interval, default 15 minutes. | Refresh the feed manually. See [Feed Refresh and Podping](configuration.md#feed-refresh-and-podping). |
| Held for approval | "Awaiting approval" badge. | Approve and publish. |

---

## The podcast app shows old notes or audio

- **Notes lack the mode line.** The mode line appears only on episodes processed after the mode was recorded; older ones show the cut line only. See [Processing summary](podcasting-2.0.md#processing-summary-in-episode-descriptions).
- **Pocket Casts shows a stale copy.** It keeps what it fetched for a feed URL. Subscribe with `?fresh=1` appended. See [Served feeds are marked private](feeds-and-usage.md#served-feeds-are-marked-private).
- **A proxy serves old audio after a reprocess.** An Edge TTL override replaces the cache headers. See [Cloudflare caching](security-and-storage.md#cloudflare-caching).

---

## The feed URL returns 401

Authenticated feeds is on and the request has no valid `?key=`. Settings > Data and security > Authenticated feeds shows the global key; a feed's Security section issues a scoped key. After rotating the global key, re-add the feed. See [Authenticated feeds](security-and-storage.md#authenticated-feeds-optional).

---

[< Docs index](README.md) | [Project README](../README.md)
