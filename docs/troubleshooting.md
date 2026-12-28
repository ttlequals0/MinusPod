# Troubleshooting by symptom

[< Docs index](README.md) | [Project README](../README.md)

---

## Contents

- [An ad was not removed](#an-ad-was-not-removed)
- [An episode shows no ads removed](#an-episode-shows-no-ads-removed)
- [Show content was cut](#show-content-was-cut)
- [An episode is held for review, and nothing was cut](#an-episode-is-held-for-review-and-nothing-was-cut)
- [An episode is stuck or failed](#an-episode-is-stuck-or-failed)
- [Processing is slow](#processing-is-slow)
- [New episodes are not appearing](#new-episodes-are-not-appearing)
- [The podcast app shows old notes or audio](#the-podcast-app-shows-old-notes-or-audio)
- [The feed URL returns 401](#the-feed-url-returns-401)
- [A remote (Culvert) feed does not load](#a-remote-culvert-feed-does-not-load)
- [Cannot get past the setup screen](#cannot-get-past-the-setup-screen)

What MinusPod does not do is listed in [Limitations](limitations.md). Installation, GPU, memory, and proxy issues are covered in [Deployment > Common issues](DEPLOYMENT.md#common-issues), [Docker Desktop](docker-desktop.md#troubleshooting), [gPodder sync](gpodder-sync.md#troubleshooting), [Audiobookshelf sync](audiobookshelf-sync.md#status-and-troubleshooting), and [YouTube feeds](youtube-feeds.md#troubleshooting).

---

## An ad was not removed

| Cause | Check | Fix |
|---|---|---|
| Feed Processing mode skips detection | Feed Settings > Processing mode. Pass-through cuts nothing; Skip ad detection cuts only by its chapter and description trim rules. | Switch to Standard. See [Processing modes](workflows.md#processing-modes). |
| LLM provider is None | Settings > AI and transcription > LLM provider. Only saved patterns, audio fingerprints, and (on YouTube) SponsorBlock marks cut. | Select a provider, or mark ads by hand. See [Running without an LLM](workflows.md#running-without-an-llm). |
| Detection fell below the cut threshold | Settings > Detection > Ad detection > Minimum confidence threshold (`minCutConfidence`, default 80%). | Lower it in small steps, then Reprocess. |
| The ad is held | "N held" chip in the feed's episode list; Held for review section on the episode page. | See [held for review](#an-episode-is-held-for-review-and-nothing-was-cut). |
| Dynamic ad insertion: each download contains different ads | The "Low ad yield" badge in the episode header, and Audio length in the Processing tab. | Set Settings > General > Global defaults > When an episode detects fewer ads than usual (Do nothing, Redetect ads, Reprocess, Full analysis). See [Low ad yield action](web-interface.md#low-ad-yield-action). |
| Nothing known matches it | The ad is not in the Detected ads list. | Use Add ad on the episode page. It creates a pattern that matches later episodes. See [Adding a new ad](web-interface.md#adding-a-new-ad). |

---

## An episode shows no ads removed

- **Nothing could be cut.** A Pass-through or Skip ad detection feed, no LLM and no patterns, or detections below the cut threshold. See [An ad was not removed](#an-ad-was-not-removed).
- **Every detection is held.** Held ads remain in the audio. See [held for review](#an-episode-is-held-for-review-and-nothing-was-cut).
- **A YouTube video had no SponsorBlock marks.** The status "No SponsorBlock marks, served unmodified" means the watch ceiling passed with two settings disabled. They are Fall back to the LLM pipeline when no marks appear and Run the LLM pipeline when the watch ceiling passes (Settings > General > YouTube). A feed can override them. Reprocessing runs the LLM pipeline. See [Episode states](youtube-feeds.md#episode-states).
- **The summary line.** With Add a processing summary to episode descriptions enabled, a Standard episode with no cuts ends with "No ads removed". Pass-through and Skip ad detection with no cuts show only the "Mode:" line. See [Processing summary](podcasting-2.0.md#processing-summary-in-episode-descriptions).

---

## Show content was cut

| Cause | Check | Fix |
|---|---|---|
| A bad learned pattern | The Detected ads row on the episode page shows the cut's detection stage. | Press Not ad on the cut, then Recut now on the episode page. Disable or fix the pattern on the Patterns page, or use [Pattern Cleanup](pattern-cleanup.md). |
| Many unsupported cuts together | The reason is "Large share of episode". | Adjust Settings > Detection > Ad detection > Cut share limit (`maxUncorroboratedCutShare`, default 50%, 0 disables it). See [Cut share limit](configuration.md#cut-share-limit). |
| A cut starts too early or ends too late | The cut's start and end in Detected ads are compared with the Processed and Original audio. | Open Edit ads, drag the pins or use Set START at playhead and Set END at playhead, press Confirm, then Reprocess > Recut audio. Confirm saves the change; the audio updates at recut. See [Waveform ad editor](web-interface.md#waveform-ad-editor). |

To review cuts before they publish, enable Require manual approval in Settings > General > Global defaults or Feed Settings. The episode remains out of the feed until Approve and publish; Queue > Episode review > Awaiting approval approves several at once.

Recut requires the retained original; see Settings > Data and security > Storage and retention.

---

## An episode is held for review, and nothing was cut

Held ads remain in the audio. Open the episode page, find the Held for review section, and press Confirm to cut a row or Not ad to keep it. Reasons are in [How It Works > Held for Review](how-it-works.md#held-for-review).

- **Stop holding.** Disable Hold uncertain detections for review (`holdForReview`; per feed in Feed Settings). Holds are then closed at the end of the next run or recut and remain in the audio. See [Holding uncertain detections](configuration.md#holding-uncertain-detections-for-review).
- **Clear a backlog.** On the Patterns page, Ad review tab, Close all needing review closes open holds on feeds where holding is disabled.
- **Find episodes with held ads.** Queue > Episode review lists them.

---

## An episode is stuck or failed

| Cause | Check | Fix |
|---|---|---|
| A run is live but not progressing | Queue > In progress. | Cancel it from the Queue page; API steps in [Deployment](DEPLOYMENT.md#episode-stuck-in-processing). |
| Run exceeded the hard timeout | Error "Processing stopped at the hard timeout" (default 120 minutes). | Raise it in Settings > AI and transcription > Transcription. See [Processing timeouts](transcription.md#processing-timeouts). |
| Provider 429 | The status bar shows "Provider rate limit" and when it resumes. | Enable the rate-limit hold in Queue > Queue control. A rate-limited episode is given up after 48 hours. See [Rate-Limit Hold](configuration.md#rate-limit-hold). |
| Model or Whisper endpoint offline | Offline queue on: the status bar reads "LLM provider unreachable" or "Whisper endpoint unreachable" and episodes show "queued (offline)". Off: the episode fails. | Enable the offline queue (Queue > Queue control), or set a standby. See [Failover](failover.md#what-triggers-it). |
| New work is paused | Queue page > Processing queue: the button reads Resume new work. | Press it. The processing schedule also holds work outside its window. |

Failure reasons appear on the history page and on the episode page when you hover the status badge; see [Episode actions and job state](web-interface.md#episode-actions-and-job-state).

---

## Processing is slow

| Cause | Check | Fix |
|---|---|---|
| One episode at a time (the default) | The Queue page lists others under Waiting with a Position. | With a remote Whisper backend, enable the Whisper pool and increase Episodes at once (`WHISPER_POOL_MAX_EPISODES`, default 1). See [Whisper Pool](configuration.md#whisper-pool). |
| Several pass-through or recut jobs | They wait for each other. | Expected: the light lane runs one job at a time. See [Processing Queue](how-it-works.md#processing-queue). |
| Schedule window closed | The Queue page shows "Processing is outside its schedule". | Change Queue > Queue control > Processing schedule. See [Processing Schedule](configuration.md#processing-schedule). |
| Backlog ahead of it | Position and Priority in the Queue page's Waiting list. | Set the feed's Queue priority, or use the row -/+ buttons. See [Queue priority](configuration.md#queue-priority). |

---

## New episodes are not appearing

| Cause | Check | Fix |
|---|---|---|
| Hide unprocessed hides it | Feed Settings > Hide unprocessed, or Settings > General > Global defaults > Only expose processed episodes in feed. | Set to Off, or process the episode. See [When episodes appear in the feed](feeds-and-usage.md#when-episodes-appear-in-the-feed). |
| Feed is dormant | Dormant label on the feed list. | A podcast app that fetches the feed wakes it. Or set Pause auto-process for unrequested feeds to 0. See [Dormant feeds](configuration.md#dormant-feeds). |
| Not yet refreshed | Feed refresh interval, default 15 minutes. | Refresh the feed manually. See [Feed Refresh and Podping](configuration.md#feed-refresh-and-podping). |
| Held for approval | "Awaiting approval" badge. | Approve and publish. |
| Older than the auto-process window (48 hours by default) | The episode remains "discovered", and playing it returns HTTP 503. | Process it from the feed page. Under Compose, a play starts processing only with [Authenticated feeds](security-and-storage.md#authenticated-feeds-optional) enabled or `MINUSPOD_ALLOW_PUBLIC_PROCESSING=true`. See [Auto-process window](configuration.md#auto-process-window). |

---

## The podcast app shows old notes or audio

- **Notes lack the mode line.** The mode line appears only on episodes processed after the mode was recorded; older episodes show only the cut line. See [Processing summary](podcasting-2.0.md#processing-summary-in-episode-descriptions).
- **Pocket Casts shows a stale copy.** It caches what it fetched for a feed URL. Append `?fresh=1` to the feed URL and resubscribe to the feed under that URL in the app. See [Served feeds are marked private](feeds-and-usage.md#served-feeds-are-marked-private).
- **A proxy serves old audio after a reprocess.** An Edge TTL override replaces the cache headers. See [Cloudflare caching](security-and-storage.md#cloudflare-caching).

---

## The feed URL returns 401

Authenticated feeds is enabled, and the request has no valid `?key=`. Settings > Data and security > Authenticated feeds shows the global key. A feed's Security section issues per-subscriber keys for that feed, each revocable individually. Regenerating the key makes the old global key return 401, so re-add the feed with the new URL; subscriber keys continue to work. See [Authenticated feeds](security-and-storage.md#authenticated-feeds-optional).

---

## A remote (Culvert) feed does not load

Open Settings > Data and security > Culvert (feed relay) to check the connection state. Anything other than Connected explains the failure and indicates what to do. A remote address always requires its `?key=`, so a 401 means the key is missing. A 503 means the server is off, Culvert is off, or MinusPod is not connected. A 410 means the relay has forgotten the address. See [Culvert > Troubleshooting](culvert.md#troubleshooting).

---

## Cannot get past the setup screen

The setup page prompts for a setup token when accessed through a reverse proxy (a request with `X-Forwarded-For` or `Forwarded`). It also prompts for one when accessed from an address outside the loopback and private ranges (including the `100.64.0.0/10` range that Tailscale uses), or when `MINUSPOD_SETUP_TOKEN_REQUIRED=true` or `MINUSPOD_SETUP_TOKEN` is set. There are two ways out:

- Open MinusPod directly at its local network address, for example, `http://<server-address>:8000/ui/`, with no proxy in between and not over a Tailscale address. A direct connection from a private address requires no token unless you set one of the two variables above.
- Read the token from the container log and enter it on the setup page.

**Where the token is.** With no `MINUSPOD_SETUP_TOKEN` set, MinusPod generates a one-time token and logs it once at startup. Read it from the logs:

```bash
docker compose logs minuspod
```

For the CPU file:

```bash
docker compose -f docker-compose.cpu.yml logs minuspod
```

Look for the line that starts with "First-run setup". The token is deleted once the password is set. When no password exists, it is logged again on each start, so a restart shows it again.

**If you set `MINUSPOD_SETUP_TOKEN` in `.env`,** it takes precedence over a generated token. Check what the container sees:

```bash
docker compose exec minuspod printenv MINUSPOD_SETUP_TOKEN
```

For the CPU file:

```bash
docker compose -f docker-compose.cpu.yml exec minuspod printenv MINUSPOD_SETUP_TOKEN
```

| Cause | Check | Fix |
|---|---|---|
| The container was restarted, not recreated | `printenv` prints nothing or the old value. `docker compose restart` keeps the old environment. | Run `docker compose up -d` (CPU: `docker compose -f docker-compose.cpu.yml up -d`). |
| The compose file is older than 2.96.22 | The file has no `- MINUSPOD_SETUP_TOKEN=${MINUSPOD_SETUP_TOKEN:-}` line. | Download the current compose file, then run `up -d`. |
| `.env` is not alongside the compose file, or is saved as `.env.txt` | `ls -a` (Windows: `dir -Force`) in the folder you run `docker compose` from. | Move it alongside the compose file or rename it to `.env`, then run `up -d`. |
| The token contains a `$` | Compose reads `$` in `.env` as a variable, so the value changes. | Use a token without `$`, or write it as `$$`. |

If none of these apply, remove `MINUSPOD_SETUP_TOKEN` from `.env`, run `docker compose up -d`, and use the generated token from the logs. See [Security and storage](security-and-storage.md#security-recommendations).

---

[< Docs index](README.md) | [Project README](../README.md) | [Feature index](feature-index.md)
